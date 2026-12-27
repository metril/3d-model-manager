"""What an AI may set in a slicer profile: type, range, options and class per
key. A key without a rule can be read but not edited, and ``never_editable``
keys stay blocked even if a rule were added.

Temperature and flow limits are measured from the shipped (synced) preset the
profile descends from, never from the profile itself, so repeated edits can't
creep. Speeds stop at the printer profile's machine limits. G-code can only gain
lines from a short allow-list; existing lines are never changed."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.models.enums import ProfileKind
from app.pipeline.sanitize3mf import UNSAFE_KEYS
from app.schemas.slice_overrides import MAX_LAYER_NOZZLE_RATIO
from app.services.profile_settings import META_KEYS
from app.text import plural

MAX_GCODE_ADDED = 10
MAX_GCODE_CHARS = 4000
_TEMP_MARGIN = 10
_ABSOLUTE_MAX_TEMP = 350
_FLOW_HEADROOM = 1.2
_WIDTH_NOZZLE_RATIO = 2.0
_WIDTH_PERCENT = 200  # of the nozzle


class RuleError(ValueError):
    """Why a value is refused; the text is shown to the AI."""


@dataclass(frozen=True)
class Rule:
    type: str  # float | int | bool | percent | width | enum | gcode
    lo: float = 0
    hi: float = 0
    options: tuple[str, ...] = ()
    cls: str = "normal"  # normal | nozzle | bed | chamber | speed | accel | flow | layer | gcode
    unit: str | None = None


@dataclass
class Limits:
    """What a profile's values are measured against."""

    shipped: dict | None = None  # settings of the nearest shipped preset
    printers: list[dict] = field(default_factory=list)  # settings of every printer it fits
    nozzle_mm: float | None = None


def _float(lo, hi, unit=None, cls="normal"):
    return Rule("float", lo, hi, unit=unit, cls=cls)


def _int(lo, hi, unit=None, cls="normal"):
    return Rule("int", lo, hi, unit=unit, cls=cls)


def _enum(*options):
    return Rule("enum", options=options)


_BOOL = Rule("bool")
_GCODE = Rule("gcode", cls="gcode")
_FAN = _int(0, 100, "%")
_SPEED = _float(1, 1000, "mm/s", "speed")
_ACCEL = _float(100, 50000, "mm/s²", "accel")
_WIDTH = Rule("width", 0.1, 2.0, unit="mm or %")
_SURFACE = _enum(
    "concentric",
    "zig-zag",
    "monotonic",
    "monotonicline",
    "rectilinear",
    "alignedrectilinear",
    "hilbertcurve",
    "archimedeanchords",
    "octagramspiral",
)

PLATE_TEMPS = tuple(
    f"{plate}_temp{layer}"
    for plate in (
        "cool_plate",
        "eng_plate",
        "hot_plate",
        "textured_plate",
        "textured_cool_plate",
        "supertack_plate",
    )
    for layer in ("", "_initial_layer")
)

_FILAMENT: dict[str, Rule] = {
    "nozzle_temperature": _int(0, _ABSOLUTE_MAX_TEMP, "°C", "nozzle"),
    "nozzle_temperature_initial_layer": _int(0, _ABSOLUTE_MAX_TEMP, "°C", "nozzle"),
    **{key: _int(0, 150, "°C", "bed") for key in PLATE_TEMPS},
    "chamber_temperature": _int(0, 70, "°C", "chamber"),
    "chamber_temperatures": _int(0, 70, "°C", "chamber"),
    "filament_max_volumetric_speed": _float(0.5, 100, "mm³/s", "flow"),
    "filament_flow_ratio": _float(0.85, 1.15),
    "enable_pressure_advance": _BOOL,
    "pressure_advance": _float(0, 1),
    "filament_cost": _float(0, 10000),
    "filament_density": _float(0.5, 10, "g/cm³"),
    "filament_shrink": Rule("percent", 90, 110, unit="%"),
    "close_fan_the_first_x_layers": _int(0, 20),
    "full_fan_speed_layer": _int(0, 100),
    "fan_min_speed": _FAN,
    "fan_max_speed": _FAN,
    "overhang_fan_speed": _FAN,
    "additional_cooling_fan_speed": _FAN,
    "during_print_exhaust_fan_speed": _FAN,
    "complete_print_exhaust_fan_speed": _FAN,
    "activate_air_filtration": _BOOL,
    "fan_cooling_layer_time": _float(0, 600, "s"),
    "reduce_fan_stop_start_freq": _BOOL,
    "slow_down_for_layer_cooling": _BOOL,
    "slow_down_layer_time": _float(0, 120, "s"),
    "slow_down_min_speed": _float(1, 100, "mm/s"),
    "filament_retraction_length": _float(0, 6, "mm"),
    "filament_z_hop": _float(0, 2, "mm"),
    "filament_retraction_speed": _float(5, 100, "mm/s"),
    "filament_deretraction_speed": _float(0, 100, "mm/s"),
    "filament_start_gcode": _GCODE,
    "filament_end_gcode": _GCODE,
}

_PROCESS: dict[str, Rule] = {
    "layer_height": _float(0.04, 0.6, "mm", "layer"),
    "initial_layer_print_height": _float(0.04, 0.6, "mm", "layer"),
    **{
        key: _WIDTH
        for key in (
            "line_width",
            "initial_layer_line_width",
            "outer_wall_line_width",
            "inner_wall_line_width",
            "top_surface_line_width",
            "sparse_infill_line_width",
            "internal_solid_infill_line_width",
            "support_line_width",
        )
    },
    "wall_loops": _int(0, 20),
    "top_shell_layers": _int(0, 50),
    "bottom_shell_layers": _int(0, 50),
    "top_shell_thickness": _float(0, 10, "mm"),
    "bottom_shell_thickness": _float(0, 10, "mm"),
    "sparse_infill_density": Rule("percent", 0, 100, unit="%"),
    "sparse_infill_pattern": _enum(
        "rectilinear",
        "alignedrectilinear",
        "zigzag",
        "crosszag",
        "lockedzag",
        "line",
        "grid",
        "triangles",
        "tri-hexagon",
        "cubic",
        "adaptivecubic",
        "quartercubic",
        "supportcubic",
        "lightning",
        "honeycomb",
        "3dhoneycomb",
        "crosshatch",
        "gyroid",
        "concentric",
        "hilbertcurve",
        "archimedeanchords",
        "octagramspiral",
    ),
    "top_surface_pattern": _SURFACE,
    "bottom_surface_pattern": _SURFACE,
    "seam_position": _enum("nearest", "aligned", "aligned_back", "back", "random"),
    "wall_generator": _enum("classic", "arachne"),
    "only_one_wall_top": _BOOL,
    "detect_thin_wall": _BOOL,
    "reduce_crossing_wall": _BOOL,
    "xy_hole_compensation": _float(-2, 2, "mm"),
    "xy_contour_compensation": _float(-2, 2, "mm"),
    "elefant_foot_compensation": _float(0, 1, "mm"),
    "enable_support": _BOOL,
    "support_type": _enum("normal(auto)", "tree(auto)", "normal(manual)", "tree(manual)"),
    "support_threshold_angle": _int(0, 90, "°"),
    "support_on_build_plate_only": _BOOL,
    "brim_type": _enum(
        "auto_brim", "outer_only", "inner_only", "outer_and_inner", "no_brim", "brim_ears"
    ),
    "brim_width": _float(0, 50, "mm"),
    "skirt_loops": _int(0, 10),
    "ironing_type": _enum("no ironing", "top", "topmost", "solid"),
    **{
        key: _SPEED
        for key in (
            "outer_wall_speed",
            "inner_wall_speed",
            "sparse_infill_speed",
            "internal_solid_infill_speed",
            "top_surface_speed",
            "travel_speed",
            "initial_layer_speed",
            "initial_layer_infill_speed",
            "support_speed",
            "gap_infill_speed",
            "bridge_speed",
        )
    },
    **{
        key: _ACCEL
        for key in (
            "default_acceleration",
            "outer_wall_acceleration",
            "inner_wall_acceleration",
            "initial_layer_acceleration",
            "top_surface_acceleration",
            "travel_acceleration",
        )
    },
}

_PRINTER: dict[str, Rule] = {
    "retraction_length": _float(0, 6, "mm"),
    "retraction_speed": _float(5, 100, "mm/s"),
    "deretraction_speed": _float(0, 100, "mm/s"),
    "z_hop": _float(0, 2, "mm"),
    "layer_change_gcode": _GCODE,
}

RULES: dict[ProfileKind, dict[str, Rule]] = {
    ProfileKind.FILAMENT: _FILAMENT,
    ProfileKind.PROCESS: _PROCESS,
    ProfileKind.PRINTER: _PRINTER,
}

_BLOCKED = (
    META_KEYS
    | UNSAFE_KEYS
    | {"gcode_flavor", "machine_start_gcode", "machine_end_gcode", "bed_exclude_area"}
)
_BLOCKED_PREFIX = ("machine_max_", "extruder_clearance", "printable_", "compatible_", "tdmm_")


def never_editable(key: str) -> bool:
    low = key.lower()
    return (
        low in _BLOCKED
        or low.startswith(_BLOCKED_PREFIX)
        or low.endswith(("_range_low", "_range_high"))
        or (low.endswith("_gcode") and not any(low in rules for rules in (_FILAMENT, _PRINTER)))
    )


def rule_for(kind: ProfileKind, key: str) -> Rule | None:
    return None if never_editable(key) else RULES[kind].get(key)


def label(key: str) -> str:
    return key.replace("_", " ").capitalize().replace("gcode", "G-code")


# -- numbers ---------------------------------------------------------------

_NUMBER = re.compile(r"-?[0-9]{1,7}(\.[0-9]{1,6})?")


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise RuleError("expected a number")
    text = str(value).strip()
    if not _NUMBER.fullmatch(text):
        raise RuleError(f"expected a plain number, got {text[:20]!r}")
    return float(text)


def _numbers(value: Any) -> list[float]:
    out = []
    for item in value if isinstance(value, list) else [value]:
        try:
            out.append(_number(item))
        except RuleError:
            continue
    return out


def _format(n: float) -> str:
    return str(int(n)) if n == int(n) else f"{n:.6f}".rstrip("0")


def _shipped_values(limits: Limits, key: str) -> list[float]:
    if limits.shipped is None:
        raise RuleError("read-only: the profile has no shipped preset to measure the limit from")
    values = _numbers(limits.shipped.get(key))
    if not values:
        raise RuleError("read-only: the shipped preset has no value to measure the limit from")
    return values


def _near(values: list[float]) -> tuple[float, float]:
    return max(0.0, max(values) - _TEMP_MARGIN), min(values) + _TEMP_MARGIN


def _nozzle_range(limits: Limits) -> tuple[float, float]:
    lo = max(_shipped_values(limits, "nozzle_temperature_range_low"))
    hi = min(_shipped_values(limits, "nozzle_temperature_range_high"))
    return lo, min(hi, _ABSOLUTE_MAX_TEMP)


def _machine_limit(limits: Limits, *keys: str) -> float:
    found = []
    for printer in limits.printers:
        for key in keys:
            values = _numbers(printer.get(key))
            if not values or values[0] <= 0:
                raise RuleError("read-only: the printer profile has no machine limit for this")
            found.append(values[0])  # the normal mode; the rest are silent mode
    if not found:
        raise RuleError("read-only: no printer profile to take the machine limit from")
    return min(found)


def bounds(rule: Rule, key: str, limits: Limits) -> tuple[float, float]:
    """``(lo, hi)`` for a numeric rule; ``RuleError`` when it can't be edited."""
    lo, hi = rule.lo, rule.hi
    if rule.cls == "nozzle":
        lo, hi = _nozzle_range(limits)
    elif rule.cls in ("bed", "chamber"):
        near_lo, near_hi = _near(_shipped_values(limits, key))
        lo, hi = max(lo, near_lo), min(hi, near_hi)
    elif rule.cls == "flow":
        hi = min(hi, round(min(_shipped_values(limits, key)) * _FLOW_HEADROOM, 3))
    elif rule.cls == "speed":
        hi = min(hi, _machine_limit(limits, "machine_max_speed_x", "machine_max_speed_y"))
    elif rule.cls == "accel":
        which = "travel" if key == "travel_acceleration" else "extruding"
        hi = min(hi, _machine_limit(limits, f"machine_max_acceleration_{which}"))
    elif rule.cls == "layer" and limits.nozzle_mm:
        hi = min(hi, round(MAX_LAYER_NOZZLE_RATIO * limits.nozzle_mm, 3))
    elif rule.type == "width" and limits.nozzle_mm:
        hi = min(hi, round(_WIDTH_NOZZLE_RATIO * limits.nozzle_mm, 3))
    return lo, hi


def describe(rule: Rule, key: str, limits: Limits) -> str:
    """The allowed values as text, or why the key can't be edited."""
    try:
        if rule.type == "bool":
            return "true or false"
        if rule.type == "enum":
            return " | ".join(rule.options)
        if rule.type == "gcode":
            return "lines to append: M117 text, G4 wait, M400, M106/M107 fan, temperature in range"
        lo, hi = bounds(rule, key, limits)
        if rule.type == "width":
            return f"{_format(lo)}-{_format(hi)} mm or 50%-{_WIDTH_PERCENT}%"
        return f"{_format(lo)}-{_format(hi)}"
    except RuleError as exc:
        return str(exc)


def _scalar(rule: Rule, key: str, value: Any, limits: Limits) -> str:
    if rule.type == "bool":
        if value in (True, False, "0", "1", 0, 1):
            return "1" if value in (True, "1", 1) else "0"
        raise RuleError("expected true or false")
    if rule.type == "enum":
        if value not in rule.options:
            raise RuleError("expected one of " + ", ".join(rule.options))
        return value
    lo, hi = bounds(rule, key, limits)
    text = str(value).strip() if isinstance(value, str) else value
    percent = isinstance(text, str) and text.endswith("%")
    if percent and rule.type not in ("percent", "width"):
        raise RuleError("expected a number, not a percentage")
    n = _number(text[:-1] if percent else text)
    if rule.type == "width" and percent:
        lo, hi = 50, _WIDTH_PERCENT
    if rule.type == "int" and n != int(n):
        raise RuleError("expected a whole number")
    if not lo <= n <= hi:
        raise RuleError(f"allowed {_format(lo)}-{_format(hi)}")
    suffix = "%" if percent or rule.type == "percent" else ""
    return _format(n) + suffix


def check(kind: ProfileKind, key: str, value: Any, current: Any, limits: Limits) -> str | list[str]:
    """``value`` as Orca stores it (strings, a list where the key holds one)."""
    rule = rule_for(kind, key)
    if rule is None:
        raise RuleError(refusal(key))
    if rule.type == "gcode":
        raise RuleError("G-code can only gain lines")
    as_list = isinstance(current, list) if current is not None else kind is not ProfileKind.PROCESS
    if not as_list:
        if isinstance(value, list):
            raise RuleError("expected one value, not a list")
        return _scalar(rule, key, value, limits)
    size = len(current) if isinstance(current, list) and current else 1
    values = value if isinstance(value, list) else [value] * size
    if len(values) != size:
        raise RuleError(f"expected {plural(size, 'value')}")
    return [_scalar(rule, key, v, limits) for v in values]


# A filament may leave these to the printer profile; any other setting needs a value.
_NIL_KEYS = re.compile("^filament_(retract|deretract|long_retract|z_hop|wipe)")


def is_nil(key: str, value: Any) -> bool:
    """ "nil" in every slot, where that means the printer profile's value is used."""
    if not _NIL_KEYS.match(key):
        return False
    values = value if isinstance(value, list) else [value]
    return bool(values) and all(v == "nil" for v in values)


def may_inherit(key: str, value: Any, shipped_value: Any) -> bool:
    """May reset or undo arrive at ``value`` without it passing ``check``?"""
    return is_nil(key, value) or (shipped_value is not None and value == shipped_value)


def judge(kind: ProfileKind, key: str, value: Any, limits: Limits) -> str | None:
    """``"outside"`` the limit, ``"no_limit"`` when there is none to hold the
    value against, or ``None`` when the AI could have set it."""
    if is_nil(key, value):
        return None
    rule = rule_for(kind, key)
    if rule is None or rule.type == "gcode":
        return "no_limit"
    items = value if isinstance(value, list) else [value]
    if rule.type in ("bool", "enum"):
        try:
            for item in items:
                _scalar(rule, key, item, limits)
        except RuleError:
            return "outside"
        return None
    try:
        lo, hi = bounds(rule, key, limits)
    except RuleError:
        return "no_limit"
    verdict = None
    for item in items:
        text = str(item).strip()
        low, high = (50, _WIDTH_PERCENT) if rule.type == "width" and "%" in text else (lo, hi)
        try:
            if item == "nil" and _NIL_KEYS.match(key):
                continue
            if not low <= _number(text.removesuffix("%")) <= high:
                return "outside"
        except RuleError:
            verdict = "no_limit"
    return verdict


def refusal(key: str) -> str:
    if key.startswith("compatible_") or key in ("printer_model", "printer_settings_id"):
        return (
            "never editable by AI: for another printer, copy that printer's preset with "
            "save_profile and set what differs"
        )
    if never_editable(key):
        return "never editable by AI; a person can change it in the app"
    return "readable only: AI has no rule for this setting"


# -- G-code ----------------------------------------------------------------

_MESSAGE = re.compile(r"M117( [A-Za-z0-9 .,:!?_-]{0,40})?")
_WAIT = re.compile(r"G4 (?:P([0-9]{1,5})|S([0-9]{1,2}))")
_FAN_LINE = re.compile(r"M106(?: P[0-3])? S([0-9]{1,3})|M107(?: P[0-3])?")
_TEMP = re.compile(r"M(104|109|140|190|141) S([0-9]{1,3})")
_DWELL = re.compile(r"^\s*[Gg]0?4\b[^;\n]*?\b([PpSs])\s*([0-9.]+)", re.MULTILINE)
_DWELL_CAP_S = {"layer_change_gcode": 5.0}


def _gcode_temp(command: str, temp: int, limits: Limits) -> None:
    if command in ("104", "109"):
        lo, hi = _nozzle_range(limits)
    else:
        if command == "141":
            values = _shipped_values(limits, "chamber_temperature")
            lo, hi = _near(values)
        else:
            values = [
                v for k in PLATE_TEMPS for v in _numbers((limits.shipped or {}).get(k)) if v > 0
            ]
            if not values:
                raise RuleError("no shipped bed temperature to measure the limit from")
            lo, hi = max(0.0, min(values) - _TEMP_MARGIN), max(values) + _TEMP_MARGIN
    if not lo <= temp <= hi:
        raise RuleError(f"M{command} temperature: allowed {_format(lo)}-{_format(hi)}")


def _check_line(kind: ProfileKind, line: str, limits: Limits) -> None:
    if not line or _MESSAGE.fullmatch(line) or line == "M400":
        return
    if m := _WAIT.fullmatch(line):
        if int(m[1] or 0) <= 60000 and int(m[2] or 0) <= 60:
            return
    elif m := _FAN_LINE.fullmatch(line):
        if int(m[1] or 0) <= 255:
            return
    elif (m := _TEMP.fullmatch(line)) and kind is ProfileKind.FILAMENT:
        _gcode_temp(m[1], int(m[2]), limits)
        return
    raise RuleError(f"line not allowed: {line[:60]!r}")


def _dwell_s(text: str) -> float:
    total = 0.0
    for unit, value in _DWELL.findall(text):
        for n in _numbers(value):
            total += n / 1000 if unit in "Pp" else n
    return total


def _added_lines(kind: ProfileKind, key: str, added: str, result: str, limits: Limits) -> None:
    """Every added line is allowed and the result stays within its caps."""
    # Printable ASCII and "\n" only: no other line break can hide a command.
    if any(not (c == "\n" or " " <= c <= "~") for c in added):
        raise RuleError("only printable ASCII and newlines")
    lines = added.split("\n")
    if len(lines) > MAX_GCODE_ADDED:
        raise RuleError(f"at most {MAX_GCODE_ADDED} lines at a time")
    for line in lines:
        _check_line(kind, line, limits)
    if len(result) > MAX_GCODE_CHARS:
        raise RuleError(f"the G-code would exceed {MAX_GCODE_CHARS} characters")
    cap = _DWELL_CAP_S.get(key, 60.0)
    if _dwell_s(added) and _dwell_s(result) > cap:
        raise RuleError(f"waits in this G-code may total {cap:g} s at most")


def _join(old: str, lines: str) -> str:
    return lines if not old else old + ("" if old.endswith("\n") else "\n") + lines


def append_gcode(
    kind: ProfileKind, key: str, lines: Any, current: Any, limits: Limits
) -> str | list[str]:
    """``current`` with ``lines`` appended (to every extruder's value)."""
    rule = rule_for(kind, key)
    if rule is None or rule.type != "gcode":
        raise RuleError(refusal(key))
    if not isinstance(lines, str) or not lines.strip("\n"):
        raise RuleError("give the lines to add as one string")
    lines = lines.strip("\n")
    as_list = isinstance(current, list) if current is not None else kind is ProfileKind.FILAMENT
    olds = current if isinstance(current, list) else [current or ""]
    out = []
    for old in olds or [""]:
        new = _join(str(old), lines)
        _added_lines(kind, key, lines, new, limits)
        out.append(new)
    return out if as_list else out[0]


def only_appended(kind: ProfileKind, key: str, old: Any, new: Any, limits: Limits) -> bool:
    """Is ``new`` just ``old`` with allowed lines after it?"""
    olds = old if isinstance(old, list) else [old or ""]
    news = new if isinstance(new, list) else [new or ""]
    if len(olds) != len(news):
        return False
    try:
        for a, b in zip(olds, news, strict=True):
            a, b = str(a), str(b)
            if a == b:
                continue
            prefix = _join(a, "")
            if not b.startswith(prefix):
                return False
            _added_lines(kind, key, b[len(prefix) :], b, limits)
    except RuleError:
        return False
    return True
