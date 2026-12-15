"""Overlay the spools assigned in the app onto a printer's reported trays.

What the user registered (material, colour, slicer preset id, temps, remaining weight) beats
what the printer reports for the same slot; the printer's data is the fallback. Used for the
OrcaSlicer launch preload and for the proxy printer's AMS report, so both agree.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.inventory import Spool, SpoolSlot
from app.services.spool_inventory import remaining_g, split_tray

Overlay = dict[tuple[int, int], dict[str, Any]]  # (ams_unit, slot) -> tray fields


def spool_fields(s: Spool) -> dict[str, Any]:
    """The tray fields a spool defines (only the ones it has a value for)."""
    out: dict[str, Any] = {"material": s.material_type, "tray_type": s.material_type}
    if s.color_hex:
        out["color"] = s.color_hex
    if s.tray_info_idx:
        out["tray_info_idx"] = s.tray_info_idx
    if s.orca_preset:
        out["orca_preset"] = s.orca_preset
    if s.brand:
        out["sub_brand"] = f"{s.brand} {s.material_type}"
    if s.nozzle_temp_min:
        out["nozzle_min"] = s.nozzle_temp_min
    if s.nozzle_temp_max:
        out["nozzle_max"] = s.nozzle_temp_max
    if s.label_weight_g and s.label_weight_g > 0:
        out["remain_pct"] = max(0, min(100, round(100 * remaining_g(s) / s.label_weight_g)))
    return out


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def overlay_state(state: dict | None, overlay: Overlay) -> dict | None:
    """``state`` with the assigned spools' fields on their trays (a copy; None stays None)."""
    if not isinstance(state, dict) or not overlay:
        return state
    trays = []
    for t in state.get("trays") or []:
        if not isinstance(t, dict):
            trays.append(t)
            continue
        unit, num = _int(t.get("ams_unit")), _int(t.get("tray"))
        if (unit is None or num is None) and _int(t.get("slot")) is not None:
            unit, num = split_tray(t["slot"])
        fields = overlay.get((unit, num)) if unit is not None and num is not None else None
        if fields is None or not (t.get("color") or t.get("material") or t.get("tray_type")):
            trays.append(t)  # nothing assigned, or the printer says the slot is empty
            continue
        merged = {**t, **fields}
        if "tray_info_idx" not in fields:
            # the printer's preset id only describes the printer's own material
            same = (
                str(t.get("material") or t.get("tray_type") or "").lower()
                == str(fields["material"]).lower()
            )
            if not same:
                merged["tray_info_idx"] = ""
        same = (
            str(t.get("material") or t.get("tray_type") or "").lower()
            == str(fields["material"]).lower()
        )
        if not same:  # the rest of the printer's data describes another filament
            for k in ("nozzle_min", "nozzle_max", "sub_brand", "tray_uuid"):
                if k not in fields:
                    merged.pop(k, None)
        trays.append(merged)
    out = {**state, "trays": trays}
    ext = state.get("ext_tray")
    if isinstance(ext, dict):
        fields = overlay.get((255, 254))
        if fields is not None and (ext.get("color") or ext.get("material") or ext.get("tray_type")):
            out["ext_tray"] = {**ext, **fields}
    return out


def _rows_to_overlay(rows) -> Overlay:
    return {(slot.ams_unit, slot.slot): spool_fields(spool) for slot, spool in rows}


def load_overlay(session: Session, printer_id: int) -> Overlay:
    rows = session.execute(
        select(SpoolSlot, Spool)
        .join(Spool, Spool.id == SpoolSlot.spool_id)
        .where(SpoolSlot.printer_id == printer_id)
    ).all()
    return _rows_to_overlay(rows)


async def aload_overlay(db: AsyncSession, printer_id: int) -> Overlay:
    rows = (
        await db.execute(
            select(SpoolSlot, Spool)
            .join(Spool, Spool.id == SpoolSlot.spool_id)
            .where(SpoolSlot.printer_id == printer_id)
        )
    ).all()
    return _rows_to_overlay(rows)
