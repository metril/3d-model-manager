"""How a bought part looks: ``shape(category, spec)``, the one source for the
3D view (``HardwareOut.shape``) and the server pictures
(``pipeline.hardware_mesh``). Nominal sizes only, no thread and no knurl.

Frame: the seat at 0, z out of the hole (towards where the piece comes from).
Screws, inserts, magnets and bearings go into the part (body below 0; a screw's
head above 0, except countersunk and set screws whose top face is the seat);
nuts, washers and standoffs sit on it (body above 0, a male stud below).

Columns mean one thing each: a head diameter is the plain (not knurled) maximum,
of a countersunk head the real one, which is what a CAD file shows (the
theoretical sharp edge is about a fifth wider: a flat rim makes up the height);
head heights, washer thicknesses are the standard's nominal k and h,
nut heights its m.

The tables are frozen; every row is checked in ``tests/test_hardware_shapes.py``
against the standard named there. A thread outside them (ST, #, inch, larger M,
or a size a standard does not have) is drawn by proportion of its diameter."""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from typing import Any

from app.schemas.hardware import BoxSolid, LatheSolid, Shape

# Nominal diameter: (head diameter, head height, key across flats).
SOCKET_HEAD = {  # ISO 4762; head height is the diameter
    2: (3.8, 2, 1.5), 2.5: (4.5, 2.5, 2), 3: (5.5, 3, 2.5), 4: (7, 4, 3), 5: (8.5, 5, 4),
    6: (10, 6, 5), 8: (13, 8, 6), 10: (16, 10, 8), 12: (18, 12, 10),
}  # fmt: skip
BUTTON_HEAD = {  # ISO 7380-1, from M3
    3: (5.7, 1.65, 2), 4: (7.6, 2.2, 2.5), 5: (9.5, 2.75, 3), 6: (10.5, 3.3, 4),
    8: (14, 4.4, 5), 10: (17.5, 5.5, 6), 12: (21, 6.6, 8),
}  # fmt: skip
COUNTERSUNK = {  # ISO 10642: the real head (dk actual), height, key; from M3
    3: (5.54, 1.86, 2), 4: (7.53, 2.48, 2.5), 5: (9.43, 3.1, 3), 6: (11.34, 3.72, 4),
    8: (15.24, 4.96, 5), 10: (19.22, 6.2, 6), 12: (23.12, 7.44, 8),
}  # fmt: skip
# Below M3, ISO 7046-1 real head: (head diameter, head height).
COUNTERSUNK_SMALL = {1.6: (3.0, 1), 2: (3.8, 1.2), 2.5: (4.7, 1.5)}
PAN_HEAD = {  # DIN 7985: (head diameter, head height)
    2: (4, 1.6), 2.5: (5, 2), 3: (6, 2.4), 4: (8, 3.1), 5: (10, 3.8), 6: (12, 4.6), 8: (16, 6),
}  # fmt: skip
# Cross and torx heads: (head diameter, head height).
COUNTERSUNK_CROSS = {  # ISO 7046-1 and ISO 14581: the real head (dk actual)
    2: (3.8, 1.2), 2.5: (4.7, 1.5), 3: (5.5, 1.65), 4: (8.4, 2.7), 5: (9.3, 2.7),
    6: (11.3, 3.3), 8: (15.8, 4.65), 10: (18.3, 5),
}  # fmt: skip
PAN_HEAD_ISO = {  # ISO 7045 and ISO 14583
    2: (4, 1.6), 2.5: (5, 2.1), 3: (5.6, 2.4), 4: (8, 3.1), 5: (9.5, 3.7), 6: (12, 4.6),
    8: (16, 6), 10: (20, 7.5),
}  # fmt: skip
HEX_HEAD = {  # ISO 4017: (across flats, head height)
    2: (4, 1.4), 2.5: (5, 1.7), 3: (5.5, 2), 4: (7, 2.8), 5: (8, 3.5), 6: (10, 4),
    8: (13, 5.3), 10: (16, 6.4), 12: (18, 7.5),
}  # fmt: skip
SET_SCREW_KEY = {2: 0.9, 2.5: 1.3, 3: 1.5, 4: 2, 5: 2.5, 6: 3, 8: 4, 10: 5, 12: 6}  # ISO 4026
HEX_NUT = {  # ISO 4032: (across flats, height)
    2: (4, 1.6), 2.5: (5, 2), 3: (5.5, 2.4), 4: (7, 3.2), 5: (8, 4.7), 6: (10, 5.2),
    8: (13, 6.8), 10: (16, 8.4), 12: (18, 10.8),
}  # fmt: skip
LOCK_NUT = {  # DIN 985: (across flats, height with the ring)
    3: (5.5, 4), 4: (7, 5), 5: (8, 5), 6: (10, 6),
    8: (13, 8), 10: (17, 10), 12: (19, 12),
}  # fmt: skip
SQUARE_THIN_NUT = {  # DIN 562: (across flats, height)
    2: (4, 1.2), 2.5: (5, 1.6), 3: (5.5, 1.8), 4: (7, 2.2), 5: (8, 2.7), 6: (10, 3.2),
    8: (13, 4), 10: (16, 5),
}  # fmt: skip
SQUARE_NUT = {5: (8, 4), 6: (10, 5), 8: (13, 6.5), 10: (17, 8), 12: (19, 10)}  # DIN 557
FLANGE_NUT = {  # DIN 6923: (across flats, height, flange diameter, flange thickness)
    5: (8, 5, 11.8, 1), 6: (10, 6, 14.2, 1.1), 8: (13, 8, 17.9, 1.2),
    10: (15, 10, 21.8, 1.5), 12: (18, 12, 26, 1.8),
}  # fmt: skip
WASHER = {  # ISO 7089: (hole, outside, thickness)
    2: (2.2, 5, 0.3), 2.5: (2.7, 6, 0.5), 3: (3.2, 7, 0.5), 4: (4.3, 9, 0.8),
    5: (5.3, 10, 1), 6: (6.4, 12, 1.6), 8: (8.4, 16, 1.6), 10: (10.5, 20, 2), 12: (13, 24, 2.5),
}  # fmt: skip
LARGE_WASHER = {  # ISO 7093-1, from M3
    3: (3.2, 9, 0.8), 4: (4.3, 12, 1), 5: (5.3, 15, 1), 6: (6.4, 18, 1.6),
    8: (8.4, 24, 2), 10: (10.5, 30, 2.5), 12: (13, 37, 3),
}  # fmt: skip
SPRING_WASHER = {  # DIN 127 B: (hole, outside, thickness)
    2: (2.1, 4.4, 0.5), 2.5: (2.6, 5.1, 0.6), 3: (3.1, 6.2, 0.8), 4: (4.1, 7.6, 0.9),
    5: (5.1, 9.2, 1.2), 6: (6.1, 11.8, 1.6), 8: (8.1, 14.8, 2), 10: (10.2, 18.1, 2.2),
    12: (12.2, 21.1, 2.5),
}  # fmt: skip


_CROSS = ("phillips", "pozidriv")
# head: {drive: standard}; ``None`` is the drive not said. A head that is not
# listed has one standard, whatever the drive.
_BY_DRIVE = {
    "countersunk": {None: "ISO 10642", "hex": "ISO 10642", "torx": "ISO 14581"}
    | dict.fromkeys(_CROSS, "ISO 7046-1"),
    "pan": {None: "DIN 7985", "torx": "ISO 14583"} | dict.fromkeys(_CROSS, "ISO 7045"),
}
_ONE = {"socket": "ISO 4762", "button": "ISO 7380-1", "hex": "ISO 4017"}
HEAD_TABLES = {  # standard: (head, table)
    "ISO 4762": ("socket", SOCKET_HEAD), "ISO 7380-1": ("button", BUTTON_HEAD),
    "ISO 10642": ("countersunk", COUNTERSUNK), "ISO 7046-1": ("countersunk", COUNTERSUNK_CROSS),
    "ISO 14581": ("countersunk", COUNTERSUNK_CROSS), "DIN 7985": ("pan", PAN_HEAD),
    "ISO 7045": ("pan", PAN_HEAD_ISO), "ISO 14583": ("pan", PAN_HEAD_ISO),
    "ISO 4017": ("hex", HEX_HEAD),
}  # fmt: skip


def head_standard(head: str, drive: str | None) -> str | None:
    """The standard a metric screw of this head and drive is made to."""
    return _BY_DRIVE[head].get(drive) if head in _BY_DRIVE else _ONE.get(head)


# Another name for a head with the same sizes.
SAME_HEAD = {"DIN 912": "ISO 4762", "ISO 7380": "ISO 7380-1", "ISO 7046": "ISO 7046-1"}
# "DIN EN ISO 4762", "ISO4762", "ISO 4762:2004"; a part's number may be one digit.
_WRITTEN = re.compile(r"\b(?:DIN[\s-]*)??(?:EN[\s-]*)?(ISO|DIN)[\s-]*(\d+(?:-\d(?!\d))?)(?!\d)")


def standards(text: str | None) -> list[str]:
    """The standards a text names, each written the one way."""
    found = (f"{body} {number}" for body, number in _WRITTEN.findall((text or "").upper()))
    return list(dict.fromkeys(SAME_HEAD.get(name, name) for name in found))


def _against(head: str, drive: str | None, standard: str) -> bool:
    """Whether the drive says the screw is not made to ``standard``."""
    if head not in _BY_DRIVE or drive is None or standard == head_standard(head, drive):
        return False
    return not (standard == "DIN 7985" and drive in _CROSS)


def head_of(head: str, drive: str | None, stated: str | None) -> tuple[str | None, bool]:
    """Whose sizes a metric screw's head has, and whether ``stated`` (the entry's
    own standard) says so. One without a table, or one the drive contradicts,
    leaves the drive's."""
    usual = head_standard(head, drive)
    fits = [
        name
        for name in standards(stated)
        if HEAD_TABLES.get(name, ("",))[0] == head and not _against(head, drive, name)
    ]
    if not fits:
        return usual, False
    return fits[0], True  # the one named first


# Thin series are wider with shields or seals ("688ZZ", "MR105-2RS").
SHIELDED_WIDTH = {"688": 5, "MR105": 4}
BEARINGS = (  # deep groove ball bearings, open: (code, bore, outside diameter, width)
    ("608", 8, 22, 7),
    ("623", 3, 10, 4),
    ("624", 4, 13, 5),
    ("625", 5, 16, 5),
    ("688", 8, 16, 4),
    ("6000", 10, 26, 8),
    ("6001", 12, 28, 8),
    ("MR105", 5, 10, 3),
    ("MR115", 5, 11, 4),
)


def diameter(thread: str) -> float | None:
    """Nominal diameter in mm of a normalised thread; ``None`` when the text does
    not say (a wood or pipe size): such a part is listed but not drawn."""
    if found := re.match(r"(?:M|ST)([0-9]+(?:\.[0-9]+)?)", thread):
        value = float(found[1])
    elif found := re.match(r"#([0-9]+)-", thread):
        value = (0.060 + 0.013 * int(found[1])) * 25.4
    elif found := re.match(r"([0-9]+)(?:/([1-9][0-9]*))?-[0-9]", thread):
        value = int(found[1]) / int(found[2] or 1) * 25.4
    else:
        return None
    return max(value, 0.3)


def _row(table: dict, thread: str, d: float):
    """The standard's row: metric threads of its sizes only."""
    return table.get(d) if thread.startswith("M") else None


def _lathe(*points: tuple[float, float], sides: int = 32, round_: float | None = None):
    profile = [(round(r, 4) + 0.0, round(z, 4) + 0.0) for r, z in points]
    return LatheSolid(profile=profile, sides=sides, round=round_ and round(round_, 4))


def _ring(inner: float, outer: float, z0: float, z1: float, sides: int = 32):
    hole = inner if sides != 32 else None
    return _lathe((inner, z0), (outer, z0), (outer, z1), (inner, z1), sides=sides, round_=hole)


def _rod(radius: float, z0: float, z1: float, sides: int = 32):
    return _lathe((0, z0), (radius, z0), (radius, z1), (0, z1), sides=sides)


def _tube(inner: float, outer: float, length: float):
    """Sits on the part; a rod when there is no hole."""
    if not inner:
        return _rod(outer / 2, 0, length)
    return _ring(inner / 2, outer / 2, 0, length)


def _corner(across: float, sides: int) -> float:
    """Half the width over the corners."""
    return across / 2 / math.cos(math.pi / sides)


def _screw(s: dict, d: float, stated: str | None = None) -> list:
    thread, head, length, r = s["thread"], s["head"], s["length"], d / 2
    shaft = ((0, -length), (r, -length))
    standard = head_of(head, s.get("drive"), stated)[0]
    table = HEAD_TABLES[standard][1] if standard else None

    def recess(top: float, key: float, depth: float) -> tuple:
        rs = min(_corner(key, 6), r * 1.3) if head != "set" else min(_corner(key, 6), r * 0.8)
        depth = min(depth, length * 0.6) if head in ("set", "countersunk") else depth
        return (rs, top), (rs, top - depth), (0, top - depth)

    if head in ("cheese", "low_profile"):
        k = 0.65 * d
        hole = ((0.45 * d, k), (0.45 * d, 0.5 * k), (0, 0.5 * k))
        return [_lathe(*shaft, (r, 0), (0.9 * d, 0), (0.9 * d, k), *hole)]
    if head == "flange":
        across, k = _row(HEX_HEAD, thread, d) or (1.6 * d, d)
        return [
            _rod(1.1 * d, 0, 0.2 * d),
            _rod(_corner(across, 6), 0.2 * d, max(k, 0.7 * d), sides=6),
            _rod(r, -length, 0),
        ]
    if head == "button_flange":
        k, c = 0.55 * d, 0.15 * d
        dome = ((1.2 * d, 0), (1.2 * d, c), (0.9 * d, c), (0.6 * d, k))
        hole = ((0.35 * d, k), (0.35 * d, 0.45 * k), (0, 0.45 * k))
        return [_lathe(*shaft, (r, 0), *dome, *hole)]
    if head == "thumb":
        return [_rod(1.5 * d, 0, 1.2 * d), _rod(r, -length, 0)]
    if head == "shoulder":
        ds, sl = s["shoulder_diameter"], s["shoulder_length"]
        return [_rod(0.75 * ds, 0, 0.7 * ds), _rod(ds / 2, -sl, 0), _rod(r, -sl - length, -sl)]
    if head == "hex":
        across, k = _row(HEX_HEAD, thread, d) or (1.8 * d, 0.7 * d)
        return [_rod(_corner(across, 6), 0, k, sides=6), _rod(r, -length, 0)]
    if head == "set":
        key = _row(SET_SCREW_KEY, thread, d) or 0.5 * d
        return [_lathe(*shaft, (r, 0), *recess(0, key, 0.6 * d))]
    if head == "countersunk":
        # A real head is about 0.85 of the sharp 2.2 d; the rim makes up the height,
        # so the cone still seats flush in a countersink of the sharp diameter.
        dk, k = _row(COUNTERSUNK_SMALL, thread, d) or (1.87 * d, 0.6 * d)
        key = 0.65 * d
        if table is COUNTERSUNK_CROSS:
            dk, k = _row(COUNTERSUNK_CROSS, thread, d) or (dk, k)
        else:
            dk, k, key = _row(COUNTERSUNK, thread, d) or (dk, k, key)
        top = dk / 2
        cone = min(length, k)  # a screw shorter than its head ends in the cone
        low = min(top, r + k - cone)
        rim = max(min(0.0, top - r - k), -cone)  # where the 90 degree cone ends
        return [
            _lathe((0, -length), (low, -length), (low, -cone), (top, rim), (top, 0),
                   *recess(0, key, 0.6 * cone))
        ]  # fmt: skip
    if head == "socket":
        dk, k, key = _row(SOCKET_HEAD, thread, d) or (1.7 * d, d, 0.8 * d)
        rk = dk / 2
        return [_lathe(*shaft, (r, 0), (rk, 0), (rk, k), *recess(k, key, 0.5 * k))]
    if head == "button":
        dk, k, key = _row(BUTTON_HEAD, thread, d) or (1.9 * d, 0.55 * d, 0.65 * d)
        rk = dk / 2
        dome = ((rk, 0.25 * k), (0.85 * rk, 0.68 * k), (0.6 * rk, k))
        rs = min(_corner(key, 6), 0.55 * rk)
        hole = ((rs, k), (rs, 0.45 * k), (0, 0.45 * k))
        return [_lathe(*shaft, (r, 0), (rk, 0), *dome, *hole)]
    dk, k = _row(table or PAN_HEAD, thread, d) or (2 * d, 0.7 * d)
    rk = dk / 2
    dome = ((rk, 0.6 * k), (0.8 * rk, 0.9 * k), (0.5 * rk, k))
    rs = 0.4 * rk
    hole = ((rs, k), (rs, 0.4 * k), (0, 0.4 * k))
    return [_lathe(*shaft, (r, 0), (rk, 0), *dome, *hole)]


def _nut(s: dict, d: float) -> list:
    thread, style, bore = s["thread"], s["style"], 1.08 * d / 2
    across, m = _row(HEX_NUT, thread, d) or (1.8 * d, 0.8 * d)
    if style == "hex":
        return [_ring(bore, _corner(across, 6), 0, m, sides=6)]
    if style == "lock":
        across, h = _row(LOCK_NUT, thread, d) or (across, 1.2 * d)
        body = min(m, 0.75 * h)
        return [
            _ring(bore, _corner(across, 6), 0, body, sides=6),
            _ring(bore, 0.45 * across, body, h),
        ]
    if style == "square":
        across, m = _row(SQUARE_NUT, thread, d) or (1.8 * d, 0.8 * d)
        return [_ring(bore, _corner(across, 4), 0, m, sides=4)]
    if style == "square_thin":
        across, m = _row(SQUARE_THIN_NUT, thread, d) or (1.8 * d, 0.6 * d)
        return [_ring(bore, _corner(across, 4), 0, m, sides=4)]
    if style == "flange":
        across, m, dc, c = _row(FLANGE_NUT, thread, d) or (1.6 * d, d, 2.3 * d, 0.2 * d)
        return [_ring(bore, dc / 2, 0, c), _ring(bore, _corner(across, 6), c, m, sides=6)]
    # T-slot: a block for the slot, a collar with the thread on it
    body = 0.8 * d
    return [
        BoxSolid(size=(round(3.2 * d, 4), round(1.9 * d, 4), round(body, 4)), z=round(body / 2, 4)),
        _ring(bore, 0.85 * d, body, body + 0.35 * d),
    ]


def _washer(s: dict, d: float) -> list:
    thread, style = s["thread"], s["style"]
    table = {"flat": WASHER, "large": LARGE_WASHER, "spring": SPRING_WASHER}[style]
    across = {"flat": 2.2, "large": 3, "spring": 2}[style]
    hole, outside, h = _row(table, thread, d) or (1.08 * d, across * d, 0.16 * d)
    return [_ring(hole / 2, outside / 2, 0, h)]


def _insert(s: dict, d: float) -> list:
    length, ro = s["length"], s["outside_diameter"] / 2
    bore = min(d / 2, 0.8 * ro)
    if s.get("style") == "wood":
        return [_ring(bore, ro, -length, 0)]
    groove = max(bore + (ro - bore) / 2, 0.88 * ro)
    lead = min(0.12 * length, ro - groove)
    low, high = -0.6 * length, -0.42 * length
    return [
        _lathe(
            (bore, -length),
            (ro - lead, -length),
            (ro, -length + lead),
            (ro, low),
            (groove, low),
            (groove, high),
            (ro, high),
            (ro, 0),
            (bore, 0),
        )  # fmt: skip
    ]


def _standoff(s: dict, d: float) -> list:
    thread, length = s["thread"], s["length"]
    across = (_row(HEX_NUT, thread, d) or (1.8 * d,))[0]
    outer, inner = _corner(across, 6), min(d / 2, 0.4 * across)
    if s["ends"] == "female_female":
        return [_ring(inner, outer, 0, length, sides=6)]
    depth = min(2 * d, 0.8 * length)
    body = _lathe(
        (0, 0), (outer, 0), (outer, length), (inner, length), (inner, length - depth),
        (0, length - depth), sides=6, round_=inner,
    )  # fmt: skip
    return [body, _rod(d / 2, -2 * d, 0)]


def _magnet(s: dict) -> list:
    t = s["thickness"]
    if s["shape"] == "disc":
        return [_rod(s["diameter"] / 2, -t, 0)]
    return [BoxSolid(size=(s["length"], s["width"], t), z=-t / 2)]


def _bearing(s: dict) -> list:
    ro, w = s["outside_diameter"] / 2, s["width"]
    ri = min(s["bore"] / 2, 0.9 * ro)
    a, b = ri + 0.3 * (ro - ri), ro - 0.3 * (ro - ri)
    deep = 0.15 * w
    return [
        _lathe(
            (ri, -w),
            (a, -w),
            (a, -w + deep),
            (b, -w + deep),
            (b, -w),
            (ro, -w),
            (ro, 0),
            (b, 0),
            (b, -deep),
            (a, -deep),
            (a, 0),
            (ri, 0),
        )  # fmt: skip
    ]


def _rivet(s: dict) -> list:
    r, length, head = s["diameter"] / 2, s["length"], s["head"]
    d = s["diameter"]
    if head == "countersunk":
        k = min(0.4 * d, length)
        return [_lathe((0, -length), (r, -length), (r, -k), (1.8 * r, 0), (0, 0))]
    k = 0.35 * d
    top = ((2 * r, 0), (1.6 * r, 0.7 * k), (0, k))
    return [_lathe((0, -length), (r, -length), (r, 0), *top)]


def _o_ring(s: dict) -> list:
    w = s["section"] / 2
    c, q = s["inside_diameter"] / 2 + w, 0.70710678 * w
    return [
        _lathe(
            (c, 0),
            (c + q, w - q),
            (c + w, w),
            (c + q, w + q),
            (c, 2 * w),
            (c - q, w + q),
            (c - w, w),
            (c - q, w - q),
        )  # fmt: skip
    ]


# Sized by their own numbers, not by a thread.
_PLAIN = {
    "magnet": _magnet,
    "bearing": _bearing,
    "pin": lambda s: [_rod(s["diameter"] / 2, -s["length"], 0)],
    "spring": lambda s: [
        _tube(max(s["outside_diameter"] - 2 * s["wire"], 0), s["outside_diameter"], s["length"])
    ],
    "o_ring": _o_ring,
    "rivet": _rivet,
    "spacer": lambda s: [_tube(s["inside_diameter"], s["outside_diameter"], s["length"])],
}
_THREADED = {"screw": _screw, "nut": _nut, "washer": _washer, "insert": _insert}
_THREADED |= {
    "standoff": _standoff,
    "threaded_rod": lambda s, d: [_rod(d / 2, -s["length"], 0)],
}


def _tone(category: str, s: dict) -> str:
    said = f"{s.get('material', '')} {s.get('finish', '')}".lower()
    if category == "magnet":
        return "magnet"
    if category == "o_ring":
        return "dark"
    if "brass" in said or (category == "insert" and "steel" not in said):
        return "brass"
    return "dark" if "black" in said else "steel"


def _extent(solids: list) -> float:
    low, high = math.inf, -math.inf
    for solid in solids:
        if solid.kind == "box":
            zs = (solid.z - solid.size[2] / 2, solid.z + solid.size[2] / 2)
        else:
            zs = [z for _, z in solid.profile]
        low, high = min(low, *zs), max(high, *zs)
    return round(high - low, 4)


@lru_cache(maxsize=4096)
def _cached(category: str, spec_json: str, standard: str | None) -> Shape | None:
    s: dict[str, Any] = json.loads(spec_json)
    if category == "custom":
        if not s.get("size"):
            return None  # nothing to draw it by but its own file
        x, y, z = s["size"]
        solids = [BoxSolid(size=(x, y, z), z=z / 2)]  # sits on the part
    elif category in _PLAIN:
        solids = _PLAIN[category](s)
    else:
        if (d := diameter(s["thread"])) is None:
            return None
        more = (standard,) if category == "screw" else ()
        solids = _THREADED[category](s, d, *more)
    return Shape(length=_extent(solids), solids=solids, tone=_tone(category, s))


def shape(category: str, spec: dict[str, Any], standard: str | None = None) -> Shape | None:
    """Cached; treat the answer as read only. ``standard``: the one the entry
    states."""
    return _cached(category, json.dumps(spec, sort_keys=True), standard)
