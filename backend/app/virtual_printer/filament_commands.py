"""OrcaSlicer -> app filament sync: an ``ams_filament_setting`` MQTT command sent to the proxy.

OrcaSlicer's Device tab edits an AMS slot by publishing ``print.command =
"ams_filament_setting"`` (``ams_id``, ``tray_id``, ``tray_info_idx``, ``tray_color`` RRGGBBAA,
``tray_type``, ``nozzle_temp_min/max``, ``setting_id``). The proxy:

1. forwards it to the real printer as ``ams_slot_configure`` (same validated command printerd
   already executes for the app's slot dialog);
2. writes the preset id and nozzle temps onto the spool assigned to that slot. Material is never
   changed (the spool is the user's inventory record) and the colour only when the spool has none;
3. publishes ``printer.spools_changed`` so the mirror re-pushes, then acks like a real printer.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.config import Settings
from app.printers import commands as cmds
from app.printers.base import command_channel
from app.services import printer_events, spool_inventory
from app.services.redis_pool import get_async_redis
from app.tasks import base

log = logging.getLogger("virtual_printer.filament_commands")

COMMAND = "ams_filament_setting"


def _int(v: Any) -> int | None:
    try:
        return None if isinstance(v, bool) or v is None else int(v)
    except (TypeError, ValueError):
        return None


def parse(pr: dict) -> dict | None:
    """Validated ``ams_slot_configure`` args from an Orca payload, or None when unusable."""
    unit, slot = _int(pr.get("ams_id")), _int(pr.get("tray_id"))
    if unit is None or slot is None:
        return None
    if unit == spool_inventory.EXTERNAL_UNIT:
        slot = spool_inventory.EXTERNAL_SLOT  # Orca sends tray_id 254 (or 0) for the external spool
    lo, hi = _int(pr.get("nozzle_temp_min")), _int(pr.get("nozzle_temp_max"))
    args = {
        "ams_id": unit,
        "tray_id": slot,
        "tray_info_idx": str(pr.get("tray_info_idx") or pr.get("setting_id") or ""),
        "tray_type": str(pr.get("tray_type") or ""),
        "sub_brand": "",
        "color": pr.get("tray_color"),
        "nozzle_min": lo if lo is not None else 0,
        "nozzle_max": hi if hi is not None else (lo or 0),
    }
    try:
        return cmds.validate("ams_slot_configure", args)
    except cmds.CommandError:
        return None


def update_spool(printer_id: int, args: dict) -> bool:
    """Apply the setting to the slot's spool (if any). True when a spool changed."""
    with base.sync_session() as s:
        spool = spool_inventory.spool_for_tray(
            s, printer_id, spool_inventory.global_tray(args["ams_id"], args["tray_id"])
        )
        if spool is None:
            return False
        if args["tray_info_idx"]:
            if spool.tray_info_idx != args["tray_info_idx"]:
                spool.orca_preset = None  # the exact preset no longer applies
            spool.tray_info_idx = args["tray_info_idx"]
        if args["nozzle_max"]:
            spool.nozzle_temp_min, spool.nozzle_temp_max = args["nozzle_min"], args["nozzle_max"]
        if not spool.color_hex and args["color"][:6] != "000000":
            spool.color_hex = "#" + args["color"][:6]
        s.commit()
        return True


async def _forward(settings: Settings, printer_id: int, args: dict) -> None:
    client = get_async_redis(settings.redis_url)
    try:
        await client.publish(
            command_channel(printer_id),
            json.dumps({"command": "ams_slot_configure", "args": args, "request_id": ""}),
        )
    finally:
        await client.aclose()


async def handle(settings: Settings, printer_id: int, pr: dict) -> dict:
    """Process one command; returns the report to publish back to the slicer."""
    args = parse(pr)
    ok = args is not None
    if args is not None:
        try:
            await asyncio.to_thread(update_spool, printer_id, args)
            await _forward(settings, printer_id, args)
            await printer_events.anotify_spools_url(settings.redis_url, printer_id)
        except Exception:
            log.exception("filament setting failed")
            ok = False
    return {
        "print": {
            "command": COMMAND,
            "sequence_id": str(pr.get("sequence_id", "0")),
            "ams_id": pr.get("ams_id"),
            "tray_id": pr.get("tray_id"),
            "slot_id": pr.get("slot_id", pr.get("tray_id")),
            # Orca reads these back from the ack with .get<int>() / .get<string>(): echo, never null
            "tray_info_idx": pr.get("tray_info_idx", ""),
            "tray_color": pr.get("tray_color", ""),
            "tray_type": pr.get("tray_type", ""),
            "nozzle_temp_min": _int(pr.get("nozzle_temp_min")) or 0,
            "nozzle_temp_max": _int(pr.get("nozzle_temp_max")) or 0,
            "setting_id": pr.get("setting_id", ""),
            "result": "success" if ok else "fail",
            "reason": "" if ok else "invalid filament setting",
        }
    }


def denied(pr: dict) -> dict:
    """Failure ack for a user without control access to the printer."""
    return {
        "print": {
            "command": pr.get("command", COMMAND),
            "sequence_id": str(pr.get("sequence_id", "0")),
            "result": "fail",
            "reason": "printer access denied",
        }
    }
