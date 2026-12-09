"""``GET /recipes/{id}/settings``: the values a recipe prints with."""

from __future__ import annotations

import httpx

from app.models import PrintRecipe
from app.models.enums import ProfileKind
from app.models.slicing import SlicerProfile
from app.services.file_settings import recipe_settings_summary


def test_recipe_settings_summary_is_null_safe():
    out = recipe_settings_summary(
        {"layer_height": "0.12", "wall_loops": "3", "enable_support": "1", "brim_type": 5},
        [
            ("PLA A", {"filament_type": ["PLA"], "default_filament_colour": ["#ff8800"]}),
            ("PETG B", {"filament_type": "PETG", "filament_colour": ["#001122"]}),
            (None, None),
        ],
        "Printer",
        "Proc",
    )
    s = out["settings"]
    assert s["layer_height"] == 0.12 and s["wall_loops"] == 3 and s["enable_support"] is True
    assert s["brim_type"] is None and s["sparse_infill_density"] is None
    assert out["filaments"] == [
        {"slot": 0, "settings_id": "PLA A", "type": "PLA", "colour": "#FF8800"},
        {"slot": 1, "settings_id": "PETG B", "type": "PETG", "colour": "#001122"},
        {"slot": 2, "settings_id": None, "type": None, "colour": None},
    ]
    assert out["printer_settings_id"] == "Printer" and out["print_settings_id"] == "Proc"


async def test_recipe_settings_resolves_inherits(
    authenticated_client: httpx.AsyncClient, db_session
) -> None:
    from sqlalchemy import delete

    def prof(name, kind, data):
        return SlicerProfile(name=name, kind=kind, data={"name": name, **data})

    printer = prof("rs-printer", ProfileKind.PRINTER, {})
    parent = prof(
        "rs-parent",
        ProfileKind.PROCESS,
        {"layer_height": "0.2", "wall_loops": "3", "sparse_infill_pattern": "gyroid"},
    )
    child = prof("rs-child", ProfileKind.PROCESS, {"inherits": "rs-parent", "wall_loops": "5"})
    fil = prof(
        "rs-fil",
        ProfileKind.FILAMENT,
        {"filament_type": ["PLA"], "default_filament_colour": ["#112233"]},
    )
    db_session.add_all([printer, parent, child, fil])
    await db_session.commit()
    recipe = PrintRecipe(
        name="rs-recipe",
        printer_profile_id=printer.id,
        process_profile_id=child.id,
        filament_profile_ids=[fil.id, None],
        bed_type="Cool Plate",
        options={},
    )
    db_session.add(recipe)
    await db_session.commit()
    try:
        r = await authenticated_client.get(f"/api/recipes/{recipe.id}/settings")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["settings"]["layer_height"] == 0.2  # from the parent
        assert body["settings"]["wall_loops"] == 5  # child wins
        assert body["settings"]["sparse_infill_pattern"] == "gyroid"
        assert body["settings"]["brim_type"] is None
        assert body["filaments"][0] == {
            "slot": 0, "settings_id": "rs-fil", "type": "PLA", "colour": "#112233"
        }  # fmt: skip
        assert body["filaments"][1]["settings_id"] is None
        assert body["printer_settings_id"] == "rs-printer"
        assert body["print_settings_id"] == "rs-child"
        assert (await authenticated_client.get("/api/recipes/99999999/settings")).status_code == 404
    finally:
        await db_session.execute(delete(PrintRecipe).where(PrintRecipe.name == "rs-recipe"))
        await db_session.execute(delete(SlicerProfile).where(SlicerProfile.name.like("rs-%")))
        await db_session.commit()
