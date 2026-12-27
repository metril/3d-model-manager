"""The AI's limits per setting: no way around the G-code allow-list, the blocked
keys or the measured ranges."""

from __future__ import annotations

import pytest

from app.models.enums import ProfileKind
from app.pipeline.sanitize3mf import UNSAFE_KEYS
from app.services import setting_rules as sr
from app.services.profile_names import ai_name, is_ai_name

F, P, M = ProfileKind.FILAMENT, ProfileKind.PROCESS, ProfileKind.PRINTER
SHIPPED = {
    "nozzle_temperature_range_low": ["190"],
    "nozzle_temperature_range_high": ["240"],
    "nozzle_temperature": ["220"],
    "textured_plate_temp": ["55"],
    "cool_plate_temp": ["35"],
    "filament_max_volumetric_speed": ["20"],
}
LIMITS = sr.Limits(
    SHIPPED,
    [{"machine_max_speed_x": ["500", "200"], "machine_max_speed_y": ["400", "200"]}],
    0.4,
)


def _append(line, key="filament_start_gcode", current=None, limits=LIMITS):
    kind = M if key == "layer_change_gcode" else F
    return sr.append_gcode(kind, key, line, current, limits)


@pytest.mark.parametrize(
    "line",
    [
        "M117 Hello there",
        "G4 P500",
        "G4 S10",
        "M400",
        "M106 S255",
        "M106 P2 S0",
        "M107",
        "M104 S240",
        "M109 S190",
        "M140 S65",
        "M400\nM106 S10",
    ],
)
def test_allowed_gcode_is_appended(line):
    assert _append(line, current=["; keep\n"]) == [f"; keep\n{line}"]
    assert _append(line, current=["a"]) == [f"a\n{line}"]


@pytest.mark.parametrize(
    "line",
    [
        "G28",
        "g4 P1",
        "m106 S1",
        " M400",
        "M400 ",
        "M400 ; G28",
        "M400;G28",
        "; comment",
        "; {if true}G28{endif}",
        "M117 {G28}",
        "M117 [filament_start_gcode]",
        "M117 a;G28",
        "M117 a\rG28",
        "M117 a\u2028G28",
        "M117 a\x0bG28",
        "M117 a\x0cG28",
        "M117 a\x85G28",
        "M400\r\nG28",
        "M400\nG28",
        "M104 S{nozzle_temperature}",
        "M104 S300",
        "M104 S189",
        "M104 S220.5",
        "M104 S220 T1",
        "M104 R220",
        "M140 S90",
        "M190 S10",
        "M141 S40",
        "M106 S256",
        "M106 P9 S1",
        "G4 P60001",
        "G4 S61",
        "G4 S٦",
        "M500",
        "G1 X0",
        "",
        "\n\n",
    ],
)
def test_other_gcode_is_refused(line):
    with pytest.raises(sr.RuleError):
        _append(line)


def test_gcode_cannot_grow_without_bound():
    with pytest.raises(sr.RuleError, match="lines at a time"):
        _append("\n".join(["M400"] * 11))
    with pytest.raises(sr.RuleError, match="total"):
        _append("G4 S2", current=["G4 S59"])
    with pytest.raises(sr.RuleError, match="total"):
        _append("G4 P4000", key="layer_change_gcode", current="G4 P2000")
    with pytest.raises(sr.RuleError, match="characters"):
        _append("M400", current=["x" * 4000])


def test_no_temperature_in_layer_change_and_no_printer_scripts():
    with pytest.raises(sr.RuleError):
        _append("M104 S220", key="layer_change_gcode")
    for key in ("machine_start_gcode", "machine_end_gcode", "change_filament_gcode"):
        with pytest.raises(sr.RuleError, match="never editable"):
            sr.append_gcode(M, key, "M400", "", LIMITS)


@pytest.mark.parametrize(
    "key",
    [
        *sorted(UNSAFE_KEYS),
        "Post_Process",
        "POST_PROCESS",
        "machine_max_speed_x",
        "printable_area",
        "printable_height",
        "extruder_clearance_radius",
        "gcode_flavor",
        "compatible_printers",
        "compatible_printers_condition",
        "compatible_prints_condition",
        "nozzle_temperature_range_low",
        "nozzle_temperature_range_high",
        "machine_pause_gcode",
        "inherits",
        "name",
        "tdmm_generated_by",
    ],
)
def test_blocked_keys_have_no_rule(key):
    for kind in ProfileKind:
        assert sr.rule_for(kind, key) is None
        assert key not in sr.RULES[kind]
        with pytest.raises(sr.RuleError):
            sr.check(kind, key, "1", None, LIMITS)


def test_ranges_come_from_the_shipped_preset():
    assert sr.check(F, "nozzle_temperature", 240, ["220"], LIMITS) == ["240"]
    assert sr.check(F, "textured_plate_temp", "65", ["55"], LIMITS) == ["65"]
    assert sr.check(F, "filament_max_volumetric_speed", 24, ["20"], LIMITS) == ["24"]
    assert sr.check(P, "outer_wall_speed", 400, "200", LIMITS) == "400"
    assert sr.check(P, "sparse_infill_density", 15, "10%", LIMITS) == "15%"
    for kind, key, value in [
        (F, "nozzle_temperature", 241),
        (F, "nozzle_temperature", 189),
        (F, "nozzle_temperature", "0x100"),
        (F, "nozzle_temperature", "nan"),
        (F, "nozzle_temperature", True),
        (F, "textured_plate_temp", 66),
        (F, "hot_plate_temp", 60),
        (F, "filament_max_volumetric_speed", 24.1),
        (P, "outer_wall_speed", 401),
        (P, "outer_wall_speed", "50%"),
        (P, "outer_wall_speed", 0),
        (P, "layer_height", 0.33),
        (P, "default_acceleration", 1000),  # no machine limit known
    ]:
        with pytest.raises(sr.RuleError):
            sr.check(kind, key, value, None, LIMITS)


def test_without_a_shipped_preset_or_printer_the_limits_are_read_only():
    bare = sr.Limits()
    for kind, key in [
        (F, "nozzle_temperature"),
        (F, "textured_plate_temp"),
        (F, "chamber_temperature"),
        (F, "filament_max_volumetric_speed"),
        (P, "outer_wall_speed"),
    ]:
        with pytest.raises(sr.RuleError, match="read-only"):
            sr.check(kind, key, 50, None, bare)


def test_ai_names():
    assert ai_name("PLA") == "PLA (AI)"
    assert ai_name("PLA (AI)") == "PLA (AI)"
    assert ai_name("PLA (AI)", 2) == "PLA (AI 2)"
    assert is_ai_name("x (AI 3)") and not is_ai_name("x (AIR)")


def test_layer_and_width_stop_at_the_nozzle():
    limits = sr.Limits(nozzle_mm=0.4)
    assert sr.check(P, "layer_height", 0.3, "0.2", limits) == "0.3"
    assert sr.check(P, "line_width", 0.8, "0.4", limits) == "0.8"
    assert sr.check(P, "line_width", "200%", "0.4", limits) == "200%"
    for key, value in [("layer_height", 0.31), ("line_width", 0.81), ("line_width", "201%")]:
        with pytest.raises(sr.RuleError):
            sr.check(P, key, value, "0.2", limits)
