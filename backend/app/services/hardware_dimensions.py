"""What a designer needs of a bought part: its dimensions and the holes to model,
each number with where it comes from. ``standard``: the standard its note names;
``entry``: the entry, its maker or the thread's own name; ``estimate``: neither.
What has no source is left out. Holes are nominal: ``PRINT_ALLOWANCE`` is apart.

Head, nut and washer sizes are the tables of ``hardware_shapes``. The tables
here are frozen, a test per row in ``tests/test_hardware_dimensions.py``:

- clearance holes: ISO 273 (checked against IS 1821, its identical adoption; up
  to M10 they match bd_warehouse, which differs from M12 on);
- tap drills, coarse threads: ISO 2306 (bd_warehouse agrees but M12);
- fine metric tap drills: ISO 2306 table 2, where bd_warehouse gives the same;
- inch clearance holes: ASME B18.2.8, as bd_warehouse and
  amesweb.info/screws/Clearance-Hole-Chart.aspx both give it;
- inch tap drills (75 % thread): bd_warehouse and LittleMachineShop.com's "Tap
  & Clearance Drill Sizes" chart, row for row;
- counterbores: DIN 974-1 row 1, from published charts of it, not the standard;
- countersinks: the theoretical maximum head diameter of ISO 10642, and of ISO
  7046-1 and 14581 from published tables (bd_warehouse agrees for 14581);
- drive depths: the t min of ISO 4762, 7380-1 and 10642 (bd_warehouse);
- heat-set inserts: what ruthex and CNC Kitchen publish, from bd_warehouse
  (Apache-2.0, https://github.com/gumyr/bd_warehouse). Not their McMaster rows."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from app.schemas.hardware import COARSE_PITCH, HardwareSize
from app.services import hardware_shapes as shapes

PITCH = {"M1.6": 0.35, **COARSE_PITCH, "M14": 2, "M16": 2, "M20": 2.5}  # ISO 261
CLEARANCE = {  # ISO 273: close (fine), normal (medium), loose (coarse)
    1.6: (1.7, 1.8, 2), 2: (2.2, 2.4, 2.6), 2.5: (2.7, 2.9, 3.1), 3: (3.2, 3.4, 3.6),
    4: (4.3, 4.5, 4.8), 5: (5.3, 5.5, 5.8), 6: (6.4, 6.6, 7), 8: (8.4, 9, 10),
    10: (10.5, 11, 12), 12: (13, 13.5, 14.5), 14: (15, 15.5, 16.5), 16: (17, 17.5, 18.5),
    20: (21, 22, 24),
}  # fmt: skip
TAP_DRILL = {  # ISO 2306, coarse pitch
    1.6: 1.25, 2: 1.6, 2.5: 2.05, 3: 2.5, 4: 3.3, 5: 4.2, 6: 5, 8: 6.8, 10: 8.5, 12: 10.2,
}  # fmt: skip
TAP_DRILL_FINE = {  # ISO 2306 table 2
    "M8x1": 7, "M9x1": 8, "M10x1": 9, "M10x1.25": 8.8, "M12x1.25": 10.8, "M12x1.5": 10.5,
    "M14x1.25": 12.8, "M14x1.5": 12.5, "M15x1.5": 13.5, "M16x1.5": 14.5, "M17x1.5": 15.5,
    "M18x1.5": 16.5, "M18x2": 16,
}  # fmt: skip
INCH_CLEARANCE = {  # ASME B18.2.8 drills: close, normal, loose
    "#0": ("#51", "#48", "3/32"), "#1": ("#46", "#43", "#37"), "#2": ("3/32", "#38", "#32"),
    "#3": ("#36", "#32", "#30"), "#4": ("#31", "#30", "#27"), "#5": ("9/64", "5/32", "11/64"),
    "#6": ("#23", "#18", "#13"), "#8": ("#15", "#9", "#3"), "#10": ("#5", "#2", "B"),
    "1/4": ("17/64", "9/32", "19/64"), "5/16": ("21/64", "11/32", "23/64"),
    "3/8": ("25/64", "13/32", "27/64"), "7/16": ("29/64", "15/32", "31/64"),
    "1/2": ("17/32", "9/16", "39/64"), "5/8": ("21/32", "11/16", "47/64"),
    "3/4": ("25/32", "13/16", "29/32"), "7/8": ("29/32", "15/16", "1 1/32"),
}  # fmt: skip
INCH_TAP = {  # 75 % thread
    "#0-80": "3/64", "#1-64": "#53", "#1-72": "#53", "#2-56": "#50", "#2-64": "#50",
    "#3-48": "#47", "#3-56": "#45", "#4-40": "#43", "#4-48": "#42", "#5-40": "#38",
    "#5-44": "#37", "#6-32": "#36", "#6-40": "#33", "#8-32": "#29", "#8-36": "#29",
    "#10-24": "#25", "#10-32": "#21", "#12-24": "#16", "#12-28": "#14", "#12-32": "#13",
    "1/4-20": "#7", "1/4-28": "#3", "1/4-32": "7/32", "5/16-18": "F", "5/16-24": "I",
    "5/16-32": "9/32", "3/8-16": "5/16", "3/8-24": "Q", "3/8-32": "11/32", "7/16-14": "U",
    "7/16-20": "25/64", "7/16-28": "Y", "1/2-13": "27/64", "1/2-20": "29/64",
    "1/2-28": "15/32", "9/16-12": "31/64", "9/16-18": "33/64", "9/16-24": "33/64",
    "5/8-11": "17/32", "5/8-18": "37/64", "5/8-24": "37/64", "11/16-24": "41/64",
    "3/4-10": "21/32", "3/4-16": "11/16", "3/4-20": "45/64", "13/16-20": "49/64",
    "7/8-9": "49/64", "7/8-14": "13/16", "7/8-20": "53/64", "15/16-20": "57/64",
}  # fmt: skip
DRILL_INCH = {  # number and letter drills, diameter in inches
    "#53": 0.0595, "#51": 0.067, "#50": 0.07, "#48": 0.076, "#47": 0.0785, "#46": 0.081,
    "#45": 0.082, "#43": 0.089, "#42": 0.0935, "#38": 0.1015, "#37": 0.104, "#36": 0.1065,
    "#33": 0.113, "#32": 0.116, "#31": 0.12, "#30": 0.1285, "#29": 0.136, "#27": 0.144,
    "#25": 0.1495, "#23": 0.154, "#21": 0.159, "#18": 0.1695, "#16": 0.177, "#15": 0.18,
    "#14": 0.182, "#13": 0.185, "#9": 0.196, "#7": 0.201, "#5": 0.2055, "#3": 0.213,
    "#2": 0.221, "B": 0.238, "F": 0.257, "I": 0.272, "Q": 0.332, "U": 0.368, "Y": 0.404,
}  # fmt: skip
COUNTERBORE = {  # DIN 974-1 row 1, for ISO 4762 without washer
    2: 4.4, 2.5: 5.5, 3: 6.5, 4: 8, 5: 10, 6: 11, 8: 15, 10: 18, 12: 20,
}  # fmt: skip
COUNTERSINK = {  # ISO 10642 dk, theoretical maximum
    3: 6.72, 4: 8.96, 5: 11.2, 6: 13.44, 8: 17.92, 10: 22.4, 12: 26.88,
}  # fmt: skip
COUNTERSINK_CROSS = {  # ISO 7046-1 and ISO 14581 dk, theoretical maximum
    2: 4.4, 2.5: 5.5, 3: 6.3, 4: 9.4, 5: 10.4, 6: 12.6, 8: 17.3, 10: 20,
}  # fmt: skip
DRIVE_DEPTH = {
    "socket": {2: 1, 2.5: 1.1, 3: 1.3, 4: 2, 5: 2.5, 6: 3, 8: 4, 10: 5, 12: 6},
    "button": {3: 1.04, 4: 1.3, 5: 1.56, 6: 2.08, 8: 2.6, 10: 3.12, 12: 4.16},
    "countersunk": {3: 1.1, 4: 1.5, 5: 1.9, 6: 2.2, 8: 3, 10: 3.6, 12: 4.3},
}
RUTHEX, CNCK = "ruthex", "CNC Kitchen"
# thread, length, knurl diameter: {maker: hole}
INSERTS = {
    ("M2", 4, 3.6): {RUTHEX: 3.2},
    ("M2", 3, 3.6): {CNCK: 3.2},
    ("M2.5", 5.7, 4.6): {RUTHEX: 4.0},
    ("M2.5", 4, 4.6): {CNCK: 4.0},
    ("M3", 5.7, 4.6): {RUTHEX: 4.0, CNCK: 4.0},
    ("M3", 4, 4.6): {RUTHEX: 4.0},
    ("M3", 3, 4.6): {CNCK: 4.0},
    ("M3", 4, 5.0): {RUTHEX: 4.4, CNCK: 4.4},
    ("M4", 8.1, 6.3): {RUTHEX: 5.6, CNCK: 5.7},
    ("M4", 4, 6.3): {RUTHEX: 5.6, CNCK: 5.7},
    ("M5", 9.5, 7.1): {RUTHEX: 6.4, CNCK: 6.5},
    ("M5", 5.8, 7.1): {RUTHEX: 6.4, CNCK: 6.5},
    ("M6", 12.7, 8.7): {RUTHEX: 8.0, CNCK: 8.1},
    ("M6", 6.8, 8.7): {RUTHEX: 8.0},
    ("M8", 12.7, 10.1): {RUTHEX: 9.6},
    ("M8", 12.7, 10.2): {CNCK: 9.7},
    ("M10", 12.7, 12.6): {RUTHEX: 12.0, CNCK: 12.0},
}
# Of the outer diameter, where no maker's figure fits: theirs are 0.85 to 0.9.
INSERT_HOLE_RATIO, INSERT_RANGE = 0.88, (3.0, 8.0)
NUT_STANDARDS = {
    "hex": ("ISO 4032", shapes.HEX_NUT), "lock": ("DIN 985", shapes.LOCK_NUT),
    "square": ("DIN 557", shapes.SQUARE_NUT), "square_thin": ("DIN 562", shapes.SQUARE_THIN_NUT),
    "flange": ("DIN 6923", shapes.FLANGE_NUT),
}  # fmt: skip
WASHER_STANDARDS = {
    "flat": ("ISO 7089", shapes.WASHER), "large": ("ISO 7093-1", shapes.LARGE_WASHER),
    "spring": ("DIN 127 B", shapes.SPRING_WASHER),
}  # fmt: skip
_FLUSH = "the part's own height: flush; add to it what should sit below the face"
PRINT_ALLOWANCE = HardwareSize(
    value=0.2,
    origin="estimate",
    note="For FDM printing, add it to the diameter you model for clearance, counterbore and "
    "seat holes, clearance_normal too: no size above holds it. Not to an insert's hole, which "
    "makers give as the size to model. Test your printer.",
)


def _size(value: float, origin: str = "entry", note: str | None = None, unit: str = "mm"):
    return HardwareSize(value=round(value, 3), unit=unit, origin=origin, note=note)


def _std(value: float, note: str, unit: str = "mm"):
    return _size(value, "standard", note, unit)


def _metric(thread: str) -> float | None:
    found = re.match(r"M([0-9]+(?:\.[0-9]+)?)", thread)
    return float(found[1]) if found else None


def _pitch(thread: str) -> HardwareSize | None:
    size, _, pitch = thread.partition("x")
    if thread.startswith("M"):
        if re.fullmatch(r"[0-9]+(\.[0-9]+)?", pitch):
            return _size(float(pitch))
        if not pitch and size in PITCH:
            return _std(PITCH[size], "ISO 261 coarse")
    elif (found := re.fullmatch(r"(?:#[0-9]+|[0-9]+(?:/[0-9]+)?)-([0-9]+)", thread)) and int(
        found[1]
    ):
        return _size(25.4 / int(found[1]), note=f"{found[1]} threads per inch")
    return None


@dataclass
class _Head:
    standard: str  # whose sizes these are
    row: tuple
    origin: str
    note: str

    def size(self, value: float, more: str = "", unit: str = "mm") -> HardwareSize:
        return _size(value, self.origin, self.note + more, unit)


def _head_row(spec: dict, stated: str | None) -> _Head | None:
    """The head's sizes, where a table applies. ``stated``: the entry's own
    standard, which wins; one without a table, or one the drive contradicts, makes
    the sizes of the drive an estimate."""
    d = _metric(spec["thread"])
    if d is None or spec.get("self_tapping"):
        return None
    head = spec["head"]
    standard, as_stated = shapes.head_of(head, spec.get("drive"), stated)
    if standard is None or not (row := shapes.HEAD_TABLES[standard][1].get(d)):
        return None
    if stated and not as_stated:
        note = f"{standard} size; the entry says {stated}, check it"
        return _Head(standard, row, "estimate", note)
    return _Head(standard, row, "standard", standard)


def _screw(spec: dict, d: float | None, stated: str | None, out: dict) -> None:
    head, top = spec["head"], spec["head"] in ("countersunk", "set")
    where = "overall, head included" if top else "from under the head"
    out["length"] = _size(spec["length"], note=where)
    if head == "shoulder":
        out["shoulder_diameter"] = _size(spec["shoulder_diameter"])
        out["shoulder_length"] = _size(spec["shoulder_length"])
    if head == "set" and not spec.get("self_tapping") and spec["thread"].startswith("M"):
        if (key := shapes.SET_SCREW_KEY.get(d)) and spec.get("drive") in (None, "hex"):
            out["drive_size"] = _std(key, "ISO 4026, hex key")
        return
    if not (found := _head_row(spec, stated)):
        return
    row = found.row
    out["body_diameter"] = found.size(d, ", shank at most the thread size")
    if head == "hex":
        out["head_across_flats"] = found.size(row[0])
        out["head_height"] = found.size(row[1])
        return
    real = ": the real head, the one to draw" if head == "countersunk" else ""
    out["head_diameter"] = found.size(row[0], real)
    out["head_height"] = found.size(row[1])
    if head == "countersunk":
        out["head_angle"] = found.size(90, unit="deg")
    if len(row) == 3 and spec.get("drive") in (None, "hex"):
        out["drive_size"] = found.size(row[2], ", hex key")
        if depth := DRIVE_DEPTH.get(head, {}).get(d):
            out["drive_depth"] = found.size(depth, ", least")


def dimensions(
    category: str, spec: dict[str, Any], standard: str | None = None
) -> dict[str, HardwareSize]:
    """``standard``: the one the entry states, if it has an entry."""
    out: dict[str, HardwareSize] = {}
    thread = spec.get("thread")
    d = _metric(thread) if thread else None
    if thread and (nominal := shapes.diameter(thread)) is not None:
        out["diameter"] = _size(nominal, note=f"of thread {thread}")
        if pitch := _pitch(thread):
            out["pitch"] = pitch
    match category:
        case "screw":
            _screw(spec, d, standard, out)
        case "nut":
            standard, table = NUT_STANDARDS.get(spec["style"], (None, {}))
            if row := table.get(d):
                out["across_flats"] = _std(row[0], standard)
                out["height"] = _std(row[1], standard)
                if spec["style"] == "flange":
                    out["flange_diameter"] = _std(row[2], standard)
                    out["flange_thickness"] = _std(row[3], standard)
        case "washer":
            standard, table = WASHER_STANDARDS[spec["style"]]
            if row := table.get(d):
                names = ("inside_diameter", "outside_diameter", "thickness")
                out |= {n: _std(v, standard) for n, v in zip(names, row, strict=True)}
        case "custom":
            for axis, value in zip("xyz", spec.get("size") or (), strict=False):
                out[f"size_{axis}"] = _size(value)
        case _:
            for name, value in spec.items():
                number = isinstance(value, int | float) and not isinstance(value, bool)
                if number and name not in ("thread", "rate"):
                    out[name] = _size(value)
    return out


def drill_mm(drill: str) -> float:
    """Of a number, letter or fraction drill (``1 1/32``)."""
    if drill in DRILL_INCH:
        return DRILL_INCH[drill] * 25.4
    return float(sum(Fraction(part) for part in drill.split())) * 25.4


def _drilled(drill: str, note: str) -> HardwareSize:
    return _std(drill_mm(drill), f"{drill} drill, {note}")


def _clearance(thread: str, out: dict) -> None:
    if (d := _metric(thread)) is None:
        if row := INCH_CLEARANCE.get(thread.partition("-")[0]):
            for name, drill in zip(("close", "normal", "loose"), row, strict=True):
                out[f"clearance_{name}"] = _drilled(drill, "ASME B18.2.8")
        return
    if row := CLEARANCE.get(d):
        for name, value in zip(("close", "normal", "loose"), row, strict=True):
            out[f"clearance_{name}"] = _std(value, "ISO 273")


def inserts(
    thread: str, length: float | None = None, outside_diameter: float | None = None
) -> list[tuple[float, float, dict[str, float]]]:
    """``(length, outer diameter, {maker: hole})`` of the listed inserts."""
    return [
        (ln, od, holes)
        for (t, ln, od), holes in INSERTS.items()
        if t == thread and length in (None, ln) and outside_diameter in (None, od)
    ]


def _insert_hole(spec: dict, makers: Sequence[tuple[str, float]]) -> HardwareSize | None:
    if makers:
        name, hole = makers[0]
        others = ", ".join(f"{n or 'maker'} {h:g}" for n, h in makers[1:] if h != hole)
        note = f"of {name or 'this entry'}" + (f"; others: {others}" if others else "")
        return _size(hole, note=note)
    if spec.get("style") == "wood":
        return None
    od = spec["outside_diameter"]
    exact = inserts(spec["thread"], spec["length"], od) or inserts(spec["thread"], None, od)
    if exact:
        said = ", ".join(f"{n} {h:g}" for n, h in exact[0][2].items())
        note = f"{said} for this size; another make may differ"
        return _size(min(exact[0][2].values()), "estimate", note)
    if INSERT_RANGE[0] <= od <= INSERT_RANGE[1]:
        note = f"{INSERT_HOLE_RATIO} x outer diameter, as makers list; see the data sheet"
        return _size(round(od * INSERT_HOLE_RATIO, 1), "estimate", note)
    return None


def holes(
    category: str,
    spec: dict[str, Any],
    makers: Sequence[tuple[str, float]] = (),
    standard: str | None = None,
) -> dict[str, HardwareSize]:
    """``makers``: ``(name, hole_mm)`` of the entry's makers that give one."""
    out: dict[str, HardwareSize] = {}
    thread = spec.get("thread")
    d = _metric(thread) if thread else None
    if category == "screw" and spec["head"] == "shoulder":
        out["shoulder_hole"] = _size(spec["shoulder_diameter"], note="nominal; the fit is yours")
    if thread and category != "insert":
        _clearance(thread, out)
    if category in ("screw", "threaded_rod") and thread and not spec.get("self_tapping"):
        if drill := INCH_TAP.get(thread):
            out["tap_drill"] = _drilled(drill, "to cut a thread, 75 %: US tap drill charts")
        elif drill := TAP_DRILL_FINE.get(thread) if "x" in thread else TAP_DRILL.get(d):
            out["tap_drill"] = _std(drill, "ISO 2306, to cut a thread")
    match category:
        case "screw" if found := _head_row(spec, standard):
            if spec["head"] == "socket" and (bore := COUNTERBORE.get(d)):
                out["counterbore_diameter"] = _std(bore, "DIN 974-1")
                out["counterbore_depth"] = _size(
                    found.row[1],
                    found.origin,
                    f"head height, {found.note}: flush; deeper to sink it",
                )
            sinks = COUNTERSINK if found.standard == "ISO 10642" else COUNTERSINK_CROSS
            if spec["head"] == "countersunk" and (sink := sinks.get(d)):
                more = ": theoretical sharp edge; takes the real head flush or below"
                out["countersink_diameter"] = found.size(sink, more)
                out["countersink_angle"] = found.size(90, unit="deg")
        case "nut" if spec["style"] != "flange":
            standard, table = NUT_STANDARDS.get(spec["style"], (None, {}))
            if row := table.get(d):
                out["nut_trap_across_flats"] = _std(row[0], standard)
                out["nut_trap_depth"] = _std(row[1], f"nut height, {standard}: flush")
        case "insert":
            if hole := _insert_hole(spec, makers):
                out["insert_hole_diameter"] = hole
                note = "insert length, at least; deeper if the screw reaches past"
                out["insert_hole_depth"] = _size(spec["length"], note=note)
            # of the part screwed onto it
            _clearance(thread, out)
        case "magnet":
            if spec["shape"] == "disc":
                out["seat_diameter"] = _size(spec["diameter"])
            else:
                out["seat_length"] = _size(spec["length"])
                out["seat_width"] = _size(spec["width"])
            out["seat_depth"] = _size(spec["thickness"], note=_FLUSH)
        case "bearing":
            out["seat_diameter"] = _size(spec["outside_diameter"])
            out["seat_depth"] = _size(spec["width"], note=_FLUSH)
        case "pin":
            out["pin_hole"] = _size(spec["diameter"], note="nominal; the fit is yours")
    return out


def unsourced(category: str, spec: dict[str, Any], found: dict) -> str | None:
    """Which holes of a threaded part have no sourced size, to be said."""
    if category == "rivet":
        return "No sourced size for: rivet hole. Take it from the maker or measure."
    thread = spec.get("thread")
    if not thread:
        return None
    taps = spec.get("self_tapping") or thread.startswith("ST")
    wanted: list[tuple[str, str]] = []
    if category in ("screw", "nut", "washer", "insert", "threaded_rod"):
        wanted.append(("clearance_normal", "clearance"))
    if category in ("screw", "threaded_rod"):
        wanted.append(("pilot_hole", "pilot hole") if taps else ("tap_drill", "tap drill"))
    if category == "screw" and spec["head"] not in ("countersunk", "set", "thumb", "shoulder"):
        wanted.append(("counterbore_diameter", "counterbore"))
    if category == "screw" and spec["head"] == "countersunk":
        wanted.append(("countersink_diameter", "countersink"))
    if category == "nut" and spec["style"] != "flange":
        wanted.append(("nut_trap_across_flats", "nut trap"))
    if category == "insert":
        wanted.append(("insert_hole_diameter", "insert hole"))
    missing = [said for name, said in wanted if name not in found]
    if not missing:
        return None
    return f"No sourced size for: {', '.join(missing)}. Take it from the maker or measure."


def seat(category: str, spec: dict[str, Any]) -> str:
    """Where z = 0 is in the part's CAD, +z out of the hole."""
    head = spec.get("head")
    if category == "screw" and head not in ("countersunk", "set"):
        return "z=0 is under the head: head above, shaft below"
    if category == "screw":
        return "z=0 is the top face: all below"
    if category == "rivet":
        top = "top face" if head == "countersunk" else "underside of the head"
        return f"z=0 is the {top}: body below"
    if category in ("insert", "magnet", "bearing", "pin", "threaded_rod"):
        return "z=0 is the outer face, flush with the part: body below"
    stud = ", male stud below" if spec.get("ends") == "male_female" else ""
    return f"z=0 is the face that touches the part: body above{stud}"


def estimated(category: str, spec: dict[str, Any], standard: str | None = None) -> str | None:
    """What of the drawn shape (STEP, STL) is proportion and no standard.
    ``standard``: the one the entry states."""
    thread = spec.get("thread")
    d = shapes.diameter(thread) if thread else None
    metric = bool(thread) and thread.startswith("M")
    if category == "screw":
        head = spec["head"]
        other = False  # the entry states one the head is not drawn by
        if head == "set":
            table = shapes.SET_SCREW_KEY
        else:
            drawn, as_stated = shapes.head_of(head, spec.get("drive"), standard)
            table = shapes.HEAD_TABLES[drawn][1] if drawn else {}
            other = bool(standard) and not as_stated
        said = [] if metric and d in table and not other else ["head"]
        # Every recess is drawn as a hexagon or a round hole.
        crossed = head in ("pan", "cheese")
        recessed = crossed or head in ("socket", "button", "button_flange", "low_profile",
                                       "countersunk", "set")  # fmt: skip
        if recessed and spec.get("drive") not in (("hex",) if crossed else (None, "hex")):
            said.append("drive recess (drawn plain)")
        return " and ".join(said) or None
    if category == "nut":
        table = NUT_STANDARDS.get(spec["style"], (None, {}))[1]
        return None if metric and d in table else "outside"
    if category == "washer":
        return None if metric and d in WASHER_STANDARDS[spec["style"]][1] else "sizes"
    if category == "standoff":
        stud = " and stud length (2 x thread)" if spec["ends"] == "male_female" else ""
        return f"width across{stud}"
    if category == "rivet":
        return "head"
    return None


def _minor(thread: str, d: float) -> float:
    """Where a plain shaft or bore of this thread may be modelled."""
    if "-" in thread:  # inch: threads per inch
        tpi = re.search(r"-([0-9]+)", thread)
        pitch = 25.4 / int(tpi[1]) if tpi else None
    else:
        found = _pitch(thread)
        pitch = found.value if found else None
    return d - 1.2269 * pitch if pitch else 0.7 * d


def _sizes(category: str, spec: dict[str, Any], standard: str | None) -> dict | None:
    """``None`` when the drawn shape's outer sizes are a standard's or the part's
    own. Else what of them is stated, as ``{what: (low, high, reach)}`` for
    ``pipeline.hardware_cad.size_differs``."""
    said = estimated(category, spec, standard) or ""
    thread = spec.get("thread")
    d = shapes.diameter(thread) if thread else None

    def about(value: float, reach: float = 0) -> tuple:
        return 0.9 * value, 1.1 * value, reach

    def threaded(reach: float) -> tuple:
        return 0.95 * _minor(thread, d), 1.1 * d, reach

    if category == "screw" and "head" in said.split(" and "):
        head, length = spec["head"], spec["length"]
        if head in ("countersunk", "set"):
            out = {"height": about(length)}
            # a short countersunk screw is mostly its head
            if d and (head == "set" or length >= 1.5 * d):
                out["shaft"] = threaded(0.4 * length)
            return out
        if head == "shoulder":
            sl = spec["shoulder_length"]
            out = {"depth": about(sl + length)}
            out["shoulder"] = about(spec["shoulder_diameter"], sl)
        else:
            out = {"depth": about(length)}
        return out | ({"shaft": threaded(0.6 * length)} if d else {})
    if category == "rivet":
        length, across = spec["length"], spec["diameter"]
        return {"depth": about(length), "shaft": about(across, 0.6 * length)}
    if category == "standoff":
        if spec["ends"] == "female_female":
            return {"height": about(spec["length"])}
        return {"above": about(spec["length"])} | ({"shaft": threaded(0.5 * d)} if d else {})
    if category in ("nut", "washer") and said:
        # only the thread is stated: the bore, loosely
        return {"bore": (min(0.8 * d, 0.95 * _minor(thread, d)), 1.5 * d, 0)} if d else {}
    return None


def fit_hints(category: str, spec: dict[str, Any], standard: str | None = None) -> dict:
    """What ``pipeline.hardware_cad`` cannot read off the drawn shape: the stated
    sizes where it is a guess, and what tells a part's two ends apart."""
    end = None
    if category == "insert" and spec.get("style") != "wood":
        end = "lead"
    elif category == "screw" and spec["head"] == "set":
        end = "drive"
    return {"sizes": _sizes(category, spec, standard), "end": end}
