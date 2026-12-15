"""Mirror a real printer's filament state into a Bambu ``push_status`` report.

The inverse of ``printers.bambu._tray_entry`` / ``_ams_units``: printerd's merged state
(``printer:{id}:state``: ``trays``, ``ams_units``, ``ext_tray``, ``nozzle_mm``) in, the raw
``ams`` / ``vt_tray`` / ``nozzle_diameter`` fields of a printer report out, shaped the way
OrcaSlicer's ``DevFilaSystem`` parses them (``info`` bits 0-3 = AMS type, hex ``*_exist_bits``
with AMS HT units (id >= 128) in the high bits).

``FilamentMirror`` keeps the last known trays: a printer that goes offline (state gone) keeps
reporting what it last had, so OrcaSlicer's sync never empties.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.printers.ams_types import describe
from app.printers.filament_ids import generic_filament_id

EXTERNAL_UNIT = 255
EXTERNAL_TRAY_ID = "254"
HT_BASE = 128
MAX_UNITS = 4  # AMS / AMS Lite / AMS 2 Pro units (ids 0-3)
MAX_HT = 4
GENERIC_INFO_IDX = "GFL99"  # Bambu's generic filament preset

# AMS type -> (info type bits, get_version module prefix, hw version, product name)
_TYPES: dict[str, tuple[int, str, str, str]] = {
    "ams": (1, "ams", "AMS08", "AMS"),
    "ams_lite": (2, "ams_f1", "AMS_F102", "AMS Lite"),
    "ams_2_pro": (3, "n3f", "N3F05", "AMS 2 Pro"),
    "ams_ht": (4, "n3s", "N3S05", "AMS HT"),
}
_AMS_SW = "00.00.07.89"


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _rgba(color: Any) -> str:
    """``#RRGGBB`` (state) -> ``RRGGBBFF`` (report); anything else -> transparent."""
    if isinstance(color, str):
        hexpart = color.strip().lstrip("#")
        if len(hexpart) >= 6 and all(c in "0123456789abcdefABCDEF" for c in hexpart[:6]):
            return hexpart[:6].upper() + "FF"
    return "00000000"


def _loaded(t: dict) -> bool:
    return bool(t.get("color") or t.get("material") or t.get("tray_type"))


def _tray_report(t: dict, tray_id: str) -> dict:
    """One report tray (loaded or empty) from a state tray entry."""
    if not _loaded(t):
        return {"id": tray_id, "remain": 0, "k": 0.0, "n": 0.0, "cali_idx": -1}
    material = str(t.get("tray_type") or t.get("material") or "")
    remain = _int(t.get("remain_pct"))
    uuid = t.get("tray_uuid")
    return {
        "id": tray_id,
        "tray_info_idx": t.get("tray_info_idx")
        or generic_filament_id(material)
        or GENERIC_INFO_IDX,
        "tray_color": _rgba(t.get("color")),
        "tray_type": material,
        "tray_sub_brands": t.get("sub_brand") or material,
        "tray_weight": "1000",
        "tray_diameter": "1.75",
        "tray_temp": "55",
        "tray_time": "8",
        "bed_temp_type": "1",
        "bed_temp": "45",
        "nozzle_temp_max": str(_int(t.get("nozzle_max")) or 230),
        "nozzle_temp_min": str(_int(t.get("nozzle_min")) or 190),
        "xcam_info": "000000000000000000000000",
        "tray_uuid": uuid or "00000000000000000000000000000000",
        "tag_uid": "0000000000000000",
        "remain": remain if remain is not None else 100,
        "k": 0.0,
        "n": 0.0,
        "cali_idx": -1,
    }


@dataclass(frozen=True)
class _Unit:
    id: int
    type: str
    trays: tuple[dict, ...]  # by tray number; len = slots


def _units(state: dict) -> list[_Unit]:
    raw_trays = [t for t in state.get("trays") or [] if isinstance(t, dict)]
    by_unit: dict[int, dict[int, dict]] = {}
    for t in raw_trays:
        unit, num = _int(t.get("ams_unit")), _int(t.get("tray"))
        if unit is None or num is None or unit == EXTERNAL_UNIT:
            continue
        by_unit.setdefault(unit, {})[num] = t
    types: dict[int, str] = {}
    for u in state.get("ams_units") or []:
        uid = _int(u.get("id")) if isinstance(u, dict) else None
        if uid is not None:
            types[uid] = u.get("type") or ""
            by_unit.setdefault(uid, {})
    out: list[_Unit] = []
    for uid in sorted(by_unit):
        if uid >= HT_BASE + MAX_HT or (uid < HT_BASE and uid >= MAX_UNITS):
            continue
        kind = types.get(uid) or ("ams_ht" if uid >= HT_BASE else "ams")
        if kind not in _TYPES:
            kind = "ams_ht" if uid >= HT_BASE else "ams"
        slots = describe(kind)["slots"] or 4
        trays = tuple(by_unit[uid].get(n, {}) for n in range(slots))
        out.append(_Unit(uid, kind, trays))
    return out


def _external(state: dict) -> dict | None:
    ext = state.get("ext_tray")
    if isinstance(ext, dict):
        return ext
    for t in state.get("trays") or []:
        if isinstance(t, dict) and _int(t.get("ams_unit")) == EXTERNAL_UNIT:
            return t
    return None


def signature(state: dict | None) -> str | None:
    """What the report depends on; equal signatures need no push."""
    if not isinstance(state, dict):
        return None
    units = _units(state)
    ext = _external(state)
    return json.dumps(
        [
            [
                (u.id, u.type, [_tray_report(t, str(i)) for i, t in enumerate(u.trays)])
                for u in units
            ],
            _tray_report(ext, EXTERNAL_TRAY_ID) if ext else None,
            state.get("nozzle_mm"),
        ],
        sort_keys=True,
    )


def report_fields(state: dict | None) -> dict:
    """``{"ams", "vt_tray", "nozzle_diameter"?}`` for a push_status ``print`` object."""
    state = state if isinstance(state, dict) else {}
    units = _units(state)
    ams_bits = tray_bits = bbl_bits = 0
    unit_reports = []
    for u in units:
        ams_bits |= 1 << (u.id if u.id < HT_BASE else 4 + u.id - HT_BASE)
        trays = []
        for i, t in enumerate(u.trays):
            trays.append(_tray_report(t, str(i)))
            if _loaded(t):
                bit = u.id * 4 + i if u.id < HT_BASE else 16 + u.id - HT_BASE
                tray_bits |= 1 << bit
                if t.get("tray_uuid"):
                    bbl_bits |= 1 << bit
        unit_reports.append(
            {
                "id": str(u.id),
                "humidity": "5",
                "temp": "0",
                "info": str(_TYPES[u.type][0]),
                "tray": trays,
            }
        )
    ext = _external(state)
    vt = (
        _tray_report(ext, EXTERNAL_TRAY_ID)
        if ext and _loaded(ext)
        else {
            "id": EXTERNAL_TRAY_ID,
            "tray_info_idx": "",
            "tray_color": "00000000",
            "tray_type": "",
            "remain": 0,
            "k": 0.0,
            "n": 0.0,
            "cali_idx": -1,
        }
    )
    out: dict[str, Any] = {
        "ams": {
            "ams": unit_reports,
            "ams_exist_bits": format(ams_bits, "x"),
            "tray_exist_bits": format(tray_bits, "x"),
            "tray_is_bbl_bits": format(bbl_bits, "x"),
            "tray_tar": "255",
            "tray_now": "255",
            "tray_pre": "255",
            "tray_read_done_bits": format(tray_bits, "x"),
            "tray_reading_bits": "0",
            "version": 1,
            "insert_flag": True,
            "power_on_flag": False,
        },
        "vt_tray": vt,
    }
    nozzle = state.get("nozzle_mm")
    if isinstance(nozzle, int | float) and not isinstance(nozzle, bool) and nozzle > 0:
        out["nozzle_diameter"] = f"{float(nozzle):g}"
    return out


def version_modules(state: dict | None) -> list[tuple[str, str, str, str]]:
    """``(name, sw_ver, hw_ver, product_name)`` of every AMS module for ``get_version``."""
    state = state if isinstance(state, dict) else {}
    return [
        (f"{_TYPES[u.type][1]}/{u.id}", _AMS_SW, _TYPES[u.type][2], _TYPES[u.type][3])
        for u in _units(state)
    ]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _fan(pct: Any) -> str:
    n = _num(pct)
    return str(max(0, min(15, round(n * 15 / 100)))) if n is not None else "0"


def _stg_cur(stage: Any) -> int:
    from app.printers.stages import STAGE_NAMES

    for n, name in STAGE_NAMES.items():
        if name == stage:
            return n
    return 255  # idle / unknown


def live_fields(state: dict | None) -> dict | None:
    """Live ``print`` fields (temps, progress, state, fans...) from printerd's normalized state.

    ``None`` when the printer is offline or has not reported yet: the caller falls back to
    its static stub. Only fields the printer actually reported are included.
    """
    if not isinstance(state, dict) or not state.get("connected", True):
        return None
    gs = state.get("gcode_state")
    if not isinstance(gs, str) or not gs:
        return None
    out: dict[str, Any] = {"gcode_state": gs}
    for src, dst in (
        ("nozzle_temper", "nozzle_temper"),
        ("nozzle_target", "nozzle_target_temper"),
        ("bed_temper", "bed_temper"),
        ("bed_target", "bed_target_temper"),
        ("chamber_temper", "chamber_temper"),
        ("chamber_target", "chamber_target_temper"),
    ):
        v = _num(state.get(src))
        if v is not None:
            out[dst] = v
    for src, dst in (
        ("mc_percent", "mc_percent"),
        ("mc_remaining_time", "mc_remaining_time"),
        ("layer_num", "layer_num"),
        ("total_layer_num", "total_layer_num"),
        ("print_error", "print_error"),
        ("speed_level", "spd_lvl"),
    ):
        v = _int(state.get(src))
        if v is not None:
            out[dst] = v
    for src, dst in (
        ("fan_part_pct", "cooling_fan_speed"),
        ("fan_aux_pct", "big_fan1_speed"),
        ("fan_chamber_pct", "big_fan2_speed"),
    ):
        if state.get(src) is not None:
            out[dst] = _fan(state.get(src))
    if state.get("light_on") is not None:
        out["lights_report"] = [
            {"node": "chamber_light", "mode": "on" if state["light_on"] else "off"}
        ]
    if isinstance(state.get("subtask_name"), str):
        out["subtask_name"] = state["subtask_name"]
    if isinstance(state.get("wifi_signal"), str) and state["wifi_signal"]:
        out["wifi_signal"] = state["wifi_signal"]
    out["stg_cur"] = _stg_cur(state.get("stage"))
    return out


class FilamentMirror:
    """Holds the last known printer state and reports whether a new one changes the report."""

    def __init__(self) -> None:
        self.state: dict | None = None
        self._sig: str | None = None
        self.live: dict | None = None  # live_fields of the latest state; None = offline
        self.live_changed = False  # the last update() changed only the live fields
        # the real printer's running job was sent from OrcaSlicer (set by InternalService)
        self.orca_job = False

    def update(self, state: dict | None) -> bool:
        """Adopt ``state`` (None = printer offline/unknown: keep the last known trays).
        Returns True when the report changed."""
        live = live_fields(state)
        self.live_changed = live != self.live
        self.live = live
        sig = signature(state)
        if sig is None or sig == self._sig:
            return False
        self.state, self._sig = state, sig
        return True

    def fields(self) -> dict:
        return report_fields(self.state)

    def modules(self) -> list[tuple[str, str, str, str]]:
        return version_modules(self.state)
