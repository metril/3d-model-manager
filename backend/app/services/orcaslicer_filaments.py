"""The filaments a printer has loaded, shaped for the OrcaSlicer launcher's preload.

Built from printerd's merged state in Redis (``printer:{id}:state``: ``trays`` and
``nozzle_mm``). Tolerant by design: a printer with no data yields ``None`` and OrcaSlicer
just opens with its own config.
"""

from __future__ import annotations

from typing import Any

import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, visible_printer_ids
from app.models.printing import Printer
from app.services.printer_state import read_state_async
from app.services.spool_overlay import aload_overlay, overlay_state

EXTERNAL_UNIT = 255  # the external spool (slot 254): only used when nothing else is loaded
MAX_SLOTS = 16


def loaded_slots(state: dict | None) -> list[dict[str, Any]]:
    """Loaded trays in slot order: ``{slot, tray_info_idx, material, color}``."""
    raw = state.get("trays") if isinstance(state, dict) else None
    if not isinstance(raw, list):
        return []
    ams, external = [], []
    for t in raw:
        if not isinstance(t, dict) or not isinstance(t.get("slot"), int):
            continue
        color, material = t.get("color"), t.get("material")
        if not (color or material):  # an empty tray reports neither
            continue
        entry = {
            "slot": t["slot"],
            "tray_info_idx": t.get("tray_info_idx") or "",
            "material": material or "",
            "color": color or None,
        }
        if t.get("orca_preset"):
            entry["orca_preset"] = str(t["orca_preset"])
        if t.get("sub_brand"):
            entry["sub_brand"] = str(t["sub_brand"])
        (external if t.get("ams_unit") == EXTERNAL_UNIT else ams).append(entry)
    return sorted(ams or external, key=lambda s: s["slot"])[:MAX_SLOTS]


async def build_spec(
    r: aioredis.Redis, printer: Printer, db: AsyncSession | None = None
) -> dict | None:
    """``{printer_model, nozzle_mm, slots}`` for the launcher, or None when unknown. With ``db``
    the spools assigned in the app overlay the printer's own tray data."""
    if not printer.model:
        return None
    state = await read_state_async(r, printer.id)
    if db is not None:
        state = overlay_state(state, await aload_overlay(db, printer.id))
    slots = loaded_slots(state)
    nozzle = (state or {}).get("nozzle_mm") or printer.nozzle_mm
    if not slots or not isinstance(nozzle, int | float) or isinstance(nozzle, bool):
        return None
    return {"printer_model": printer.model, "nozzle_mm": float(nozzle), "slots": slots}


async def enabled_printers(db: AsyncSession, ctx: AuthContext) -> list[Printer]:
    """Enabled printers the user may see, by id."""
    stmt = select(Printer).where(Printer.enabled.is_(True)).order_by(Printer.id)
    visible = visible_printer_ids(ctx)
    if visible is not None:
        stmt = stmt.where(Printer.id.in_(visible))
    return list((await db.execute(stmt)).scalars())
