"""History of slicer profiles and print recipes: one row per edit, holding
what the edit replaced, who made it and how it arrived. Host settings and
scripts are never stored, and only the newest ``KEEP`` versions stay."""

from __future__ import annotations

import copy

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import PrintRecipe, SlicerProfile, SlicerVersion
from app.models.enums import ProfileSource
from app.pipeline.sanitize3mf import UNSAFE_KEYS
from app.services.mcp_guard import current_origin
from app.services.profile_sanitize import sanitize_profile

KEEP = 50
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


def lock(session: Session, row: SlicerProfile | PrintRecipe) -> None:
    """Re-read ``row`` under a row lock, before ``snapshot``, so that edits of
    one row take turns. ``FOR NO KEY UPDATE``: queueing a recipe isn't held up."""
    session.refresh(row, with_for_update={"key_share": True})


def snapshot(row: SlicerProfile | PrintRecipe) -> dict:
    """The row's content, cleaned. Take it before changing the row."""
    out = {f: copy.deepcopy(getattr(row, f)) for f in _FIELDS[type(row)]}
    if isinstance(out.get("data"), dict):
        data = {k: v for k, v in out["data"].items() if k not in UNSAFE_KEYS}
        out["data"] = sanitize_profile(data)[0]
    return out


def record(
    session: Session,
    row: SlicerProfile | PrintRecipe,
    before: dict,
    user_id: int | None,
) -> None:
    """Add a version if ``row`` no longer matches ``before``; the caller holds
    ``lock`` and commits. A row still ``synced`` is a copy of the slicer's own."""
    if snapshot(row) == before or getattr(row, "source", None) is ProfileSource.SYNCED:
        return
    owner = "profile_id" if isinstance(row, SlicerProfile) else "recipe_id"
    mine = getattr(SlicerVersion, owner) == row.id
    version = (session.scalar(select(func.max(SlicerVersion.version)).where(mine)) or 0) + 1
    origin = current_origin()
    session.add(
        SlicerVersion(
            **{owner: row.id},
            version=version,
            snapshot=before,
            user_id=user_id,
            via=origin.via,
            via_id=origin.via_id,
            via_label=origin.via_label,
        )
    )
    session.execute(delete(SlicerVersion).where(mine, SlicerVersion.version <= version - KEEP))
