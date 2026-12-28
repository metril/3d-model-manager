"""Hardware for a design: the tables of sizes and holes with a row each, the
STEP and STL files read back, and the look-ups over REST and MCP."""

from __future__ import annotations

import io
import json
import math

import pytest
import trimesh
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer

from app.pipeline import hardware_step
from app.services import hardware_dimensions as dims
from app.services.hardware_shapes import shape
from tests.assembly_helpers import make_model
from tests.test_hardware import add, member, mint, rds, screw  # noqa: F401  (fixtures)
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

LIB = "/api/ext/v2/library/hardware"

# ISO 273 close, normal, loose. Source: IS 1821 (identical adoption). Second: Albany County
# Fasteners' chart.
ISO_273 = """1.6 1.7 1.8 2; 2 2.2 2.4 2.6; 2.5 2.7 2.9 3.1; 3 3.2 3.4 3.6; 4 4.3 4.5 4.8;
5 5.3 5.5 5.8; 6 6.4 6.6 7; 8 8.4 9 10; 10 10.5 11 12; 12 13 13.5 14.5; 14 15 15.5 16.5;
16 17 17.5 18.5; 20 21 22 24"""
# ISO 2306 coarse. Source: its summary table (iTeh preview). Second: bd_warehouse
# tap_hole_sizes, to M10; M12 has the first only.
ISO_2306 = "1.6 1.25; 2 1.6; 2.5 2.05; 3 2.5; 4 3.3; 5 4.2; 6 5; 8 6.8; 10 8.5; 12 10.2"
# DIN 974-1 row 1, not from the standard itself. Source: calibr.pro chart. Second:
# noramark.com and mechcodex.com charts.
DIN_974 = "2 4.4; 2.5 5.5; 3 6.5; 4 8; 5 10; 6 11; 8 15; 10 18; 12 20"
# ISO 10642 theoretical maximum dk (Westfield Fasteners' table of the standard).
ISO_10642 = "3 6.72; 4 8.96; 5 11.2; 6 13.44; 8 17.92; 10 22.4; 12 26.88"
# t min of ISO 4762, ISO 7380-1 (bd_warehouse) and ISO 10642 (also Westfield).
DEPTHS = {
    "socket": "2 1; 2.5 1.1; 3 1.3; 4 2; 5 2.5; 6 3; 8 4; 10 5; 12 6",
    "button": "3 1.04; 4 1.3; 5 1.56; 6 2.08; 8 2.6; 10 3.12; 12 4.16",
    "countersunk": "3 1.1; 4 1.5; 5 1.9; 6 2.2; 8 3; 10 3.6; 12 4.3",
}


def rows(text: str) -> dict[float, list[float]]:
    found = (entry.split() for entry in text.split(";"))
    return {float(d): [float(v) for v in values] for d, *values in found}


def _check(table: dict, text: str):
    want = rows(text)
    assert set(table) == set(want)
    for d, values in want.items():
        got = table[d]
        assert list(got if isinstance(got, tuple) else (got,)) == values, d


def test_tables_row_by_row():
    _check(dims.CLEARANCE, ISO_273)
    _check(dims.TAP_DRILL, ISO_2306)
    _check(dims.COUNTERBORE, DIN_974)
    _check(dims.COUNTERSINK, ISO_10642)
    for head, text in DEPTHS.items():
        _check(dims.DRIVE_DEPTH[head], text)


# ISO 2306 table 2, where bd_warehouse tap_hole_sizes ("Soft") gives the same.
ISO_2306_FINE = """M8x1 7; M9x1 8; M10x1 9; M10x1.25 8.8; M12x1.25 10.8; M12x1.5 10.5;
M14x1.25 12.8; M14x1.5 12.5; M15x1.5 13.5; M16x1.5 14.5; M17x1.5 15.5; M18x1.5 16.5; M18x2 16"""
# ASME B18.2.8 close, normal, loose: bd_warehouse clearance_hole_sizes and
# amesweb.info's chart of the standard.
B18_2_8 = """#0 #51 #48 3/32; #1 #46 #43 #37; #2 3/32 #38 #32; #3 #36 #32 #30; #4 #31 #30 #27;
#5 9/64 5/32 11/64; #6 #23 #18 #13; #8 #15 #9 #3; #10 #5 #2 B; 1/4 17/64 9/32 19/64;
5/16 21/64 11/32 23/64; 3/8 25/64 13/32 27/64; 7/16 29/64 15/32 31/64; 1/2 17/32 9/16 39/64;
5/8 21/32 11/16 47/64; 3/4 25/32 13/16 29/32; 7/8 29/32 15/16 1+1/32"""
# 75 % thread: bd_warehouse ("Soft") and LittleMachineShop.com's chart.
TAPS = """#0-80 3/64; #1-64 #53; #1-72 #53; #2-56 #50; #2-64 #50; #3-48 #47; #3-56 #45;
#4-40 #43; #4-48 #42; #5-40 #38; #5-44 #37; #6-32 #36; #6-40 #33; #8-32 #29; #8-36 #29;
#10-24 #25; #10-32 #21; #12-24 #16; #12-28 #14; #12-32 #13; 1/4-20 #7; 1/4-28 #3; 1/4-32 7/32;
5/16-18 F; 5/16-24 I; 5/16-32 9/32; 3/8-16 5/16; 3/8-24 Q; 3/8-32 11/32; 7/16-14 U;
7/16-20 25/64; 7/16-28 Y; 1/2-13 27/64; 1/2-20 29/64; 1/2-28 15/32; 9/16-12 31/64;
9/16-18 33/64; 9/16-24 33/64; 5/8-11 17/32; 5/8-18 37/64; 5/8-24 37/64; 11/16-24 41/64;
3/4-10 21/32; 3/4-16 11/16; 3/4-20 45/64; 13/16-20 49/64; 7/8-9 49/64; 7/8-14 13/16;
7/8-20 53/64; 15/16-20 57/64"""
# Inches, bd_warehouse drill_sizes.csv.
DRILLS = """#53 .0595; #51 .067; #50 .07; #48 .076; #47 .0785; #46 .081; #45 .082; #43 .089;
#42 .0935; #38 .1015; #37 .104; #36 .1065; #33 .113; #32 .116; #31 .12; #30 .1285; #29 .136;
#27 .144; #25 .1495; #23 .154; #21 .159; #18 .1695; #16 .177; #15 .18; #14 .182; #13 .185;
#9 .196; #7 .201; #5 .2055; #3 .213; #2 .221; B .238; F .257; I .272; Q .332; U .368; Y .404"""


def words(text: str) -> dict[str, tuple[str, ...]]:
    found = (entry.split() for entry in text.split(";"))
    return {key: tuple(v.replace("+", " ") for v in values) for key, *values in found}


def test_fine_and_inch_tables_row_by_row():
    assert {k: float(v) for k, (v,) in words(ISO_2306_FINE).items()} == dims.TAP_DRILL_FINE
    assert words(B18_2_8) == dims.INCH_CLEARANCE
    assert {k: v for k, (v,) in words(TAPS).items()} == dims.INCH_TAP
    assert {k: float(v) for k, (v,) in words(DRILLS).items()} == dims.DRILL_INCH
    for drill in [d for row in dims.INCH_CLEARANCE.values() for d in row] + [
        *dims.INCH_TAP.values()
    ]:
        assert 0.04 * 25.4 < dims.drill_mm(drill) < 1.2 * 25.4, drill
    assert dims.drill_mm("1 1/32") == pytest.approx(26.19375)
    quarter = dims.holes("screw", {"thread": "1/4-20", "head": "button", "length": 12})
    assert values(quarter)["tap_drill"] == (5.105, "standard")
    assert values(quarter)["clearance_normal"] == (7.144, "standard")
    fine = dims.holes("screw", {"thread": "M10x1.25", "head": "hex", "length": 12})
    assert values(fine)["tap_drill"] == (8.8, "standard")


# thread, length, diameter, ruthex hole, CNC Kitchen hole. Makers' sheets: ruthex "RX-Reihe"
# datasheet (M2 to M8; M6x6.8 and M10 from bd_warehouse heatset_nut_parameters.csv), CNC
# Kitchen "Dimensions & Design Guidelines" poster.
MAKERS = """M2 3 3.6 - 3.2; M2 4 3.6 3.2 -; M2.5 4 4.6 - 4.0; M2.5 5.7 4.6 4.0 -;
M3 5.7 4.6 4.0 4.0; M3 4 4.6 4.0 -; M3 3 4.6 - 4.0; M3 4 5.0 4.4 4.4; M4 8.1 6.3 5.6 5.7;
M4 4 6.3 5.6 5.7; M5 9.5 7.1 6.4 6.5; M5 5.8 7.1 6.4 6.5;
M6 12.7 8.7 8.0 8.1; M6 6.8 8.7 8.0 -; M8 12.7 10.1 9.6 -;
M8 12.7 10.2 - 9.7; M10 12.7 12.6 12.0 12.0"""


def test_insert_rows():
    want = {}
    for row in MAKERS.split(";"):
        thread, length, od, *holes = row.split()
        named = zip((dims.RUTHEX, dims.CNCK), holes, strict=True)
        want[thread, float(length), float(od)] = {n: float(h) for n, h in named if h != "-"}
    assert want == dims.INSERTS
    ratios = [h / od for (_, _, od), holes in dims.INSERTS.items() for h in holes.values()]
    assert min(ratios) <= dims.INSERT_HOLE_RATIO <= max(ratios)


def values(found: dict) -> dict:
    return {name: (size.value, size.origin) for name, size in found.items()}


def test_a_screw_says_where_each_number_is_from():
    spec = {"thread": "M3", "head": "socket", "length": 8}
    assert values(dims.dimensions("screw", spec)) == {
        "diameter": (3, "entry"),
        "pitch": (0.5, "standard"),
        "length": (8, "entry"),
        "body_diameter": (3, "standard"),
        "head_diameter": (5.5, "standard"),
        "head_height": (3, "standard"),
        "drive_size": (2.5, "standard"),
        "drive_depth": (1.3, "standard"),
    }
    assert values(dims.holes("screw", spec)) == {
        "clearance_close": (3.2, "standard"),
        "clearance_normal": (3.4, "standard"),
        "clearance_loose": (3.6, "standard"),
        "tap_drill": (2.5, "standard"),
        "counterbore_diameter": (6.5, "standard"),
        "counterbore_depth": (3, "standard"),
    }


def test_what_has_no_source_is_left_out():
    inch = {"thread": "#4-40", "head": "socket", "length": 9.525}
    found = dims.dimensions("screw", inch)
    assert set(found) == {"diameter", "pitch", "length"}
    assert found["pitch"].value == 0.635
    holes = dims.holes("screw", inch)
    assert set(holes) == {f"clearance_{n}" for n in ("close", "normal", "loose")} | {"tap_drill"}
    assert dims.unsourced("screw", inch, holes) == (
        "No sourced size for: counterbore. Take it from the maker or measure."
    )
    thumb = {"thread": "M3", "head": "thumb", "length": 8}
    assert "head_diameter" not in dims.dimensions("screw", thumb)
    assert dims.estimated("screw", thumb) == "head"
    fine = {"thread": "M3x0.35", "head": "socket", "length": 8}
    holes = dims.holes("screw", fine)
    assert "tap_drill" not in holes and "tap drill" in dims.unsourced("screw", fine, holes)
    assert "drive_size" not in dims.dimensions(
        "screw", {**thumb, "head": "socket", "drive": "torx"}
    )


def test_insert_hole_is_the_makers_else_an_estimate():
    spec = {"thread": "M3", "length": 5.7, "outside_diameter": 4.6}
    hole = dims.holes("insert", spec)["insert_hole_diameter"]
    assert (hole.value, hole.origin) == (4.0, "estimate") and "ruthex" in hole.note
    hole = dims.holes("insert", spec, [("Acme", 4.2)])["insert_hole_diameter"]
    assert (hole.value, hole.origin) == (4.2, "entry")
    odd = dims.holes("insert", {**spec, "outside_diameter": 5.5})["insert_hole_diameter"]
    assert (odd.value, odd.origin) == (4.8, "estimate")
    huge = dims.holes("insert", {**spec, "outside_diameter": 20})
    assert "insert_hole_diameter" not in huge
    assert dims.holes("insert", spec)["clearance_normal"].value == 3.4


def read_step(data: bytes, tmp_path):
    path = tmp_path / "p.step"
    path.write_bytes(data)
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    reader.TransferRoots()
    body = reader.OneShape()
    explorer, solids = TopExp_Explorer(body, TopAbs_SOLID), 0
    while explorer.More():
        solids += 1
        explorer.Next()
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(body, props)
    return solids, props.Mass()


def cylinder(d: float, h: float) -> float:
    return math.pi * d * d / 4 * h


def hexagon(across: float, h: float) -> float:
    return math.sqrt(3) / 2 * across**2 * h


# (category, spec, lowest z, highest z, width along x, exact volume)
SOLIDS = [
    ("pin", {"diameter": 3, "length": 10}, -10, 0, 3, cylinder(3, 10)),
    ("washer", {"style": "flat", "thread": "M3"}, 0, 0.5, 7, cylinder(7, 0.5) - cylinder(3.2, 0.5)),
    (
        "nut",
        {"style": "hex", "thread": "M3"},
        0,
        2.4,
        5.5 / math.cos(math.pi / 6),
        hexagon(5.5, 2.4) - cylinder(3.24, 2.4),
    ),
    ("magnet", {"shape": "block", "length": 10, "width": 5, "thickness": 2}, -2, 0, 10, 100),
    (
        "screw",
        {"head": "hex", "thread": "M3", "length": 8},
        -8,
        2,
        5.5 / math.cos(math.pi / 6),
        hexagon(5.5, 2) + cylinder(3, 8),
    ),
]


@pytest.mark.parametrize(("category", "spec", "low", "high", "width", "volume"), SOLIDS)
def test_step_reads_back_as_a_solid(tmp_path, category, spec, low, high, width, volume):
    drawn = shape(category, {"category": category, **spec}).model_dump(mode="json")
    body = hardware_step.step(drawn, "part")
    assert b"Units mm, seat at 0, axis +z" in body and b".MILLI." in body
    solids, got = read_step(body, tmp_path)
    assert solids == 1 and got == pytest.approx(volume, rel=1e-4)
    mesh = trimesh.load(io.BytesIO(hardware_step.stl(drawn)), file_type="stl")
    assert mesh.is_watertight and mesh.volume == pytest.approx(volume, rel=0.01)
    assert mesh.bounds[0][2] == pytest.approx(low) and mesh.bounds[1][2] == pytest.approx(high)
    assert mesh.extents[0] == pytest.approx(width, rel=0.001)


def test_every_shape_makes_one_closed_solid(tmp_path):
    threaded = [("insert", {"thread": "M3", "length": 5.7, "outside_diameter": 4.6})]
    threaded += [("threaded_rod", {"thread": "M3", "length": 20})]
    for head in [
        "socket",
        "button",
        "countersunk",
        "pan",
        "set",
        "cheese",
        "low_profile",
        "flange",
        "button_flange",
    ]:
        threaded.append(("screw", {"head": head, "thread": "M3", "length": 8}))
    threaded.append(("screw", {"head": "thumb", "thread": "M3", "length": 8}))
    shoulder = {"head": "shoulder", "thread": "M3", "length": 4}
    threaded.append(("screw", shoulder | {"shoulder_diameter": 4, "shoulder_length": 6}))
    threaded += [("nut", {"style": s, "thread": "M5"}) for s in ["lock", "square", "square_thin"]]
    threaded += [("nut", {"style": s, "thread": "M5"}) for s in ("flange", "t_slot")]
    threaded += [("washer", {"style": s, "thread": "M5"}) for s in ("large", "spring")]
    for ends in ("male_female", "female_female"):
        threaded.append(("standoff", {"ends": ends, "thread": "M3", "length": 10}))
    plain = [
        ("bearing", {"code": "608", "bore": 8, "outside_diameter": 22, "width": 7}),
        ("o_ring", {"inside_diameter": 10, "section": 2}),
        ("rivet", {"head": "countersunk", "diameter": 4, "length": 8}),
        ("rivet", {"head": "dome", "diameter": 4, "length": 8}),
        ("spring", {"outside_diameter": 6, "wire": 1, "length": 10}),
        ("spacer", {"inside_diameter": 3, "outside_diameter": 6, "length": 5}),
        ("custom", {"kind": "clip", "size": [1, 2, 3]}),
    ]
    for category, spec in threaded + plain:
        drawn = shape(category, {"category": category, **spec}).model_dump(mode="json")
        mesh = trimesh.load(io.BytesIO(hardware_step.stl(drawn)), file_type="stl")
        assert mesh.is_watertight and len(mesh.split()) == 1, (category, spec)
        assert read_step(hardware_step.step(drawn, "x"), tmp_path)[0] == 1, (category, spec)


async def test_what_a_first_look_up_tries(client, member):  # noqa: F811
    key = await mint(member, "library")
    r = await client.get(LIB, params={"q": "608"}, headers=key)
    offered = r.json()["suggested"][0]
    assert offered["spec"]["code"] == "608" and offered["holes"]["seat_diameter"]["value"] == 22
    assert offered["seat"].startswith("z=0 is the outer face")
    r = await client.get(LIB, params={"category": "insert", "thread": "M3"}, headers=key)
    assert r.json()["suggested"][0]["spec"]["length"] == 5.7 and r.json()["hint"] is None


M3 = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}


async def test_one_lookup_with_a_read_only_key(client, member, tmp_path):  # noqa: F811
    key = await mint(member, "library")
    r = await client.get(LIB, params={"q": "m3x8 shcs"}, headers=key)
    assert r.status_code == 200, r.text
    offered = r.json()["suggested"][0]
    assert offered["holes"]["clearance_normal"] == {
        "value": 3.4,
        "unit": "mm",
        "from": "standard",
        "note": "ISO 273",
    }
    assert r.json()["print_allowance"]["from"] == "estimate"
    r = await client.get(LIB, params={"q": "insert m3"}, headers=key)
    assert {s["spec"]["length"] for s in r.json()["suggested"]} == {5.7, 4, 3}
    for spec in ("m3x8 shcs", json.dumps(M3)):
        r = await client.get(f"{LIB}/shape.step", params={"spec": spec}, headers=key)
        assert r.status_code == 200, r.text
        assert r.headers["x-shape"].startswith("mm; seat at 0; axis +z")
        assert read_step(r.content, tmp_path)[0] == 1
    r = await client.get(f"{LIB}/shape.stl", params={"spec": "m3x5.7 insert"}, headers=key)
    assert r.status_code == 200, r.text
    r = await client.get(LIB, params={"category": "screw", "thread": "M3"}, headers=key)
    assert "m3x8 shcs" in r.json()["hint"]
    r = await client.get(f"{LIB}/shape.stl", params={"spec": "screw"}, headers=key)
    assert r.status_code == 422, r.text
    r = await client.get(f"{LIB}/shape.obj", params={"spec": "m3 nut"}, headers=key)
    assert r.status_code == 404
    assert (await client.get(f"{LIB}/shape.step?spec=m3%20nut")).status_code == 401


async def test_filters_and_mine(client, member):  # noqa: F811
    added = await add(member, screw(6), screw(10), screw(16), screw(10, head="button"))
    short = added[1]["item"]["id"]
    both = await mint(member, "library", "inventory")
    params = {"thread": "m3", "head": "socket", "length_to": 11}
    r = await client.get(LIB, params=params, headers=both)
    assert [i["spec"]["length"] for i in r.json()["items"]] == [10, 6], r.text
    body = {"entries": [{"hardware_id": short, "quantity": 5}]}
    r = await client.post("/api/ext/v2/library/hardware-stock", json=body, headers=both)
    assert r.status_code == 200, r.text
    r = await client.get(LIB, params={"mine": True}, headers=both)
    assert [i["id"] for i in r.json()["items"]] == [short]
    r = await client.get(LIB, params={"mine": True}, headers=await mint(member, "library"))
    assert r.status_code == 200 and r.json()["total"] == 4, r.text
    assert "inventory scope" in r.json()["hint"]


async def test_get_hardware(app, client, member):  # noqa: F811
    added = await add(member, screw(8))
    entry = added[0]["item"]["id"]
    async with connect(app, await mint(member, "library")) as mcp:
        assert "get_hardware" in mcp.instructions
        parts = [entry, "m3x8 shcs", "insert m3", "m3x12 shcs", M3, "screw", 999999]
        out, error = await call(mcp, "get_hardware", parts=parts)
        assert error is None, error
        found = out["parts"]
        assert found[0]["id"] == found[1]["id"] == entry and found[-3]["id"] == entry
        assert [p["spec"]["length"] for p in found[2:5]] == [5.7, 4, 3]
        assert found[5]["in_catalogue"] is False and "error" in found[-2]
        assert "error" in found[-1] and out["download"]["headers"]
        for part in (found[0], found[2]):
            path = part["cad"]["step"]["url"].split("localhost", 1)[1]
            r = await client.get(path, headers=await mint(member, "library"))
            assert r.status_code == 200 and r.content.startswith(b"ISO-10303"), r.text
        out, error = await call(mcp, "find_hardware", q="m3 nut", mine=True)
        assert error is None and "inventory scope" in out["note"] and "total" in out


async def test_a_guide_item_may_give_a_spec(app, client, member):  # noqa: F811
    both = await mint(member, "library", "inventory")
    _, version = await make_model(client, both)
    ops = [{"op": "replace_items", "items": [{"id": "s", "spec": "m3x8 shcs", "quantity": 4}]}]
    async with connect(app, await mint(member, "library")) as mcp:
        args = {"version_id": version, "changes": {"operations": ops}, "expected_version": 0}
        _, error = await call(mcp, "update_assembly_guide", **args)
        assert error["code"] == "missing_scope", error
    async with connect(app, both) as mcp:
        _, error = await call(mcp, "update_assembly_guide", **args)
        assert error is None, error
        out, _ = await call(mcp, "find_hardware", q="m3x8")
        assert out["total"] == 1 and out["items"][0]["name"] == "Screw, socket head, M3 x 8"

    # a write that fails adds nothing: one transaction
    item = {"id": "n", "spec": "m4 nut", "quantity": 1}
    bad = {"id": "o", "name": "Glue", "quantity": 1, "source_id": 9}
    bad["hardware_id"] = 999999
    ops = [{"op": "replace_items", "items": [item, bad]}]
    r = await client.patch(
        f"/api/ext/v2/library/versions/{version}/guide",
        json={"operations": ops},
        headers=both | {"If-Match": '"v1"'},
    )
    assert r.status_code >= 400, r.text
    r = await client.get(LIB, params={"q": "m4 nut"}, headers=both)
    assert r.json()["total"] == 0, r.text
    r = await client.put(
        f"/api/ext/v2/library/versions/{version}/guide",
        json={"items": [item, bad]},
        headers=both | {"If-Match": '"v1"'},
    )
    assert r.status_code >= 400, r.text
    r = await client.get(LIB, params={"q": "m4 nut"}, headers=both)
    assert r.json()["total"] == 0, r.text
    r = await client.put(
        f"/api/ext/v2/library/versions/{version}/guide",
        json={"items": [item]},
        headers=both | {"If-Match": '"v1"'},
    )
    assert r.status_code == 200, r.text
    r = await client.get(LIB, params={"q": "m4 nut"}, headers=both)
    assert r.json()["total"] == 1, r.text


def cs(head: str = "countersunk", drive: str | None = None, **more) -> dict:
    spec = {"category": "screw", "head": head, "thread": "M4", "length": 10}
    return spec | ({"drive": drive} if drive else {}) | more


@pytest.mark.parametrize(
    "head, drive, standard, diameter",
    [
        ("countersunk", None, "ISO 10642", 7.53),
        ("countersunk", "hex", "ISO 10642", 7.53),
        ("countersunk", "phillips", "ISO 7046-1", 8.4),
        ("countersunk", "pozidriv", "ISO 7046-1", 8.4),
        ("countersunk", "torx", "ISO 14581", 8.4),
        ("pan", None, "DIN 7985", 8),
        ("pan", "phillips", "ISO 7045", 8),
        ("pan", "torx", "ISO 14583", 8),
    ],
)
def test_the_head_standard_goes_by_the_drive(head, drive, standard, diameter):
    found = dims.dimensions("screw", cs(head, drive))["head_diameter"]
    assert (found.value, found.origin) == (diameter, "standard")
    assert found.note.startswith(standard)
    if head == "countersunk":
        sink = dims.holes("screw", cs(head, drive))["countersink_diameter"]
        assert sink.value == (9.4 if diameter == 8.4 else 8.96)
        assert sink.note.startswith(standard)


@pytest.mark.parametrize("head, drive", [("countersunk", "slotted"), ("pan", "hex")])
def test_a_drive_without_a_table_has_no_head_sizes(head, drive):
    assert "head_diameter" not in dims.dimensions("screw", cs(head, drive))
    assert "head" in dims.estimated("screw", cs(head, drive))


def test_a_stated_standard_wins_over_the_guess():
    spec = cs("pan", "phillips")
    found = dims.dimensions("screw", spec, "DIN 7985")["head_height"]
    assert (found.value, found.origin) == (3.1, "standard") and found.note == "DIN 7985"
    # one without a table: the usual sizes, and not as that standard's
    found = dims.dimensions("screw", cs(), "DIN 7991")["head_diameter"]
    assert (found.value, found.origin) == (7.53, "estimate") and "DIN 7991" in found.note
    sink = dims.holes("screw", cs(), standard="DIN 7991")["countersink_diameter"]
    assert sink.origin == "estimate"
    # the same head by another name
    button = dims.dimensions("screw", cs("button"), "ISO 7380")["head_diameter"]
    assert button.origin == "standard"


@pytest.mark.parametrize(
    "head, drive, stated, diameter",
    [
        ("countersunk", "torx", "ISO 10642", 8.4),
        ("countersunk", "phillips", "ISO 14581", 8.4),
        ("countersunk", "hex", "ISO 7046-1", 7.53),
        ("pan", "torx", "DIN 7985", 8),
    ],
)
def test_a_stated_standard_against_the_drive_is_not_used(head, drive, stated, diameter):
    found = dims.dimensions("screw", cs(head, drive), stated)["head_diameter"]
    assert (found.value, found.origin) == (diameter, "estimate") and stated in found.note
    if head == "countersunk":
        sink = dims.holes("screw", cs(head, drive), standard=stated)["countersink_diameter"]
        assert (sink.value, sink.origin) == (8.96 if drive == "hex" else 9.4, "estimate")


@pytest.mark.parametrize(
    "head, drive, stated, thread",
    [
        ("countersunk", None, "ISO 7046-1", "M4"),
        ("countersunk", "torx", "ISO 10642", "M4"),
        ("countersunk", None, "DIN 7991", "M4"),
        ("pan", "phillips", "DIN 7985", "M5"),
        ("pan", None, "ISO 7045", "M5"),
        ("pan", None, None, "M5"),
    ],
)
def test_the_head_drawn_is_the_head_listed(head, drive, stated, thread):
    spec = cs(head, drive, thread=thread)
    listed = dims.dimensions("screw", spec, stated)["head_diameter"]
    solid = shape("screw", spec, stated).solids[0]
    assert max(r for r, _ in solid.profile) * 2 == pytest.approx(listed.value)
    estimated = "head" in (dims.estimated("screw", spec, stated) or "")
    assert estimated == (listed.origin == "estimate")


@pytest.mark.parametrize(
    "head, stated, standard",
    [
        ("socket", "DIN EN ISO 4762", "ISO 4762"),
        ("socket", "ISO4762", "ISO 4762"),
        ("socket", "ISO 4762:2004", "ISO 4762"),
        ("socket", "iso 4762-2004", "ISO 4762"),
        ("socket", "DIN912", "ISO 4762"),
        ("socket", "ISO 4762 / DIN 912", "ISO 4762"),
        ("countersunk", "ISO14581", "ISO 14581"),
        ("countersunk", "DIN EN ISO 7046-1:2011", "ISO 7046-1"),
        ("button", "ISO 7380", "ISO 7380-1"),
        ("pan", "ISO 7045 (DIN 7985)", "ISO 7045"),
    ],
)
def test_a_standard_is_read_however_it_is_written(head, stated, standard):
    found = dims.dimensions("screw", cs(head), stated)["head_diameter"]
    assert found.origin == "standard" and found.note.split(":")[0] == standard


@pytest.mark.parametrize("stated", ["ISO 47620", "ISO 7380-2", "DIN 9120", "8.8"])
def test_another_standard_is_not_one_of_these(stated):
    head = "button" if "7380" in stated else "socket"
    found = dims.dimensions("screw", cs(head), stated)["head_diameter"]
    assert found.origin == "estimate"
