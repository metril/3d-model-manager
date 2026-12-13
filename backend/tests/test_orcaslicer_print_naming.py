"""OrcaSlicer prints: destination (the session's model + revision), naming from the objects
on the printed plate, same-bytes reuse and the ``orcaslicer.file_returned`` event."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import File, Model, PrintQueueEntry
from app.models.enums import ReviewState, VirtualPrinterMode
from app.services import library
from app.services.storage_config import resolve_backend_sync
from app.tasks import base
from app.virtual_printer import intake, print_name
from app.virtual_printer.intake import SessionTarget, VpConfig, ingest
from app.virtual_printer.internal import read_session

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


def _3mf(plates: dict[int, list[tuple[str, bool]]], project: list[str] = (), tag="x") -> bytes:
    """A sliced 3MF: ``{plate: [(object name, skipped)]}`` + project-level object names."""
    info = "".join(
        f'<plate><metadata key="index" value="{i}"/>'
        + "".join(f'<object identify_id="1" name="{n}" skipped="{str(s).lower()}"/>' for n, s in o)
        + "</plate>"
        for i, o in plates.items()
    )
    ms = "".join(
        f'<object id="{i}"><metadata key="name" value="{n}"/></object>'
        for i, n in enumerate(project)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/slice_info.config", f"<config>{info}</config>")
        zf.writestr("Metadata/model_settings.config", f"<config>{ms}</config>")
        for i in plates:
            zf.writestr(f"Metadata/plate_{i}.gcode", f"; {tag}\nG1 X1\n" * 20)
    return buf.getvalue()


def _cfg(sess: SessionTarget | None = None, internal: bool = True) -> VpConfig:
    return VpConfig(
        id=1, name="V", model="N1", serial="S", access_code="c", mode=VirtualPrinterMode.REVIEW,
        target_printer_id=None, created_by_user_id=None, internal=internal, session=sess,
    )  # fmt: skip


def _model(name: str) -> tuple[int, int]:
    settings = get_settings()
    with base.sync_session() as s:
        m = library.create_imported_model_sync(
            s, resolve_backend_sync(s, settings), name=name, description=None, source_url=None,
            source_site=None, source_author=None, source_license=None, imported_at=None, tags=[],
        )  # fmt: skip
        return m.id, m.current_revision_id


def _print(tmp_path: Path, cfg: VpConfig, name: str, data: bytes, options=None):
    p = tmp_path / name
    p.write_bytes(data)
    return ingest(get_settings(), cfg, p, options)


def _names(model_id: int) -> list[str]:
    with base.sync_session() as s:
        rev = s.get(Model, model_id).current_revision_id
        return sorted(s.scalars(select(File.rel_path).where(File.revision_id == rev)))


@pytest.fixture
def events(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(intake.events, "publish_event_sync", lambda _u, p: sent.append(p))
    return sent


# -- pure naming ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "objs", "known", "want"),
    [
        ("a.gcode.3mf", ["a.stl"], ["a.stl"], "a.gcode.3mf"),
        ("x_plate_2.gcode.3mf", ["dc_plate_pi5.stl"], ["X.stl"], "dc_plate_pi5.gcode.3mf"),
        ("a.gcode.3mf", ["b.stl", "a.stl"], ["a.stl"], "b + a.gcode.3mf"),
        ("a.gcode.3mf", ["b.stl", "a.stl", "c.obj"], ["a"], "b + 2 more.gcode.3mf"),
        ("a.gcode.3mf", ["b.stl", "B.STL", "b.stl"], ["a"], "b.gcode.3mf"),  # copies = one part
        ("My print.gcode.3mf", ["b.stl"], ["a.stl"], "My print.gcode.3mf"),  # user-typed
        ("a.gcode.3mf", [], ["a"], "a.gcode.3mf"),
        ("a.gcode.3mf", ["../../etc/x\n.stl", "..\\y\x00.stl"], ["a"], "etc_x + y.gcode.3mf"),
        ("a.gcode.3mf", ["/", "\x01"], ["a"], "a.gcode.3mf"),
    ],
)
def test_print_name(name, objs, known, want):
    assert print_name.print_name(name, objs, known) == want


def test_print_name_caps_the_stem():
    out = print_name.print_name("a.gcode.3mf", ["z" * 500 + ".stl"], ["a"])
    assert out == "z" * 100 + ".gcode.3mf"


def test_plate_objects(tmp_path: Path):
    p = tmp_path / "t.gcode.3mf"
    p.write_bytes(_3mf({1: [("a.stl", False)], 2: [("b.stl", False), ("c.stl", True)]}, ["d.stl"]))
    assert print_name.plate_objects(p, 2) == (["b.stl"], ["a.stl", "b.stl", "c.stl", "d.stl"])
    assert print_name.plate_objects(p, 1)[0] == ["a.stl"]
    assert print_name.plate_objects(p, None)[0] == ["a.stl"]
    assert print_name.plate_objects(p, 9) is None  # several plates, none matches
    p.write_bytes(b"not a zip")
    assert print_name.plate_objects(p, 1) is None


def test_plate_objects_corrupt_slice_info(tmp_path: Path):
    p = tmp_path / "t.gcode.3mf"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("Metadata/slice_info.config", "<config><plate>")
    assert print_name.plate_objects(p, 1) is None


# -- destination, naming, reuse ------------------------------------------------------------
def test_session_model_wins_over_a_same_named_model(tmp_path: Path, events):
    other, _ = _model("dc_plate_pi5")
    mid, rid = _model("Hub 75 Case")
    sess = SessionTarget(model_id=mid, revision_id=rid, names=("dc_plate_pi5.stl",))
    data = _3mf({1: [("dc_plate_pi5.stl", False)]})
    res = _print(tmp_path, _cfg(sess), "dc_plate_pi5.gcode.3mf", data)
    assert res.model_id == mid
    assert _names(mid) == ["dc_plate_pi5.gcode.3mf"] and _names(other) == []
    assert [e["model_id"] for e in events] == [mid]
    assert events[0]["type"] == "orcaslicer.file_returned" and events[0]["source"] == "print"
    assert events[0]["name"] == "dc_plate_pi5.gcode.3mf" and events[0]["sliced"] is True


def test_name_comes_from_the_printed_plate(tmp_path: Path, events):
    mid, rid = _model("M")
    sess = SessionTarget(model_id=mid, revision_id=rid, names=("first.stl", "second.stl"))
    data = _3mf({1: [("first.stl", False)], 2: [("second.stl", False), ("skip.stl", True)]})
    _print(
        tmp_path, _cfg(sess), "first_plate_2.gcode.3mf", data, {"param": "Metadata/plate_2.gcode"}
    )
    _print(tmp_path, _cfg(sess), "My part.gcode.3mf", data.replace(b"x", b"y"), None)
    assert _names(mid) == ["My part.gcode.3mf", "second.gcode.3mf"]


@pytest.mark.parametrize("why", ["none", "trashed", "no_revision", "other_models_revision"])
def test_fallback_to_the_file_name(tmp_path: Path, events, why):
    target, _ = _model("Cube")
    mid, rid = _model("Elsewhere")
    sess = None
    if why == "trashed":
        with base.sync_session() as s:
            from datetime import UTC, datetime

            s.get(Model, mid).deleted_at = datetime.now(UTC)
            s.commit()
    if why != "none":
        _, other_rid = _model("Third")
        rid = {"trashed": rid, "no_revision": 999999, "other_models_revision": other_rid}[why]
        sess = SessionTarget(model_id=mid, revision_id=rid)
    res = _print(tmp_path, _cfg(sess), "Cube.gcode.3mf", _3mf({1: [("Cube.stl", False)]}))
    assert res.model_id == target
    assert _names(target) == ["Cube.gcode.3mf"]


def test_same_bytes_reuse_the_file_and_a_new_print_gets_a_suffix(tmp_path: Path, events):
    mid, rid = _model("M")
    sess = SessionTarget(model_id=mid, revision_id=rid, names=("p.stl",))
    data = _3mf({1: [("p.stl", False)]})
    first = _print(tmp_path, _cfg(sess), "p.gcode.3mf", data)
    again = _print(tmp_path, _cfg(sess), "p.gcode.3mf", data)
    assert again.file_id == first.file_id and len(events) == 1
    assert not list((get_settings().data_dir).rglob("p.gcode.3mf"))  # staged copy cleaned up
    _print(tmp_path, _cfg(sess), "p.gcode.3mf", _3mf({1: [("p.stl", False)]}, tag="other"))
    assert _names(mid) == ["p (2).gcode.3mf", "p.gcode.3mf"]


def test_lan_printer_is_unchanged(tmp_path: Path, events):
    mid, rid = _model("Hub")
    other, _ = _model("dc_plate_pi5")
    sess = SessionTarget(model_id=mid, revision_id=rid, names=("dc_plate_pi5.stl",))
    data = _3mf({1: [("a.stl", False), ("b.stl", False)]})
    res = _print(tmp_path, _cfg(sess, internal=False), "dc_plate_pi5.gcode.3mf", data)
    assert res.model_id == other and _names(other) == ["dc_plate_pi5.gcode.3mf"]
    again = _print(tmp_path, _cfg(sess, internal=False), "dc_plate_pi5.gcode.3mf", data)
    assert again.model_id == other and events == []


def test_review_entry_is_kept(tmp_path: Path, events):
    mid, rid = _model("M")
    sess = SessionTarget(model_id=mid, revision_id=rid, names=("p.stl",))
    opts = {"param": "Metadata/plate_1.gcode", "ams_mapping": [-1]}
    res = _print(tmp_path, _cfg(sess), "p.gcode.3mf", _3mf({1: [("p.stl", False)]}), opts)
    assert res.queue_entry_id is not None
    with base.sync_session() as s:
        e = s.get(PrintQueueEntry, res.queue_entry_id)
        assert e.review_state == ReviewState.PENDING and e.source == "orcaslicer"
        assert e.model_id == mid and e.plate == 1


def test_read_session(redis_url: str):
    import redis as redis_lib

    r = redis_lib.Redis.from_url(redis_url)
    assert read_session(get_settings()) is None
    rec = {"user_id": 3, "model_id": 4, "revision_id": 5, "files": [{"id": 1, "name": "a.stl"}]}
    r.set("tdmm:orcaslicer:active", "tok")
    r.set("tdmm:orcaslicer:session:tok", json.dumps(rec))
    assert read_session(get_settings()) == SessionTarget(3, 4, 5, ("a.stl",), ((1, "a.stl"),))
    r.set("tdmm:orcaslicer:session:tok", b"garbage")
    with pytest.raises(ValueError):
        read_session(get_settings())  # service.py catches this and falls back
    r.close()


def test_an_opened_project_keeps_its_own_name():
    objs = ["pod.stl", "foot.stl", "set_1.stl"]
    for name in ("Set_1.gcode.3mf", "set_1_plate_2.gcode.3mf"):
        assert print_name.print_name(name, objs, objs, ["set_1.3mf"]) == name
    # the same name from a loose STL is only Orca's default
    assert print_name.print_name("set_1.gcode.3mf", objs, objs, ["set_1.stl"]) == (
        "pod + 2 more.gcode.3mf"
    )


def test_without_a_session_orcas_name_picks_the_model(tmp_path: Path, events):
    mid, _ = _model("a")
    res = _print(tmp_path, _cfg(), "a.gcode.3mf", _3mf({1: [("a.stl", False), ("b.stl", False)]}))
    assert res.model_id == mid and _names(mid) == ["a.gcode.3mf"]
