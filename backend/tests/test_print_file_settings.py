"""Print with the file's own settings: the embedded summary, the base/overrides
contract, slicing without a recipe, the effective-settings record and the
content sniff that reclassifies a suffix-less sliced 3MF."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.models.enums import BlobFormat, BlobKind, ProfileKind
from app.models.library import File, Model, PrintQueueEntry, Revision
from app.models.slicing import SlicerProfile
from app.pipeline import plates3mf
from app.printers.gcode3mf import sniff_gcode_3mf
from app.schemas.queue import QueueEnqueueIn
from app.schemas.slice_overrides import (
    SliceOverrides,
    filament_overrides,
    process_patch,
    require_base,
    resolve_base,
    slice_options_for,
)
from app.services import layout
from app.services.file_settings import unusable_reason
from app.tasks import slicing
from tests.server_helpers import set_server
from tests.test_slice_jobs import FakeClient, _setup

PS = "Metadata/project_settings.config"

FULL_CFG = {
    "layer_height": "0.12",
    "nozzle_diameter": ["0.4"],
    "printer_settings_id": "Bambu Lab A1 mini 0.4 nozzle",
    "print_settings_id": "0.12mm Fine @BBL A1M",
    "sparse_infill_density": "40%",
    "sparse_infill_pattern": "gyroid",
    "wall_loops": "3",
    "top_shell_layers": "5",
    "bottom_shell_layers": "4",
    "enable_support": "0",
    "support_type": "normal(auto)",
    "brim_type": "auto_brim",
    "filament_settings_id": ["SUNLU PLA+ 2.0", "Generic PETG"],
    "filament_type": ["PLA", "PETG"],
    "filament_colour": ["#FF8800", "#00112233"],
}


def _zip(members: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _project(cfg: dict | None = None, **extra: str) -> bytes:
    return _zip({PS: json.dumps(cfg if cfg is not None else FULL_CFG), **extra})


# --- embedded summary ------------------------------------------------------


def test_embedded_summary_has_every_key():
    got = plates3mf.read_embedded_process(zipfile.ZipFile(io.BytesIO(_project())))
    assert got["has_gcode"] is False
    assert got["layer_height"] == 0.12 and got["nozzle_mm"] == 0.4
    assert got["printer_settings_id"] == "Bambu Lab A1 mini 0.4 nozzle"
    assert got["filaments"] == [
        {"slot": 0, "settings_id": "SUNLU PLA+ 2.0", "type": "PLA", "colour": "#FF8800"},
        {"slot": 1, "settings_id": "Generic PETG", "type": "PETG", "colour": "#001122"},
    ]
    assert got["settings"] == {
        "layer_height": 0.12,
        "sparse_infill_density": "40%",
        "sparse_infill_pattern": "gyroid",
        "wall_loops": 3,
        "top_shell_layers": 5,
        "bottom_shell_layers": 4,
        "enable_support": False,
        "support_type": "normal(auto)",
        "brim_type": "auto_brim",
    }


def test_embedded_summary_is_null_safe_and_sees_gcode():
    data = _project({"layer_height": "x"}, **{"Metadata/plate_1.gcode": "G1"})
    got = plates3mf.read_embedded_process(zipfile.ZipFile(io.BytesIO(data)))
    assert got["has_gcode"] is True and got["filaments"] == []
    assert set(got["settings"].values()) == {None}


def test_summary_cache_key_is_versioned():
    from app.services import file_settings

    assert file_settings._cache_key("abc").endswith(":abc")
    assert file_settings._cache_key("abc") != "abc"


# --- contract --------------------------------------------------------------


def test_overrides_validate_ranges_and_forbid_extras():
    SliceOverrides(layer_height=0.12, sparse_infill_density="40%", wall_loops=3)
    for bad in (
        {"layer_height": 0.01},
        {"layer_height": 0.9},
        {"sparse_infill_density": "40"},
        {"sparse_infill_density": "140%"},
        {"wall_loops": 21},
        {"top_shell_layers": 51},
        {"nope": 1},
    ):
        with pytest.raises(ValidationError):
            SliceOverrides(**bad)


def test_base_resolution_rules():
    assert resolve_base(None, 5, False) == "recipe"
    assert resolve_base(None, None, True) == "file"
    assert resolve_base(None, 5, True) == "file"  # deprecated alias wins over a bare recipe
    assert resolve_base("file", 5, False) == "file"
    assert resolve_base(None, None, False) is None
    with pytest.raises(Exception, match="base or recipe_id"):
        require_base(None, None, False)
    with pytest.raises(Exception, match="needs recipe_id"):
        require_base("recipe", None, False)


def test_slice_options_and_patch():
    ov = SliceOverrides(
        sparse_infill_density="20%", enable_support=True, filament_profile_ids={1: 9}
    )
    opts = slice_options_for("file", ov)
    assert opts["base"] == "file" and opts["file_settings"] is True
    assert opts["overrides"] == {
        "sparse_infill_density": "20%",
        "enable_support": True,
        "filament_profile_ids": {"1": 9},
    }
    assert process_patch(opts["overrides"]) == {
        "sparse_infill_density": "20%",
        "enable_support": "1",
    }
    assert filament_overrides(opts["overrides"]) == {1: 9}
    assert slice_options_for("recipe", None, {"all_plates": True}) == {"all_plates": True}


def test_enqueue_payloads_accept_the_new_fields():
    p = QueueEnqueueIn(file_id=1, base="file", overrides={"wall_loops": 4})
    assert p.recipe_id is None and p.overrides.wall_loops == 4
    with pytest.raises(ValidationError):
        QueueEnqueueIn(file_id=1, base="bogus")


# --- patching + effective --------------------------------------------------


def test_patch_changes_only_the_named_keys(tmp_path: Path):
    p = tmp_path / "m.3mf"
    p.write_bytes(_project(**{"3D/3dmodel.model": "<model/>"}))
    assert plates3mf.patch_project_settings(p, {"sparse_infill_density": "20%"}) == [
        "sparse_infill_density"
    ]
    with zipfile.ZipFile(p) as zf:
        cfg = json.loads(zf.read(PS))
        assert zf.read("3D/3dmodel.model") == b"<model/>"
    assert cfg == {**FULL_CFG, "sparse_infill_density": "20%"}
    assert plates3mf.patch_project_settings(p, {"sparse_infill_density": "20%"}) == []


def test_effective_meta_flags_mismatch(tmp_path: Path):
    p = tmp_path / "out.gcode.3mf"
    p.write_bytes(_project({**FULL_CFG, "sparse_infill_density": "15%"}))
    meta = slicing._effective_meta(
        p,
        plates3mf.process_settings_summary(
            {"sparse_infill_density": "40%", "layer_height": "0.12"}
        ),
        {},
        None,
        {"sparse_infill_density": "40%"},
    )
    assert meta["effective"]["filament_settings_id"] == ["SUNLU PLA+ 2.0", "Generic PETG"]
    assert meta["effective"]["filament_colour"] == ["#FF8800", "#001122"]
    assert meta["override_mismatch"] == ["sparse_infill_density"]
    assert meta["overrides"] == {"sparse_infill_density": "40%"}


def test_nozzle_mismatch_is_reported():
    printer = SlicerProfile(name="A1M 0.8", nozzle_mm=0.8)
    assert "nozzle" in unusable_reason({"nozzle_mm": 0.4}, printer)
    assert unusable_reason(None, printer).startswith("file_settings_unavailable")


def test_embedded_filament_profile_cuts_one_slot():
    fp = plates3mf.embedded_filament_profile(
        {**FULL_CFG, "filament_density": ["1.24", "1.27"], "layer_height": "0.2"}, 1
    )
    assert fp["name"] == "Generic PETG"
    assert fp["filament_density"] == ["1.27"] and fp["filament_type"] == ["PETG"]
    assert "layer_height" not in fp


# --- content sniff ---------------------------------------------------------


def test_sniff_reclassifies_a_suffixless_sliced_3mf(tmp_path: Path):
    sliced = tmp_path / "plain.3mf"
    sliced.write_bytes(_zip({"Metadata/plate_1.gcode": "G1", PS: "{}"}))
    raw = tmp_path / "raw.3mf"
    raw.write_bytes(_project())
    assert sniff_gcode_3mf(sliced) and not sniff_gcode_3mf(raw)
    assert not sniff_gcode_3mf(tmp_path / "missing.3mf")
    assert layout.classify_blob("plain.3mf", sliced) == (BlobKind.SLICED, BlobFormat.GCODE_3MF)
    assert layout.classify_blob("raw.3mf", raw) == (BlobKind.MESH, BlobFormat.THREEMF)
    stl = tmp_path / "a.stl"
    stl.write_bytes(b"x")
    assert layout.classify_blob("a.stl", stl) == (BlobKind.MESH, BlobFormat.STL)


def test_orcaslicer_import_marks_a_suffixless_sliced_file_sliced(tmp_path: Path):
    from app.tasks import orcaslicer_exchange as ox

    entry = tmp_path / "exported.3mf"
    entry.write_bytes(_zip({"Metadata/plate_1.gcode": "G1", PS: "{}"}))
    kind, format_ = ox.classify_blob(entry.name, entry)
    assert (kind, format_) == (BlobKind.SLICED, BlobFormat.GCODE_3MF)


# --- DB-backed: enqueue + slicing without a recipe -------------------------


class _MirrorClient(FakeClient):
    """Returns a sliced 3MF whose ``project_settings.config`` is the model's
    (as the real slicer writes it), recording what it was sent."""

    def __init__(self, sliced: bytes, drop: tuple[str, ...] = ()):
        super().__init__(result=sliced)
        self.drop = drop

    def slice(self, **kwargs) -> bytes:
        self.kwargs = kwargs
        with zipfile.ZipFile(kwargs["model"]) as zf:
            cfg = json.loads(zf.read(PS))
        for k in self.drop:
            cfg.pop(k, None)
        with zipfile.ZipFile(io.BytesIO(self.result)) as zin:
            items = {n: zin.read(n) for n in zin.namelist()}
        items[PS] = json.dumps(cfg).encode()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for n, d in items.items():
                zout.writestr(n, d)
        self.last_log_tail = "ok"
        return out.getvalue()


@pytest.fixture
def _project_fetch(monkeypatch: pytest.MonkeyPatch):
    from app.services import derivatives

    def _fake_fetch(session, settings, blob_hash, dest_dir, suffix):
        dest = dest_dir / f"blob{suffix}"
        dest.write_bytes(_project())
        return dest

    monkeypatch.setattr(derivatives, "fetch_blob_to_temp", _fake_fetch)


async def _file_3mf(db, seed_file, slug):
    _, _stl, recipe = await _setup(db, seed_file, slug)
    model = Model(slug=f"{slug}-3mf", name=slug)
    db.add(model)
    await db.flush()
    rev = Revision(model_id=model.id, number=1, dir_name="rev-001_init")
    db.add(rev)
    await db.commit()
    await db.refresh(rev)
    f = await seed_file(
        model,
        rev,
        "part.3mf",
        _project(),
        blob_format=BlobFormat.THREEMF,
        blob_kind=BlobKind.MESH,
    )
    # A synced printer profile named like the file's own printer_settings_id, and
    # the filament profile its slot 0 names.
    db.add_all(
        [
            SlicerProfile(
                name=FULL_CFG["printer_settings_id"],
                kind=ProfileKind.PRINTER,
                printer_model="Bambu Lab A1 mini",
                nozzle_mm=0.4,
                data={"name": "printer"},
            ),
            SlicerProfile(name="SUNLU PLA+ 2.0", kind=ProfileKind.FILAMENT, data={"name": "sunlu"}),
        ]
    )
    await db.commit()
    return f, recipe


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_enqueue_base_file_without_recipe_is_accepted(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-enq")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    r = await authenticated_client.post(
        "/api/queue",
        json={"file_id": f.id, "base": "file", "overrides": {"sparse_infill_density": "20%"}},
    )
    assert r.status_code in (200, 201), r.text
    body = r.json()
    assert body["recipe_id"] is None and body["state"] == "waiting"
    assert body["slice_options"] == {
        "base": "file",
        "overrides": {"sparse_infill_density": "20%"},
    }
    entry = await db_session.get(PrintQueueEntry, body["id"])
    assert entry.slice_options["overrides"] == {"sparse_infill_density": "20%"}


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_enqueue_rejects_bad_overrides_and_missing_base(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    f, recipe = await _file_3mf(db_session, seed_file, "pfs-bad")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    r = await authenticated_client.post(
        "/api/queue", json={"file_id": f.id, "base": "file", "overrides": {"wall_loops": 99}}
    )
    assert r.status_code == 422
    r = await authenticated_client.post(
        "/api/queue", json={"file_id": f.id, "base": "recipe", "force": True}
    )
    assert r.status_code == 422
    r = await authenticated_client.post(f"/api/files/{f.id}/slice", json={"plate": 1})
    assert r.status_code == 422


@pytest.mark.usefixtures("library_root")
async def test_enqueue_file_settings_unavailable_and_nozzle_mismatch(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    f, recipe = await _file_3mf(db_session, seed_file, "pfs-422")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    # An STL has no embedded settings.
    _, stl_file, _ = await _setup(db_session, seed_file, "pfs-422b")
    r = await authenticated_client.post("/api/queue", json={"file_id": stl_file.id, "base": "file"})
    assert r.status_code == 422 and "file_settings_unavailable" in r.text
    # Nozzle mismatch against the recipe's printer profile.
    printer_profile = await db_session.get(SlicerProfile, recipe.printer_profile_id)
    printer_profile.nozzle_mm = 0.8
    await db_session.commit()
    r = await authenticated_client.post(
        "/api/queue", json={"file_id": f.id, "base": "file", "recipe_id": recipe.id, "force": True}
    )
    assert r.status_code == 422 and "file_settings_nozzle_mismatch" in r.text


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_slice_with_file_settings_keeps_file_values_and_single_override(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-slice")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    spy = _MirrorClient(sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: spy)

    r = await authenticated_client.post(f"/api/files/{f.id}/slice", json={"base": "file"})
    assert r.status_code == 201, r.text
    body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    assert body["state"] == "done", body
    assert spy.kwargs["process_profile"] is None
    assert spy.kwargs["printer_profile"] == {"name": "printer"}
    # Slot 0 resolves to the synced profile; slot 1 keeps its embedded values.
    fils = spy.kwargs["filament_profiles"]
    assert fils[0] == {"name": "sunlu"} and fils[1]["name"] == "Generic PETG"
    sliced = await db_session.get(File, body["sliced_file_id"])
    assert "- file settings (s" in sliced.rel_path and "override" not in sliced.rel_path
    eff = sliced.source_meta["effective"]
    assert eff["layer_height"] == 0.12 and eff["sparse_infill_density"] == "40%"
    assert eff["filament_settings_id"] == ["SUNLU PLA+ 2.0", "Generic PETG"]
    assert "override_mismatch" not in sliced.source_meta

    # One infill override changes only that key.
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice",
        json={"base": "file", "overrides": {"sparse_infill_density": "20%"}},
    )
    assert r.status_code == 201, r.text
    body2 = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    assert body2["state"] == "done", body2
    sliced2 = await db_session.get(File, body2["sliced_file_id"])
    assert ", 1 override (" in sliced2.rel_path
    eff2 = sliced2.source_meta["effective"]
    assert {k: v for k, v in eff2.items() if eff[k] != v} == {"sparse_infill_density": "20%"}
    assert sliced2.source_meta["overrides"] == {"sparse_infill_density": "20%"}
    assert "override_mismatch" not in sliced2.source_meta


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_override_the_slicer_ignored_is_recorded_as_mismatch(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-mm")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    spy = _MirrorClient(sliced_3mf_bytes, drop=("wall_loops",))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: spy)
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"base": "file", "overrides": {"wall_loops": 6}}
    )
    body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    sliced = await db_session.get(File, body["sliced_file_id"])
    assert sliced.source_meta["override_mismatch"] == ["wall_loops"]


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_filament_override_replaces_only_that_slot(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-fil")
    petg = SlicerProfile(name="Other PETG", kind=ProfileKind.FILAMENT, data={"name": "other"})
    db_session.add(petg)
    await db_session.commit()
    await db_session.refresh(petg)
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    spy = _MirrorClient(sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: spy)
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice",
        json={"base": "file", "overrides": {"filament_profile_ids": {"1": petg.id}}},
    )
    assert r.status_code == 201, r.text
    assert [p["name"] for p in spy.kwargs["filament_profiles"]] == ["sunlu", "other"]


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_slice_without_a_resolvable_printer_profile_fails_clearly(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-nopp")
    prof = (
        await db_session.execute(
            __import__("sqlalchemy")
            .select(SlicerProfile)
            .where(SlicerProfile.name == FULL_CFG["printer_settings_id"])
        )
    ).scalar_one()
    await db_session.delete(prof)
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: _MirrorClient(sliced_3mf_bytes))
    r = await authenticated_client.post(f"/api/files/{f.id}/slice", json={"base": "file"})
    assert r.status_code == 201, r.text
    body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    assert body["state"] == "failed" and "printer_profile_unresolved" in (body["error"] or "")
    assert uuid.UUID(body["id"])


# --- review fixes: DB-free ---------------------------------------------------


def test_filament_stub_carries_every_per_filament_vector():
    cfg = {
        **FULL_CFG,
        "nozzle_temperature": ["210", "250"],
        "hot_plate_temp": ["55", "80"],
        "fan_max_speed": ["100", "90"],
        "cool_plate_temp_initial_layer": ["35", "70"],
        "pressure_advance": ["0.02", "0.04"],
        "close_fan_the_first_x_layers": ["1", "3"],
        "nozzle_diameter": ["0.4", "0.4"],  # printer-side: never a filament key
        "printer_extruder_id": ["1", "2"],
        "wall_loops": "3",
    }
    fp = plates3mf.embedded_filament_profile(cfg, 1)
    assert fp["nozzle_temperature"] == ["250"] and fp["hot_plate_temp"] == ["80"]
    assert fp["fan_max_speed"] == ["90"] and fp["pressure_advance"] == ["0.04"]
    assert fp["cool_plate_temp_initial_layer"] == ["70"]
    assert fp["close_fan_the_first_x_layers"] == ["3"]
    assert "nozzle_diameter" not in fp and "printer_extruder_id" not in fp
    assert "wall_loops" not in fp


def test_summary_has_printer_model_key():
    got = plates3mf.read_embedded_process(zipfile.ZipFile(io.BytesIO(_project())))
    assert got["printer_model_key"] == "a1mini"


def test_enum_overrides_are_literals_and_layer_is_capped_by_nozzle():
    from app.schemas.slice_overrides import layer_height_problem

    SliceOverrides(sparse_infill_pattern="gyroid", support_type="tree(auto)", brim_type="no_brim")
    for bad in (
        {"sparse_infill_pattern": "swirly"},
        {"support_type": "banana"},
        {"brim_type": "huge"},
    ):
        with pytest.raises(ValidationError):
            SliceOverrides(**bad)
    assert layer_height_problem({"layer_height": 0.3}, 0.4) is None
    assert layer_height_problem({"layer_height": 0.31}, 0.4).startswith("layer_height_too_tall")
    assert layer_height_problem({"layer_height": 0.6}, None) is None
    assert layer_height_problem({}, 0.4) is None


def test_slice_job_in_takes_printer_id():
    from app.schemas.slicing import SliceJobIn

    assert SliceJobIn(base="file", printer_id=3).printer_id == 3
    assert SliceJobIn(base="file").printer_id is None


async def test_backfill_sniff_does_not_mark_done_when_a_read_failed(monkeypatch):
    from app.tasks import pipeline

    class _R:
        marked = False

        def exists(self, key):
            return False

        def set(self, *a, **k):
            _R.marked = True

    class _Sess:
        def execute(self, *_a, **_k):
            class _Res:
                def scalars(self):
                    return self

                def all(self):
                    return ["h1"]

            return _Res()

    class _Ctx:
        def __enter__(self):
            return _Sess()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(pipeline.base, "sync_session", lambda: _Ctx())
    monkeypatch.setattr(pipeline, "get_sync_redis", lambda url: _R())
    monkeypatch.setattr(pipeline, "_blob_has_plate_gcode", lambda *a: None)
    pipeline.backfill_sliced_sniff()
    assert _R.marked is False
    monkeypatch.setattr(pipeline, "_blob_has_plate_gcode", lambda *a: False)
    pipeline.backfill_sliced_sniff()
    assert _R.marked is True


# --- review fixes: DB-backed -------------------------------------------------


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_printer_given_never_falls_back_to_the_files_profile(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    from app.models import Printer
    from app.models.enums import PrinterKind

    f, _ = await _file_3mf(db_session, seed_file, "pfs-pnomatch")
    # A printer of another model: the file-named A1 mini profile must NOT be used.
    p = Printer(
        name="x1", kind=PrinterKind.BAMBU_LAN, host="h", serial="s-x1", model="X1C",
        access_code_enc=b"", enabled=True,
    )  # fmt: skip
    db_session.add(p)
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"base": "file", "printer_id": p.id}
    )
    assert r.status_code == 422 and "printer_profile_unresolved" in r.text
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"base": "file", "printer_id": 999999}
    )
    assert r.status_code == 404
    # No printer: the name match on the file's printer_settings_id still works.
    r = await authenticated_client.post(f"/api/files/{f.id}/slice", json={"base": "file"})
    assert r.status_code == 201, r.text


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_no_printer_and_no_name_match_is_422(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    from sqlalchemy import delete

    f, _ = await _file_3mf(db_session, seed_file, "pfs-nomatch")
    await db_session.execute(
        delete(SlicerProfile).where(SlicerProfile.name == FULL_CFG["printer_settings_id"])
    )
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    r = await authenticated_client.post(f"/api/files/{f.id}/slice", json={"base": "file"})
    assert r.status_code == 422 and "printer_profile_unresolved" in r.text


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_slice_job_printer_id_resolves_the_printer_profile(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    from app.models import Printer
    from app.models.enums import PrinterKind

    f, _ = await _file_3mf(db_session, seed_file, "pfs-pid")
    other = SlicerProfile(
        name="Other A1M 0.4",
        kind=ProfileKind.PRINTER,
        printer_model="Bambu Lab A1 mini",
        nozzle_mm=0.4,
        data={"name": "other-printer"},
    )
    p = Printer(
        name="a1m", kind=PrinterKind.BAMBU_LAN, host="h", serial="s-a1m", model="A1 mini",
        access_code_enc=b"", enabled=True, nozzle_mm=0.4,
    )  # fmt: skip
    db_session.add_all([other, p])
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    spy = _MirrorClient(sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: spy)
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"base": "file", "printer_id": p.id}
    )
    assert r.status_code == 201, r.text
    body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    assert body["state"] == "done", body
    # The file-named profile wins among the printer's candidates.
    assert spy.kwargs["printer_profile"] == {"name": "printer"}


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_layer_height_over_the_nozzle_cap_is_422(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-layer")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"base": "file", "overrides": {"layer_height": 0.4}}
    )
    assert r.status_code == 422 and "layer_height_too_tall" in r.text


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_recipe_filament_override_is_validated_and_never_extends(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, recipe = await _file_3mf(db_session, seed_file, "pfs-rfil")
    fil = SlicerProfile(name="rf", kind=ProfileKind.FILAMENT, data={"name": "rf"})
    proc = SlicerProfile(name="rproc", kind=ProfileKind.PROCESS, data={})
    db_session.add_all([fil, proc])
    await db_session.commit()
    await db_session.refresh(fil)
    await db_session.refresh(proc)
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: FakeClient(sliced_3mf_bytes))

    async def _run(ov: dict) -> dict:
        r = await authenticated_client.post(
            f"/api/files/{f.id}/slice", json={"recipe_id": recipe.id, "overrides": ov}
        )
        assert r.status_code == 201, r.text
        return (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()

    beyond = await _run({"filament_profile_ids": {"1": fil.id}})
    assert beyond["state"] == "failed" and "beyond the recipe" in beyond["error"]
    wrong_kind = await _run({"filament_profile_ids": {"0": proc.id}})
    assert wrong_kind["state"] == "failed" and "not found" in wrong_kind["error"]
    missing = await _run({"filament_profile_ids": {"0": 999999}})
    assert missing["state"] == "failed" and "not found" in missing["error"]
    ok = await _run({"filament_profile_ids": {"0": fil.id}})
    assert ok["state"] == "done", ok


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_legacy_file_settings_with_recipe_uses_the_files_filaments(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    """Deliberate change: ``file_settings=true`` + ``recipe_id`` keeps the FILE's
    filaments; the recipe only supplies the printer profile."""
    f, recipe = await _file_3mf(db_session, seed_file, "pfs-legacy")
    recipe_fil = SlicerProfile(
        name="Recipe PLA", kind=ProfileKind.FILAMENT, data={"name": "recipe-fil"}
    )
    db_session.add(recipe_fil)
    await db_session.commit()
    await db_session.refresh(recipe_fil)
    recipe.filament_profile_ids = [recipe_fil.id]
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    spy = _MirrorClient(sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: spy)
    r = await authenticated_client.post(
        f"/api/files/{f.id}/slice", json={"file_settings": True, "recipe_id": recipe.id}
    )
    assert r.status_code == 201, r.text
    body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
    assert body["state"] == "done", body
    names = [p["name"] for p in spy.kwargs["filament_profiles"]]
    assert "recipe-fil" not in names and names[0] == "sunlu"
    assert spy.kwargs["process_profile"] is None


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_identical_reslice_drops_stale_override_meta(
    authenticated_client: httpx.AsyncClient,
    db_session,
    seed_file,
    monkeypatch: pytest.MonkeyPatch,
    sliced_3mf_bytes: bytes,
) -> None:
    f, _ = await _file_3mf(db_session, seed_file, "pfs-reuse")
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: FakeClient(sliced_3mf_bytes))

    async def _run(payload: dict) -> int:
        r = await authenticated_client.post(f"/api/files/{f.id}/slice", json=payload)
        assert r.status_code == 201, r.text
        body = (await authenticated_client.get(f"/api/slice-jobs/{r.json()['id']}")).json()
        assert body["state"] == "done", body
        return body["sliced_file_id"]

    first = await _run({"base": "file", "overrides": {"wall_loops": 5}})
    sliced = await db_session.get(File, first)
    assert sliced.source_meta["overrides"] == {"wall_loops": 5}
    second = await _run({"base": "file"})
    assert second == first
    await db_session.refresh(sliced)
    assert "overrides" not in (sliced.source_meta or {})
    assert "override_mismatch" not in (sliced.source_meta or {})


@pytest.mark.usefixtures("library_root", "_project_fetch")
async def test_revision_files_carry_embedded_and_printers_carry_model_key(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    from app.models import Printer
    from app.models.enums import PrinterKind
    from app.services import file_settings

    f, _ = await _file_3mf(db_session, seed_file, "pfs-explorer")
    r = await authenticated_client.get(f"/api/revisions/{f.revision_id}")
    assert r.status_code == 200, r.text
    files = {x["rel_path"]: x for x in r.json()["files"]}
    emb = files["part.3mf"]["embedded"]
    assert emb["printer_model_key"] == "a1mini" and emb["nozzle_mm"] == 0.4
    # Cached by blob hash: a second request never re-reads the zip.
    calls = []
    orig = file_settings._read_ranged
    file_settings._read_ranged = lambda *a: calls.append(a) or orig(*a)
    try:
        r2 = await authenticated_client.get(f"/api/revisions/{f.revision_id}")
    finally:
        file_settings._read_ranged = orig
    assert r2.status_code == 200 and calls == []

    p = Printer(
        name="a1m-key", kind=PrinterKind.BAMBU_LAN, host="h", serial="s-key",
        model="Bambu Lab A1 mini", access_code_enc=b"", enabled=True,
    )  # fmt: skip
    db_session.add(p)
    await db_session.commit()
    pr = await authenticated_client.get(f"/api/printers/{p.id}")
    assert pr.status_code == 200, pr.text
    assert pr.json()["model_key"] == "a1mini"


async def test_embedded_storage_failure_is_cached_briefly(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    from app.services import file_settings, storage_backends

    calls = []

    async def _boom(*a):
        calls.append(1)
        raise OSError("down")

    monkeypatch.setattr(storage_backends, "resolve_backend_for_file", _boom)
    blob = SimpleNamespace(format=BlobFormat.THREEMF, hash="failhash-1")
    file_settings._failed.clear()
    for _ in range(3):
        assert await file_settings.embedded_for_file(None, None, SimpleNamespace(), blob) is None
    assert len(calls) == 1
