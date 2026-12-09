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
    await db.execute(delete(SlicerProfile).where(SlicerProfile.name.like("rfs-%")))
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
