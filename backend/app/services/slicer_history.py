"""History of slicer profiles and print recipes: one row per edit, holding
what the edit replaced, who made it and how it arrived."""

from __future__ import annotations

import copy

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models import PrintRecipe, SlicerProfile, SlicerVersion
from app.services.mcp_guard import current_origin

_FIELDS: dict[type, tuple[str, ...]] = {
    SlicerProfile: ("name", "kind", "printer_model", "nozzle_mm", "data", "source"),
    PrintRecipe: (
        "name",
        "printer_profile_id",
        "process_profile_id",
        "filament_profile_ids",
        "bed_type",
        "options",
        "target_printer_id",
        "target_printer_model",
        "fanout",
        "n",
    ),
}


def snapshot(row: SlicerProfile | PrintRecipe) -> dict:
    """The row's content. Take it before changing the row."""
    return {f: copy.deepcopy(getattr(row, f)) for f in _FIELDS[type(row)]}


def record(
    db: AsyncSession | Session,
    row: SlicerProfile | PrintRecipe,
    before: dict,
    user_id: int | None,
) -> None:
    """Add a version if ``row`` no longer matches ``before``; the caller commits."""
    if snapshot(row) == before:
        return
    origin = current_origin()
    owner = "profile_id" if isinstance(row, SlicerProfile) else "recipe_id"
    db.add(
        SlicerVersion(
            **{owner: row.id},
            snapshot=before,
            user_id=user_id,
            via=origin.via,
            via_id=origin.via_id,
            via_label=origin.via_label,
        )
    )
