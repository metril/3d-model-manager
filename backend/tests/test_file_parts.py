"""Prints from OrcaSlicer link to the parts on their plate and sit beside them."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text

from app.config import get_settings
from app.importers.download import stage_local_file
from app.models import File, FilePart, Model, Revision
from app.services import library
from app.tasks import base
from app.virtual_printer.intake import SessionTarget
from tests.test_orcaslicer_print_naming import _3mf, _cfg, _model, _print, events  # noqa: F401

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


def _part(tmp_path: Path, mid: int, rid: int, rel: str, body: bytes | None = None) -> int:
    src = tmp_path / "src" / rel.replace("/", "_")
    src.parent.mkdir(exist_ok=True)
    src.write_bytes(body or rel.encode())
    with base.sync_session() as s:
        staged = stage_local_file(get_settings(), src, rel_path=rel)
        f = library.store_imported_file_sync(
            s, model=s.get(Model, mid), revision=s.get(Revision, rid), staged=staged,
        )  # fmt: skip
        return f.id


def _sess(mid, rid, files: dict[str, int]) -> SessionTarget:
    opened = tuple((i, n) for n, i in files.items())
    return SessionTarget(model_id=mid, revision_id=rid, names=tuple(files), files=opened)


def _links(file_id: int) -> list[tuple[str, int, int | None]]:
    with base.sync_session() as s:
        rows = s.scalars(
            select(FilePart).where(FilePart.file_id == file_id).order_by(FilePart.position)
        )
        return [(r.name, r.count, r.part_file_id) for r in rows]


def _rel(file_id: int) -> str:
    with base.sync_session() as s:
        return s.get(File, file_id).rel_path


def _plate(*objs: str, skipped: tuple[str, ...] = (), tag: str = "x") -> bytes:
    return _3mf({1: [(o, False) for o in objs] + [(o, True) for o in skipped]}, tag=tag)


def test_print_goes_beside_its_parts_and_links_them(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    pod = _part(tmp_path, mid, rid, "case/pod.stl")
    lid = _part(tmp_path, mid, rid, "case/lid.stl")
    foot = _part(tmp_path, mid, rid, "case/foot.stl")
    sess = _sess(mid, rid, {"pod.stl": pod, "lid.stl": lid, "foot.stl": foot})
    data = _plate("pod.stl", "lid.stl", "foot.stl", "foot.stl", "ghost.stl", skipped=("x.stl",))
    res = _print(tmp_path, _cfg(sess), "pod.gcode.3mf", data)
    assert _rel(res.file_id).startswith("case/")
    assert _links(res.file_id) == [
        ("pod.stl", 1, pod), ("lid.stl", 1, lid), ("foot.stl", 2, foot), ("ghost.stl", 1, None),
    ]  # fmt: skip
    # a second print of the same plate de-duplicates inside the folder
    res2 = _print(
        tmp_path,
        _cfg(sess),
        "pod.gcode.3mf",
        _plate("pod.stl", "lid.stl", "foot.stl", "foot.stl", "ghost.stl", tag="y"),
    )
    assert _rel(res2.file_id) == _rel(res.file_id).replace(".gcode", " (2).gcode")


def test_mixed_folders_use_the_top_folder(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    a = _part(tmp_path, mid, rid, "x/a.stl")
    b = _part(tmp_path, mid, rid, "y/b.stl")
    res = _print(
        tmp_path,
        _cfg(_sess(mid, rid, {"a.stl": a, "b.stl": b})),
        "a.gcode.3mf",
        _plate("a.stl", "b.stl"),
    )
    assert "/" not in _rel(res.file_id)
    assert [x[2] for x in _links(res.file_id)] == [a, b]


def test_unmatched_print_uses_the_opened_files_folder(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    proj = _part(tmp_path, mid, rid, "set/set.3mf")
    res = _print(
        tmp_path, _cfg(_sess(mid, rid, {"set.3mf": proj})), "Mine.gcode.3mf", _plate("Cube")
    )
    assert _rel(res.file_id) == "set/Mine.gcode.3mf"
    assert _links(res.file_id) == [("Cube", 1, None)]


def test_print_named_after_its_project_sits_beside_the_project(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    proj = _part(tmp_path, mid, rid, "set/case.3mf")
    pod = _part(tmp_path, mid, rid, "stl/pod.stl")
    sess = _sess(mid, rid, {"case.3mf": proj})
    res = _print(tmp_path, _cfg(sess), "case.gcode.3mf", _plate("pod.stl"))
    assert _rel(res.file_id) == "set/case.gcode.3mf"
    assert _links(res.file_id) == [("pod.stl", 1, pod)]
    two = _print(tmp_path, _cfg(sess), "case_plate_2.gcode.3mf", _3mf({2: [("pod.stl", False)]}))
    assert _rel(two.file_id).startswith("set/")


def test_failed_part_matching_still_stores_the_print(
    tmp_path: Path,
    events,  # noqa: F811
    monkeypatch,
):
    def broken(session, *_a):
        session.execute(text("SELECT 1/0"))

    monkeypatch.setattr("app.virtual_printer.intake.file_parts.plan_sync", broken)
    mid, rid = _model("M")
    res = _print(tmp_path, _cfg(_sess(mid, rid, {})), "a.gcode.3mf", _plate("a.stl"))
    assert res.model_id == mid and _links(res.file_id) == []


def test_moved_and_deleted_parts(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    a = _part(tmp_path, mid, rid, "old/a.stl")
    gone = _part(tmp_path, mid, rid, "old/gone.stl")
    with base.sync_session() as s:
        s.get(File, a).rel_path = "new/a.stl"  # moved since the session opened
        s.delete(s.get(File, gone))
        s.commit()
    sess = _sess(mid, rid, {"a.stl": a, "gone.stl": gone})
    res = _print(tmp_path, _cfg(sess), "a.gcode.3mf", _plate("a.stl", "gone.stl"))
    assert _rel(res.file_id).startswith("new/")
    assert _links(res.file_id) == [("a.stl", 1, a), ("gone.stl", 1, None)]


def test_basename_match_only_when_unique(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    one = _part(tmp_path, mid, rid, "p/Only.STL")
    _part(tmp_path, mid, rid, "p/twin.stl")
    _part(tmp_path, mid, rid, "q/twin.stl", b"other")
    res = _print(tmp_path, _cfg(_sess(mid, rid, {})), "z.gcode.3mf", _plate("only.stl", "twin.stl"))
    assert _links(res.file_id) == [("only.stl", 1, one), ("twin.stl", 1, None)]


def test_reuse_fills_missing_links_only(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    a = _part(tmp_path, mid, rid, "a.stl")
    data = _plate("a.stl")
    first = _print(tmp_path, _cfg(_sess(mid, rid, {})), "a.gcode.3mf", data)
    with base.sync_session() as s:  # simulate a print recorded before links existed
        for r in s.scalars(select(FilePart).where(FilePart.file_id == first.file_id)):
            s.delete(r)
        s.commit()
    again = _print(tmp_path, _cfg(_sess(mid, rid, {"a.stl": a})), "a.gcode.3mf", data)
    assert again.file_id == first.file_id and _links(first.file_id) == [("a.stl", 1, a)]
    other = _part(tmp_path, mid, rid, "b/a.stl", b"x")
    _print(tmp_path, _cfg(_sess(mid, rid, {"a.stl": other})), "a.gcode.3mf", data)
    assert _links(first.file_id) == [("a.stl", 1, a)]  # untouched


def test_lan_printer_and_bad_files_still_ingest(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    _part(tmp_path, mid, rid, "a/a.stl")
    res = _print(
        tmp_path, _cfg(_sess(mid, rid, {}), internal=False), "a.gcode.3mf", _plate("a.stl")
    )
    assert _links(res.file_id) == []


async def test_api_shape_new_revision_and_replace(
    authenticated_client: httpx.AsyncClient,
    db_session,
    tmp_path: Path,
    events,  # noqa: F811
) -> None:
    created = (await authenticated_client.post("/api/models", json={"name": "Api"})).json()
    mid, rid = created["id"], created["current_revision"]["id"]
    a = _part(tmp_path, mid, rid, "d/a.stl")
    sess = _sess(mid, rid, {"a.stl": a})
    pr = _print(tmp_path, _cfg(sess), "a.gcode.3mf", _plate("a.stl", "a.stl", "m.stl"))

    detail = (await authenticated_client.get(f"/api/revisions/{rid}")).json()
    files = {f["id"]: f for f in detail["files"]}
    assert files[pr.file_id]["parts"] == [
        {"file_id": a, "name": "a.stl", "count": 2}, {"file_id": None, "name": "m.stl", "count": 1},
    ]  # fmt: skip
    assert files[a]["printed_in"] == [pr.file_id] and files[a]["parts"] == []

    # replacing the part in place keeps the link
    up = await authenticated_client.put(
        "/api/uploads",
        params={"model_id": mid, "revision_id": rid, "rel_path": "d/a.stl", "replace": "true"},
        content=b"new bytes",
    )
    assert up.status_code == 201, up.text
    new_a = up.json()["file_id"]
    assert new_a != a and _links(pr.file_id)[0][2] == new_a

    # a new revision copies the links onto the copied files
    rev = (await authenticated_client.post(f"/api/models/{mid}/revisions", json={})).json()
    detail2 = (await authenticated_client.get(f"/api/revisions/{rev['id']}")).json()
    by_path = {f["rel_path"]: f for f in detail2["files"]}
    copy_print = by_path[_rel(pr.file_id)]
    copy_part = by_path["d/a.stl"]
    assert copy_print["parts"][0]["file_id"] == copy_part["id"]
    assert copy_part["printed_in"] == [copy_print["id"]]
    assert copy_print["id"] != pr.file_id


def test_a_print_records_every_plate_and_announces_the_queue(tmp_path: Path, events):  # noqa: F811
    mid, rid = _model("M")
    a = _part(tmp_path, mid, rid, "a.stl")
    b = _part(tmp_path, mid, rid, "b.stl")
    data = _3mf({1: [("a.stl", False)], 2: [("b.stl", False)]})
    res = _print(tmp_path, _cfg(_sess(mid, rid, {})), "p_plate_2.gcode.3mf", data, {"plate_idx": 2})
    with base.sync_session() as s:
        rows = s.scalars(select(FilePart).where(FilePart.file_id == res.file_id))
        assert sorted((r.plate, r.part_file_id) for r in rows) == [(1, a), (2, b)]
    assert {"type": "queue.updated", "model_ids": [mid]} in events
