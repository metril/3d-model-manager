"""Real spellings of bought parts, metric and inch: exactly the part meant, or
not recognised; and what is added is found by the same words."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import pytest

from app.services import hardware, hardware_typed
from tests.test_guides import rds  # noqa: F401
from tests.test_hardware import member  # noqa: F401


def screw(head: str, thread: str, length: float, **extra) -> dict:
    return {"category": "screw", "head": head, "thread": thread, "length": length, **extra}


def of(category: str, **fields) -> dict:
    return {"category": category, **fields}


def nut(style: str, thread: str, **extra) -> dict:
    return of("nut", style=style, thread=thread, **extra)


def washer(style: str, thread: str, **extra) -> dict:
    return of("washer", style=style, thread=thread, **extra)


def insert(thread: str, length: float, od: float, **extra) -> dict:
    return of("insert", thread=thread, length=length, outside_diameter=od, **extra)


def spacer(inner: float, outer: float, length: float) -> dict:
    return of("spacer", inside_diameter=inner, outside_diameter=outer, length=length)


def disc(diameter: float, thickness: float, **extra) -> dict:
    return of("magnet", shape="disc", diameter=diameter, thickness=thickness, **extra)


def block(length: float, width: float, thickness: float) -> dict:
    return of("magnet", shape="block", length=length, width=width, thickness=thickness)


def bearing(code: str, bore: float, od: float, width: float) -> dict:
    return of("bearing", code=code, bore=bore, outside_diameter=od, width=width)


def oring(inner: float, section: float) -> dict:
    return of("o_ring", inside_diameter=inner, section=section)


def pin(diameter: float, length: float) -> dict:
    return of("pin", diameter=diameter, length=length)


def rod(thread: str, length: float) -> dict:
    return of("threaded_rod", thread=thread, length=length)


def standoff(ends: str, thread: str, length: float) -> dict:
    return of("standoff", ends=ends, thread=thread, length=length)


M3X8 = screw("socket", "M3", 8)
B608 = bearing("608", 8, 22, 7)

CASES: list[tuple[str, dict | None]] = [
    # -- metric screws
    ("m3x8 shcs", M3X8),
    ("M3 x 8 socket head", M3X8),
    ("M3×8 socket head", M3X8),
    ("din 912 m3x8", M3X8),
    ("DIN912 M3x8", M3X8),
    ("iso 4762 m3 x 8", M3X8),
    ("iso-4762 m3x8", M3X8),
    ("M3x8mm socket head cap screw", M3X8),
    ("m3 x 8 mm socket head screw", M3X8),
    ("socket head cap screw m3x8", M3X8),
    ("m3 8 shcs", M3X8),
    ("m3x8 allen", M3X8),
    ("m3 cap screw 8mm long", M3X8),
    ("m3 socket head, 8 long", M3X8),
    ("shcs m3 length 8", M3X8),
    ("m3x0.5x8 shcs", M3X8),
    ("m3x0.35 x 8 socket head", screw("socket", "M3x0.35", 8)),
    ("m8x1x20 socket head", screw("socket", "M8x1", 20)),
    ("m3x1.5 set screw", screw("set", "M3", 1.5)),
    ("m3x2.5 grub screw", screw("set", "M3", 2.5)),
    ("m5x6 grub screw", screw("set", "M5", 6)),
    ("m5x6 din 913", screw("set", "M5", 6)),
    ("m4 x 10 countersunk a2", screw("countersunk", "M4", 10, material="steel A2")),
    ("m4x10 flat head", screw("countersunk", "M4", 10)),
    ("din 7991 m5x16", screw("countersunk", "M5", 16)),
    ("iso10642 m6x12", screw("countersunk", "M6", 12)),
    ("m3x6 bhcs", screw("button", "M3", 6)),
    ("iso 7380 m4x8", screw("button", "M4", 8)),
    ("m3x10 button head a4", screw("button", "M3", 10, material="steel A4")),
    ("din 933 m6x20", screw("hex", "M6", 20)),
    ("m6x20 hex bolt", screw("hex", "M6", 20)),
    ("hex head m8x30", screw("hex", "M8", 30)),
    ("m6 x 20 hex", screw("hex", "M6", 20)),
    ("m3x8 pan head", screw("pan", "M3", 8)),
    ("din7985 m4x12", screw("pan", "M4", 12)),
    ("m4x12 cheese head", screw("cheese", "M4", 12)),
    ("din 84 m3x10", screw("cheese", "M3", 10)),
    ("m5x10 din 7984", screw("low_profile", "M5", 10)),
    ("m6x16 din 6921", screw("flange", "M6", 16)),
    ("m4x10 thumb screw", screw("thumb", "M4", 10)),
    ("m3x8 shcs black oxide", screw("socket", "M3", 8, finish="black oxide")),
    ("m3x8 shcs brass", screw("socket", "M3", 8, material="brass")),
    ("nylon m3x8 pan head", screw("pan", "M3", 8, material="nylon")),
    ("st2.9x9.5 pan head", screw("pan", "ST2.9", 9.5)),
    ("m3x100 socket head", screw("socket", "M3", 100)),
    ('m6 x 1" hex head', screw("hex", "M6", 25.4)),
    ("m6 hex 8.8", None),
    ("m6x20 hex 8.8", None),
    ("m8 hex bolt 10.9", None),
    ("din 912 m6 12.9", None),
    ("m3x500 socket head", None),
    ("m3x1/2 socket head", None),
    ("m3x8", None),
    ("m3", None),
    ("socket head", None),
    ("m3 8 shcs left hand", None),
    ("m3x8x2 shcs", None),
    ("m3x8 m4 shcs", None),
    ("m3x8 socket countersunk", None),
    ("m3x8 shcs 608", None),
    ("m3x8 stainless shcs", None),
    ("shcs 8", None),
    # -- inch screws
    ("1/4-20 x 1/2 hex", screw("hex", "1/4-20", 12.7)),
    ('1/4-20 x 1/2" hex', screw("hex", "1/4-20", 12.7)),
    ("1/4-20 x 0.5 in hex bolt", screw("hex", "1/4-20", 12.7)),
    ("1/4-20x3/4 shcs", screw("socket", "1/4-20", 19.05)),
    ("1/4-20 x 1 shcs", screw("socket", "1/4-20", 25.4)),
    ("1/4-20 x 1-1/2 shcs", screw("socket", "1/4-20", 38.1)),
    ("1/4-20 x 1 1/2 shcs", screw("socket", "1/4-20", 38.1)),
    ("1/4-20 x 10mm hex", screw("hex", "1/4-20", 10)),
    ("1/4-20 x 10 mm hex", screw("hex", "1/4-20", 10)),
    ('1/4-20 x 8" hex bolt', screw("hex", "1/4-20", 203.2)),
    ("#4-40 x 1/4 shcs", screw("socket", "#4-40", 6.35)),
    ("4-40 x 3/8 button head", screw("button", "#4-40", 9.525)),
    ("#10-32x5/8 flat head", screw("countersunk", "#10-32", 15.875)),
    ("6-32 x .5 pan head", screw("pan", "#6-32", 12.7)),
    ("8-32 x 0.375 set screw", screw("set", "#8-32", 9.525)),
    ("5/16-18 x 2 hex", screw("hex", "5/16-18", 50.8)),
    ("3/8-16 x 1.25 socket head", screw("socket", "3/8-16", 31.75)),
    ("1/4-20 x 10 hex", None),
    ("#4-40 x 8 shcs", None),
    ("1/4-20 hex", None),
    ("#6 x 1/2 wood screw", None),
    ("1/4 x 1/2 hex", None),
    # -- nuts and washers
    ("m3 nut", nut("hex", "M3")),
    ("m3 hex nut", nut("hex", "M3")),
    ("din 934 m5", nut("hex", "M5")),
    ("iso 4032 m4", nut("hex", "M4")),
    ("1/4-20 hex nut", nut("hex", "1/4-20")),
    ("#4-40 nut", nut("hex", "#4-40")),
    ("m3 nyloc", nut("lock", "M3")),
    ("m3 nylock nut", nut("lock", "M3")),
    ("m4 lock nut", nut("lock", "M4")),
    ("din 985 m5", nut("lock", "M5")),
    ("m3 nylon lock nut", nut("lock", "M3")),
    ("m3 nylon insert lock nut", nut("lock", "M3")),
    ("m3 lock nut nylon insert", nut("lock", "M3")),
    ("nylon nut m3", nut("hex", "M3", material="nylon")),
    ("m3 square nut", nut("square", "M3")),
    ("din 562 m3", nut("square_thin", "M3")),
    ("m4 thin square nut", nut("square_thin", "M4")),
    ("m5 flange nut", nut("flange", "M5")),
    ("m5 t nut", nut("t_slot", "M5")),
    ("m5 t-slot nut", nut("t_slot", "M5")),
    ("m3 nut a2", nut("hex", "M3", material="steel A2")),
    ("m3 nut 8", None),
    ("m8 nut 8.8", None),
    ("nut", None),
    ("m4 washer", washer("flat", "M4")),
    ("din 125 m3", washer("flat", "M3")),
    ("iso 7089 m5", washer("flat", "M5")),
    ("m3 large washer", washer("large", "M3")),
    ("m4 fender washer", washer("large", "M4")),
    ("lock washer m3", washer("spring", "M3")),
    ("din 127 m6", washer("spring", "M6")),
    ("m3 spring washer a4", washer("spring", "M3", material="steel A4")),
    ("nylon washer m3", washer("flat", "M3", material="nylon")),
    ("1/4-20 washer", washer("flat", "1/4-20")),
    ("m3x9 washer", None),
    ("1/4 washer", None),
    # -- inserts, standoffs, rods
    ("insert m3 4 4.6", insert("M3", 4, 4.6)),
    ("m3x4x5 heat set insert", insert("M3", 4, 5)),
    ("insert m3 od 4.6 x 4", insert("M3", 4, 4.6)),
    ("insert m3 4.6 od x 4", insert("M3", 4, 4.6)),
    ("insert m3 x 4 od 4.6", None),  # od of which of the two?
    ("m3 threaded insert od4.6 length 4", insert("M3", 4, 4.6)),
    ("m3 insert 5.7 long 4.6 od", insert("M3", 5.7, 4.6)),
    ("m4 brass insert 8.1 x 5.6", insert("M4", 8.1, 5.6, material="brass")),
    ("m3 rampa 10 x 6", insert("M3", 10, 6, style="wood")),
    ("1/4-20 heat set insert 1/2 x 3/8", insert("1/4-20", 12.7, 9.525)),
    ("insert m3x4", None),
    ("insert m3 4 2", None),
    ("insert m3 4.6 4.6 od 4", None),
    ("m3 standoff male female 10", standoff("male_female", "M3", 10)),
    ("m3x10 f-f standoff", standoff("female_female", "M3", 10)),
    ("standoff m2.5 m-f 11mm", standoff("male_female", "M2.5", 11)),
    ("#4-40 female female standoff 1/2", standoff("female_female", "#4-40", 12.7)),
    ("standoff m3 10", None),
    ("m8 threaded rod 1000", rod("M8", 1000)),
    ("din 975 m6 x 300", rod("M6", 300)),
    ("m5 stud 40", rod("M5", 40)),
    ("1/4-20 threaded rod 36 in", rod("1/4-20", 914.4)),
    ("m8 rod 1 m", None),
    ("1/4-20 threaded rod 36", None),
    # -- pins, o-rings, spacers
    ("dowel pin 3x16", pin(3, 16)),
    ("din 7 4x20", pin(4, 20)),
    ("iso 2338 5 x 30", pin(5, 30)),
    ("pin dia 3 x 10", pin(3, 10)),
    ("1/8 x 1/2 dowel pin", pin(3.175, 12.7)),
    ("dowel pin 16x3", None),
    ("o-ring 10x2", oring(10, 2)),
    ("o ring 10 x 2", oring(10, 2)),
    ("oring id 10 x 2", oring(10, 2)),
    ("1/2 x 1/16 o-ring", oring(12.7, 1.5875)),
    ("o-ring 2x10", None),
    ("spacer 3x6x10", spacer(3, 6, 10)),
    ("spacer id 3 od 6 x 10", spacer(3, 6, 10)),
    ("spacer od 6 id 3 x 10", spacer(3, 6, 10)),
    ("spacer 6od 3id 10 long", spacer(3, 6, 10)),
    ("3 id x 6 od x 10 spacer", spacer(3, 6, 10)),
    ("sleeve 5 x 8 x 4", spacer(5, 8, 4)),
    ("spacer 6x3x10", None),
    ("spacer od 3 id 6 x 10", None),
    ("spacer 3 id 6 od 10", None),
    ("spacer 3x6", None),
    ("spacer id 3 id 6 x 10", None),
    # -- magnets
    ("disc magnet 6x2", disc(6, 2)),
    ("magnet 10 x 3 mm", disc(10, 3)),
    ("6x2mm magnet", disc(6, 2)),
    ("magnet 6mm x 2mm", disc(6, 2)),
    ("magnet 6x2 n42", disc(6, 2, grade="N42")),
    ("magnet 1/4 x 1/8", disc(6.35, 3.175)),
    ('magnet 1/4" x 1/8"', disc(6.35, 3.175)),
    ("magnet 0.25in x 0.125in", disc(6.35, 3.175)),
    ("magnet dia 8 x 3", disc(8, 3)),
    ("ø8x3 magnet", disc(8, 3)),
    ("magnet 8 x 3 thick", disc(8, 3)),
    ("block magnet 10x5x2", block(10, 5, 2)),
    ("block magnet 1/2 x 1/4 x 1/8", block(12.7, 6.35, 3.175)),
    ("magnet 10x5x2", None),
    ("magnet 1/2 x 8", None),
    ("magnet 6", None),
    # -- bearings
    ("608 bearing", B608),
    ("bearing 608", B608),
    ("ball bearing 608", B608),
    ("625zz", bearing("625-ZZ", 5, 16, 5)),
    ("625 zz", bearing("625-ZZ", 5, 16, 5)),
    ("608 2rs", bearing("608-2RS", 8, 22, 7)),
    ("608-2RS bearing", bearing("608-2RS", 8, 22, 7)),
    ("6001 2rs bearing", bearing("6001-2RS", 12, 28, 8)),
    ("mr105 zz", bearing("MR105-ZZ", 5, 10, 4)),
    ("mr 105 bearing", None),
    ("999 bearing", None),
    ("608", B608),
    ("608 mm", None),
    ("bearing 608 x 2", None),
    # -- not parts
    ("clip", None),
    ("", None),
    ("cable tie 100", None),
]


def test_the_table_is_large():
    assert len(CASES) >= 150 and len({said for said, _ in CASES}) == len(CASES)


@pytest.mark.parametrize(("said", "spec"), CASES, ids=[said for said, _ in CASES])
def test_typed(said, spec):
    got, understood = hardware_typed.read(said)
    assert got == spec, understood
    if spec is not None:  # and it is a part the catalogue takes
        hardware.build_spec(got)


async def test_what_is_added_is_found_by_the_same_words(member, rds):
    said = [(q, spec) for q, spec in CASES if spec is not None]
    keys = [hardware.build_spec(spec)["key"] for _, spec in said]
    every = {key: spec for key, (_, spec) in zip(keys, said, strict=True)}
    r = await member.post("/api/hardware", json={"items": [{"spec": s} for s in every.values()]})
    assert r.status_code == 200, r.text[:300]
    ids = {x["item"]["id"]: None for x in r.json()["results"]}
    assert len(ids) == len(every)
    of_key = {
        hardware.build_spec(x["item"]["spec"])["key"]: x["item"]["id"] for x in r.json()["results"]
    }
    wrong = []
    for (q, _), key in zip(said, keys, strict=True):
        page = (await member.get("/api/hardware", params={"q": q, "page_size": 2})).json()
        first = page["items"][0]["id"] if page["items"] else None
        if first != of_key[key] or page["suggested"]:
            wrong.append((q, first, page["suggested"]))
    assert not wrong
