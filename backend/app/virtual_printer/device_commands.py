"""OrcaSlicer Device-tab controls through the proxy printer.

OrcaSlicer's Device tab publishes control commands to the proxy exactly as it would to a real
printer (``print.gcode_line``, ``print.pause``, ``system.ledctrl``, ``xcam.xcam_control_set``...).
Each one is translated to the SAME validated command the app's own UI sends
(``app.printers.commands.DISPATCH``) and published on the printer's command channel, so printerd
applies its usual guards: motion/extrusion is refused while a print is active, the cold-extrude
check, ``stop`` marks the app job as user-stopped, and so on. Nothing is passed to the printer raw:
a ``gcode_line`` is only accepted when every line is one of the few gcodes Orca's controls send
(home, jog, extrude, temperatures, fans), anything else is refused.

Numbers are clamped to the app's limits before validation (Orca's UI can exceed them). The result
printerd writes is awaited and reported in the ack (``result`` success/fail + ``reason``), like a
real printer; unsupported commands get a failure ack so OrcaSlicer never hangs on them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any

from app.config import Settings
from app.printers import commands as cmds
from app.printers.base import cmd_result_key, command_channel
from app.services.redis_pool import get_async_redis

log = logging.getLogger("virtual_printer.device_commands")

REPLY_TIMEOUT_S = 8.0
_POLL_S = 0.1
Step = tuple[str, dict[str, Any]]


class Unsupported(Exception):
    """The command (or one of its gcode lines) has no app equivalent."""


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _clamp(v: float, lo: float, hi: float) -> int:
    return int(round(min(max(v, lo), hi)))


def _req(body: dict, key: str) -> float:
    v = _num(body.get(key))
    if v is None:
        raise Unsupported(f"{key} missing or not a number")
    return v


def temperature(target: str, value: float, extruder_id: int | None = None) -> Step:
    args: dict[str, Any] = {"target": target, "value": _clamp(value, 0, cmds._TEMP_MAX[target])}
    if extruder_id is not None:
        args["extruder_id"] = extruder_id
    return "set_temperature", args


# Orca fan index (new protocol ``fan_index`` / old ``M106 P``) -> the app's fan names.
_FANS = {1: "part", 2: "aux", 3: "chamber"}


def fan(index: float, pct: float) -> Step:
    name = _FANS.get(int(index))
    if name is None:
        raise Unsupported(f"fan {int(index)} is not controllable")
    return "set_fan", {"fan": name, "pct": _clamp(pct, 0, 100)}


def jog(axis: str, mm: float) -> Step:
    return "jog", {"axis": axis, "mm": mm}


def extrude(mm: float) -> Step:
    return "extrude", {"mm": float(min(max(mm, -100), 100))}


# -- gcode_line --------------------------------------------------------------
_PREAMBLE = frozenset({"G90", "G91", "M83", "M82", "M211", "M1002"})  # modes Orca wraps jogs in
_WORD = re.compile(r"([A-Za-z])\s*(-?\d+(?:\.\d+)?)?")


def _words(tokens: list[str]) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for t in tokens:
        m = _WORD.fullmatch(t)
        if m is None:
            raise Unsupported(f"unparsable gcode word {t!r}")
        out[m.group(1).upper()] = float(m.group(2)) if m.group(2) is not None else None
    return out


def gcode_steps(param: str) -> list[Step]:
    """The app commands equivalent to Orca's ``gcode_line``; ``[]`` for a pure mode change."""
    steps: list[Step] = []
    for raw in param.replace("\r", "").split("\n"):
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        tokens = line.split()
        op = tokens[0].upper()
        if op in _PREAMBLE:
            continue
        w = _words(tokens[1:])
        if op == "G28":
            steps.append(("home", {}))
        elif op == "G29":
            steps.append(
                ("calibrate", {"bed_leveling": True, "vibration": False, "motor_noise": False})
            )
        elif op in ("M140", "M104"):
            steps.append(temperature("bed" if op == "M140" else "nozzle", w.get("S") or 0))
        elif op == "M106":
            pct = (w.get("S") or 0) * 100 / 255  # gcode fan speed is 0-255
            steps.append(fan(w.get("P") or 1, pct))
        elif op in ("G0", "G1"):
            axes = {a: v for a, v in w.items() if a in "XYZE" and v is not None}
            if len(axes) != 1:
                raise Unsupported("only single-axis moves are supported")
            ((axis, mm),) = axes.items()
            if mm == 0:
                continue
            steps.append(extrude(mm) if axis == "E" else jog(axis, mm))
        else:
            raise Unsupported(f"gcode {op} is not supported")
    return steps


# -- command -> steps --------------------------------------------------------
def _calibration(body: dict) -> list[Step]:
    opt = int(_req(body, "option"))
    bits = {"bed_leveling": opt & 2, "vibration": opt & 4, "motor_noise": opt & 8}
    if not any(bits.values()):
        raise Unsupported("this calibration is not supported")
    return [("calibrate", {k: bool(v) for k, v in bits.items()})]


def _ams_change(body: dict) -> list[Step]:
    if int(_num(body.get("slot_id")) or 0) == 255:  # Orca's "unload" marker
        return [("unload_filament", {})]
    return [("load_filament", {"tray": int(_req(body, "target"))})]


def _print(body: dict) -> list[Step]:
    cmd = body["command"]
    if cmd in ("pause", "resume", "stop"):
        return [(cmd, {})]
    if cmd == "gcode_line":
        return gcode_steps(str(body.get("param") or ""))
    if cmd == "print_speed":
        return [("set_speed", {"level": _clamp(_req(body, "param"), 1, 4)})]
    if cmd == "back_to_center":
        return [("home", {})]
    if cmd == "set_bed_temp":
        return [temperature("bed", _req(body, "temp"))]
    if cmd == "set_nozzle_temp":
        ext = _num(body.get("extruder_index"))
        return [temperature("nozzle", _req(body, "target_temp"), None if ext is None else int(ext))]
    if cmd == "set_ctt":
        return [temperature("chamber", _req(body, "ctt_val"))]
    if cmd == "set_fan":
        return [fan(_req(body, "fan_index"), _req(body, "speed"))]
    if cmd == "set_airduct":
        return [("set_airduct", {"mode": "heating" if _req(body, "modeId") == 1 else "cooling"})]
    if cmd == "xyz_ctrl":
        axis = str(body.get("axis", "")).upper()
        if axis not in ("X", "Y", "Z"):
            raise Unsupported("axis must be X, Y or Z")
        return [jog(axis, (10 if _num(body.get("mode")) == 1 else 1) * _req(body, "dir"))]
    if cmd == "set_extrusion_length":
        return [extrude(_req(body, "length"))]
    if cmd == "select_extruder":
        return [("select_extruder", {"extruder_id": _clamp(_req(body, "extruder_index"), 0, 1)})]
    if cmd == "ams_change_filament":
        return _ams_change(body)
    if cmd == "calibration":
        return _calibration(body)
    if cmd == "print_option":
        return [
            (
                "set_print_option",
                {"option": "auto_recovery", "value": bool(body.get("auto_recovery"))},
            )
        ]
    if cmd == "skip_objects":
        return [("skip_objects", {"object_ids": body.get("obj_list")})]
    raise Unsupported(f"{cmd} is not supported")


def _system(body: dict) -> list[Step]:
    if body["command"] != "ledctrl":
        raise Unsupported(f"{body['command']} is not supported")
    node, mode = body.get("led_node"), body.get("led_mode")
    if node == "chamber_light2":
        return []  # Orca sends both nodes; the app has one light
    if node != "chamber_light" or mode not in ("on", "off"):
        raise Unsupported("only the chamber light on/off is supported")
    return [("set_light", {"on": mode == "on"})]


def _xcam(body: dict) -> list[Step]:
    if body["command"] != "xcam_control_set":
        raise Unsupported(f"{body['command']} is not supported")
    args: dict[str, Any] = {
        "module": body.get("module_name"),
        "enable": bool(body.get("control", body.get("enable"))),
    }
    if body.get("halt_print_sensitivity"):
        args["sensitivity"] = body["halt_print_sensitivity"]
    return [("set_xcam", args)]


def translate(section: str, body: dict) -> list[Step]:
    """Orca command -> ordered ``(app command, args)``; raises ``Unsupported``."""
    if section == "print":
        return _print(body)
    if section == "system":
        return _system(body)
    if section == "xcam":
        return _xcam(body)
    raise Unsupported(f"{body['command']} is not supported")  # camera settings: no app command


# -- execution ---------------------------------------------------------------
def ack(section: str, body: dict, ok: bool, reason: str = "") -> dict:
    keep = {k: body[k] for k in ("command", "param") if k in body}
    return {
        section: {
            **keep,
            "sequence_id": str(body.get("sequence_id", "0")),
            "result": "success" if ok else "fail",
            "reason": "success" if ok else reason,
        }
    }


async def _run_step(settings: Settings, printer_id: int, command: str, args: dict) -> str:
    """Send one validated command and wait for printerd's result. ``""`` = ok, else the reason."""
    try:
        clean = cmds.validate(command, args)
    except cmds.CommandError as exc:
        return str(exc) or "invalid"
    rid = uuid.uuid4().hex
    client = get_async_redis(settings.redis_url)
    try:
        await client.publish(
            command_channel(printer_id),
            json.dumps({"command": command, "args": clean, "request_id": rid}),
        )
        loop = asyncio.get_running_loop()
        end = loop.time() + REPLY_TIMEOUT_S
        while loop.time() < end:
            raw = await client.get(cmd_result_key(printer_id, rid))
            if raw:
                res = json.loads(raw)
                if res.get("ok"):
                    return ""
                return str(res.get("message") or res.get("code") or "failed")
            await asyncio.sleep(_POLL_S)
        return "the printer did not answer"
    finally:
        await client.aclose()


async def handle(settings: Settings, printer_id: int, section: str, body: dict) -> dict:
    """Execute one Device-tab command; returns the ack to publish back to the slicer."""
    try:
        steps = translate(section, body)
    except Unsupported as exc:
        log.info("unsupported %s command from slicer: %s (%s)", section, body["command"], exc)
        return ack(section, body, False, str(exc))
    except (TypeError, ValueError):
        return ack(section, body, False, "invalid parameters")
    for command, args in steps:
        reason = await _run_step(settings, printer_id, command, args)
        if reason:
            log.info("%s refused for printer %s: %s", command, printer_id, reason)
            return ack(section, body, False, reason)
    return ack(section, body, True)
