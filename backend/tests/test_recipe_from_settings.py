"""``POST /files/{id}/recipe-from-settings``: a recipe cut from a 3MF's own
settings (+ overrides), and the shared "embedded process + overrides" builder."""

from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from app.models.enums import BlobFormat, BlobKind, ProfileKind
from app.models.library import Model, Revision
from app.models.slicing import SlicerProfile
from app.schemas.slice_overrides import effective_process_settings

PS = "Metadata/project_settings.config"

CFG = {
    "layer_height": "0.12",
    "nozzle_diameter": ["0.4"],
    "printer_settings_id": "Bambu Lab A1 mini 0.4 nozzle",
    "sparse_infill_density": "40%",
    "sparse_infill_pattern": "gyroid",
    "wall_loops": "3",
    "enable_support": "0",
    "curr_bed_type": "Cool Plate",
    "filament_settings_id": ["SUNLU PLA+ 2.0", "Custom Mystery"],
    "filament_type": ["PLA", "PETG"],
    "filament_colour": ["#FF8800", "#001122"],
    "nozzle_temperature": ["210", "245"],
    "nozzle_temperature_initial_layer": ["215", "250"],
}


def _3mf(cfg: dict | None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if cfg is not None:
            zf.writestr(PS, json.dumps(cfg))
    return buf.getvalue()


# --- pure builder ----------------------------------------------------------


def test_effective_process_settings_applies_only_the_overridden_keys():
    base = {
        "layer_height": 0.12,
        "sparse_infill_density": "40%",
        "wall_loops": 3,
        "enable_support": False,
        "brim_type": None,
    }
    assert effective_process_settings(base, None) == {
        "layer_height": "0.12",
        "sparse_infill_density": "40%",
        "wall_loops": "3",
        "enable_support": "0",
    }
    got = effective_process_settings(base, {"wall_loops": 5, "enable_support": True})
    assert got["wall_loops"] == "5" and got["enable_support"] == "1"
    assert got["layer_height"] == "0.12" and got["sparse_infill_density"] == "40%"
    assert effective_process_settings(None, {"layer_height": 0.2}) == {"layer_height": "0.2"}
    assert effective_process_settings({"unknown": 1}, None) == {}


def test_process_data_carries_every_process_key_and_no_printer_or_filament_keys():
    from app.services.file_settings import build_process_data, process_key_set

    process = {f"proc_key_{i}": f"v{i}" for i in range(17)} | {
        "outer_wall_speed": ["60"],
        "seam_position": "aligned",
        "ironing_type": "no ironing",
    }
    cfg = {
        **process,
        "layer_height": "0.12",
        "wall_loops": "3",
        "print_settings_id": "my print",
        "printer_settings_id": "my printer",
        "nozzle_diameter": ["0.4"],
        "printer_model": "A1M",
        "filament_type": ["PLA"],
        "nozzle_temperature": ["210"],
        "cool_plate_temp": ["35"],
    }
    # Fallback 3 (no synced process profile): heuristic exclusion.
    keys = process_key_set(cfg, {}, "my print", other_keys={"nozzle_temperature"})
    got = build_process_data(cfg, keys, {"wall_loops": 6})
    assert set(process) <= set(got)
    assert all(got[k] == v for k, v in process.items())
    assert got["wall_loops"] == "6" and got["layer_height"] == "0.12"
    for bad in ("nozzle_diameter", "printer_model", "filament_type", "nozzle_temperature",
                "cool_plate_temp", "print_settings_id", "printer_settings_id"):  # fmt: skip
        assert bad not in got
    # Named profile (inherits resolved) wins over the heuristic.
    profiles = {
        "base": {"layer_height": "x", "outer_wall_speed": ["1"]},
        "my print": {"inherits": "base", "wall_loops": "2", "name": "my print"},
    }
    keys = process_key_set(cfg, profiles, "my print")
    assert keys == {"layer_height", "outer_wall_speed", "wall_loops"}
    # Union fallback when the named profile is absent.
    assert process_key_set(cfg, profiles, "nope") == keys
    # A user-changed Orca-only key absent from the named preset but present in
    # another synced process profile is kept.
    cfg2 = {**cfg, "orca_only_key": "1"}
    profiles2 = {**profiles, "other": {"orca_only_key": "0"}}
    assert "orca_only_key" in process_key_set(cfg2, profiles2, "my print")
    # Heuristic tier drops Orca bookkeeping keys.
    cfg3 = {
        **cfg,
        "different_settings_to_system": ["x"],
        "filament_ids": ["a"],
        "inherits": "z",
        "print_compatible_printers": [],
        "upward_compatible_machine": [],
    }
    got3 = process_key_set(cfg3, {}, None)
    for bad in ("different_settings_to_system", "filament_ids", "inherits",
                "print_compatible_printers", "upward_compatible_machine"):  # fmt: skip
        assert bad not in got3


# --- endpoint --------------------------------------------------------------


async def _seed(db, seed_file, slug: str, cfg: dict | None = CFG):
    model = Model(slug=slug, name=slug)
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
        _3mf(cfg),
        blob_format=BlobFormat.THREEMF,
        blob_kind=BlobKind.MESH,
    )
    printer = SlicerProfile(
        name=f"{slug} printer",
        kind=ProfileKind.PRINTER,
        printer_model="Bambu Lab A1 mini",
        nozzle_mm=0.4,
        data={"name": "printer"},
    )
    # The file's own printer id resolves by name.
    if cfg and cfg.get("printer_settings_id"):
        printer.name = cfg["printer_settings_id"]
    db.add(printer)
    await db.commit()
    await db.refresh(f)
    return f, printer


async def _cleanup(db, *names: str):
    from sqlalchemy import delete

    from app.models import PrintRecipe

    await db.execute(delete(PrintRecipe).where(PrintRecipe.name.in_(names)))
    from sqlalchemy import or_

    # Only this test's own profiles (xdist: other workers use other rfs- names).
    await db.execute(
        delete(SlicerProfile).where(or_(*(SlicerProfile.name.like(f"{n}%") for n in names)))
    )
    await db.commit()


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_recipe_from_settings_happy_path_with_synced_and_custom_filament(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    f, printer = await _seed(db_session, seed_file, "rfs-ok")
    synced = SlicerProfile(name="SUNLU PLA+ 2.0", kind=ProfileKind.FILAMENT, data={"name": "sunlu"})
    db_session.add(synced)
    await db_session.commit()

    r = await authenticated_client.post(
        f"/api/files/{f.id}/recipe-from-settings",
        json={"name": "  rfs-recipe  ", "overrides": {"wall_loops": 5}},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "rfs-recipe" and body["printer_profile_id"] == printer.id
    assert body["bed_type"] == "Cool Plate" and body["fanout"] == "single"
    assert body["options"] == {} and body["n"] is None and body["target_printer_id"] is None
    assert body["filament_profile_ids"][0] == synced.id

    process = await db_session.get(SlicerProfile, body["process_profile_id"])
    assert process.kind == ProfileKind.PROCESS and process.name == "rfs-recipe"
    assert process.data["layer_height"] == "0.12"
    assert process.data["sparse_infill_density"] == "40%"
    assert process.data["wall_loops"] == "5"  # only the overridden key changed
    assert process.data["sparse_infill_pattern"] == "gyroid"
    assert process.data["compatible_printers"] == [printer.name]

    custom = await db_session.get(SlicerProfile, body["filament_profile_ids"][1])
    assert custom.kind == ProfileKind.FILAMENT and custom.name == "rfs-recipe · filament 2"
    assert custom.data["nozzle_temperature"] == ["245"]
    assert custom.data["nozzle_temperature_initial_layer"] == ["250"]

    rows = (await authenticated_client.get("/api/recipes")).json()
    assert "rfs-recipe" in [x["name"] for x in rows]

    # Same name again, and an override-chosen filament.
    r = await authenticated_client.post(
        f"/api/files/{f.id}/recipe-from-settings", json={"name": "rfs-recipe"}
    )
    assert r.status_code == 409 and r.json()["detail"] == "recipe_name_taken"
    r = await authenticated_client.post(
        f"/api/files/{f.id}/recipe-from-settings",
        json={"name": "rfs-two", "overrides": {"filament_profile_ids": {"1": synced.id}}},
    )
    assert r.status_code == 201, r.text
    assert r.json()["filament_profile_ids"] == [synced.id, synced.id]
    await _cleanup(db_session, "rfs-recipe", "rfs-two")


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_recipe_from_settings_errors(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    r = await authenticated_client.post(
        "/api/files/99999999/recipe-from-settings", json={"name": "rfs-x"}
    )
    assert r.status_code == 404
    bare, _ = await _seed(db_session, seed_file, "rfs-bare", cfg=None)
    r = await authenticated_client.post(
        f"/api/files/{bare.id}/recipe-from-settings", json={"name": "rfs-x"}
    )
    assert r.status_code == 422 and "file_settings_unavailable" in r.text
    # No printer profile matches the file's printer id.
    f, printer = await _seed(db_session, seed_file, "rfs-noprinter")
    printer.name = "something else"
    await db_session.commit()
    r = await authenticated_client.post(
        f"/api/files/{f.id}/recipe-from-settings", json={"name": "rfs-x"}
    )
    assert r.status_code == 422 and "file_settings_printer_profile_unresolved" in r.text
    await _cleanup(db_session, "rfs-x")


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_recipe_from_settings_unreadable_config_is_422_and_creates_nothing(
    authenticated_client: httpx.AsyncClient, db_session, seed_file, monkeypatch
) -> None:
    from sqlalchemy import select

    from app.models import PrintRecipe
    from app.services import file_settings as fs

    async def boom(*_a, **_k):
        raise ValueError("project settings empty")

    f, _ = await _seed(db_session, seed_file, "rfs-unread")
    monkeypatch.setattr(fs, "project_config_for_file", boom)
    r = await authenticated_client.post(
        f"/api/files/{f.id}/recipe-from-settings", json={"name": "rfs-unread-r"}
    )
    assert r.status_code == 422 and "file_settings_unavailable" in r.text
    assert (
        await db_session.scalar(select(PrintRecipe).where(PrintRecipe.name == "rfs-unread-r"))
        is None
    )
    await _cleanup(db_session, "rfs-unread-r")


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_delete_recipe_removes_generated_profiles_and_allows_resave(
    authenticated_client: httpx.AsyncClient, db_session, seed_file
) -> None:
    from sqlalchemy import select

    f, _ = await _seed(db_session, seed_file, "rfs-del")
    url = f"/api/files/{f.id}/recipe-from-settings"
    r = await authenticated_client.post(url, json={"name": "rfs-del-a"})
    assert r.status_code == 201, r.text
    a = r.json()
    custom_id = a["filament_profile_ids"][1]
    # A second recipe reuses the first one's generated filament profile.
    r = await authenticated_client.post(
        url,
        json={"name": "rfs-del-b", "overrides": {"filament_profile_ids": {"1": custom_id}}},
    )
    assert r.status_code == 201, r.text
    b = r.json()

    assert (await authenticated_client.delete(f"/api/recipes/{a['id']}")).status_code == 204
    db_session.expire_all()
    # Its process profile is gone; the shared filament profile survives.
    assert await db_session.get(SlicerProfile, a["process_profile_id"]) is None
    assert await db_session.get(SlicerProfile, custom_id) is not None
    # Same name again succeeds; a taken profile name is a distinct 409.
    r = await authenticated_client.post(url, json={"name": "rfs-del-a"})
    assert r.status_code == 201, r.text
    resaved = r.json()
    names = [(await db_session.get(SlicerProfile, i)).name for i in resaved["filament_profile_ids"]]
    assert "rfs-del-a · filament 2 (2)" in names  # the shared survivor keeps its name
    taken = SlicerProfile(name="rfs-del-c", kind=ProfileKind.PROCESS, data={"name": "x"})
    db_session.add(taken)
    await db_session.commit()
    r = await authenticated_client.post(url, json={"name": "rfs-del-c"})
    assert r.status_code == 409 and r.json()["detail"].startswith("profile_name_taken")
    assert "rfs-del-c" in r.json()["detail"]

    # Last reference gone: the filament profile is removed too.
    assert (await authenticated_client.delete(f"/api/recipes/{b['id']}")).status_code == 204
    db_session.expire_all()
    assert await db_session.get(SlicerProfile, custom_id) is None
    left = await db_session.scalars(select(SlicerProfile).where(SlicerProfile.name == "rfs-del-b"))
    assert left.first() is None
    await _cleanup(db_session, "rfs-del-a", "rfs-del-b", "rfs-del-c")
