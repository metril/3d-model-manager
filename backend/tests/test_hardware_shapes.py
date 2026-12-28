"""The nominal form of every catalogue category: each frozen size row against
the standard it names, and the meshes.

``snapshots/hardware_mesh.json`` holds shapes with the box and volume of their
Python mesh, for the web's mesh to be compared with (within 1 %). Rewrite it
with ``HARDWARE_MESH_UPDATE=1``."""

from __future__ import annotations

import importlib.util
import json
import math
import os

import numpy as np
import pytest

from app.pipeline import hardware_mesh
from app.schemas.hardware import HardwareEntryIn
from app.services import hardware
from app.services.hardware_shapes import diameter, shape
from tests.migration_helpers import BACKEND_DIR

SNAPSHOT = BACKEND_DIR / "tests" / "snapshots" / "hardware_mesh.json"


def rows(text: str) -> dict[float, tuple[float, ...]]:
    """``M3 5.5 3; M4 7 4`` as ``{3: (5.5, 3), 4: (7, 4)}``."""
    found = (entry.split() for entry in text.split(";"))
    return {float(m[1:]): tuple(float(v) for v in values) for m, *values in found}


def build(category: str, **spec):
    return shape(category, {"category": category, **spec})


def points(solid) -> tuple[list[float], list[float]]:
    return [r for r, _ in solid.profile], [z for _, z in solid.profile]


def thread(d: float) -> str:
    return f"M{d:g}"


def screw(head: str, d: float, length: float = 20):
    return build("screw", head=head, thread=thread(d), length=length)


# ISO 4762 (fasten.it din_en_iso_4762; cq_warehouse socket_head_cap): dk, k, s
ISO_4762 = rows(
    "M2 3.8 2 1.5; M2.5 4.5 2.5 2; M3 5.5 3 2.5; M4 7 4 3; M5 8.5 5 4; M6 10 6 5;"
    " M8 13 8 6; M10 16 10 8; M12 18 12 10"
)
# ISO 7380-1 (fasten.it din_en_iso_7380-1; cq_warehouse button_head): dk, k, s
ISO_7380 = rows(
    "M3 5.7 1.65 2; M4 7.6 2.2 2.5; M5 9.5 2.75 3; M6 10.5 3.3 4; M8 14 4.4 5;"
    " M10 17.5 5.5 6; M12 21 6.6 8"
)
# ISO 10642, real head (bd_warehouse countersunk_head; normtorial dk actual min): dk, k, s
ISO_10642 = rows(
    "M3 5.54 1.86 2; M4 7.53 2.48 2.5; M5 9.43 3.1 3; M6 11.34 3.72 4; M8 15.24 4.96 5;"
    " M10 19.22 6.2 6; M12 23.12 7.44 8"
)
# DIN 7985 (fasten.it din_7985; Westfield): dk, k
DIN_7985 = rows("M2 4 1.6; M2.5 5 2; M3 6 2.4; M4 8 3.1; M5 10 3.8; M6 12 4.6; M8 16 6")
# ISO 4017 (boltsparts ISO4017; wermac metric bolts, DIN s at M10/M12): s, k
ISO_4017 = rows(
    "M2 4 1.4; M2.5 5 1.7; M3 5.5 2; M4 7 2.8; M5 8 3.5; M6 10 4; M8 13 5.3; M10 16 6.4; M12 18 7.5"
)
# ISO 4026 (cq_warehouse set screw, one source): key
ISO_4026 = rows("M2 0.9; M2.5 1.3; M3 1.5; M4 2; M5 2.5; M6 3; M8 4; M10 5; M12 6")


@pytest.mark.parametrize("d", ISO_4762)
def test_socket_head_iso_4762(d):
    dk, k, key = ISO_4762[d]
    r, z = points(screw("socket", d).solids[0])
    assert (max(r) * 2, max(z), min(z)) == pytest.approx((dk, k, -20))
    assert max(r[i] for i, v in enumerate(z) if v < k and r[i] < d / 2) * 2 == pytest.approx(
        min(key / math.cos(math.pi / 6), 1.3 * d), abs=1e-3
    )


@pytest.mark.parametrize("d", ISO_7380)
def test_button_head_iso_7380(d):
    dk, k, _ = ISO_7380[d]
    r, z = points(screw("button", d).solids[0])
    assert (max(r) * 2, max(z)) == pytest.approx((dk, k))


@pytest.mark.parametrize("d", ISO_10642)
def test_countersunk_iso_10642(d):
    dk, k, _ = ISO_10642[d]
    solid = screw("countersunk", d).solids[0]
    r, z = points(solid)
    assert (max(r) * 2, max(z)) == pytest.approx((dk, 0))  # the top face is the seat
    assert [d / 2, -k] in [pytest.approx(list(p)) for p in solid.profile]


@pytest.mark.parametrize("d", DIN_7985)
def test_pan_head_din_7985(d):
    dk, k = DIN_7985[d]
    r, z = points(screw("pan", d).solids[0])
    assert (max(r) * 2, max(z)) == pytest.approx((dk, k))


@pytest.mark.parametrize("d", ISO_4017)
def test_hex_head_iso_4017(d):
    s, k = ISO_4017[d]
    head = screw("hex", d).solids[0]
    r, z = points(head)
    assert head.sides == 6 and max(z) == pytest.approx(k)
    assert max(r) * 2 * math.cos(math.pi / 6) == pytest.approx(s, abs=1e-3)


@pytest.mark.parametrize("d", ISO_4026)
def test_set_screw_iso_4026(d):
    (key,) = ISO_4026[d]
    r, z = points(screw("set", d).solids[0])
    assert (max(r) * 2, max(z)) == pytest.approx((d, 0))
    socket = min(v for v in r if v > 0)
    assert socket == pytest.approx(min(key / 2 / math.cos(math.pi / 6), 0.4 * d), abs=1e-3)


# style: (standard and source, sides, (across flats, height) by thread)
NUTS = {
    # ISO 4032 (wermac nut chart; cq_warehouse hex_nut)
    "hex": (6, "M2 4 1.6; M2.5 5 2; M3 5.5 2.4; M4 7 3.2; M5 8 4.7; M6 10 5.2; M8 13 6.8;"
            " M10 16 8.4; M12 18 10.8"),
    # DIN 985 (fasten.it din_985), from M3
    "lock": (6, "M3 5.5 4; M4 7 5; M5 8 5; M6 10 6; M8 13 8;"
             " M10 17 10; M12 19 12"),
    # DIN 562 (fasten.it din_562; cdefasteners to M5)
    "square_thin": (4, "M2 4 1.2; M2.5 5 1.6; M3 5.5 1.8; M4 7 2.2; M5 8 2.7; M6 10 3.2;"
                    " M8 13 4; M10 16 5"),
    # DIN 557 (cq_warehouse square_nut, one source)
    "square": (4, "M5 8 4; M6 10 5; M8 13 6.5; M10 17 8; M12 19 10"),
    # DIN 6923 (cq_warehouse hex_nut_with_flange, one source)
    "flange": (6, "M5 8 5; M6 10 6; M8 13 8; M10 15 10; M12 18 12"),
}  # fmt: skip


@pytest.mark.parametrize(("style", "d"), [(k, d) for k, v in NUTS.items() for d in rows(v[1])])
def test_nut_rows(style, d):
    sides, table = NUTS[style]
    s, m = rows(table)[d]
    found = build("nut", style=style, thread=thread(d))
    body = found.solids[1 if style == "flange" else 0]
    r, _ = points(body)
    assert body.sides == sides and found.length == pytest.approx(m)
    assert max(r) * 2 * math.cos(math.pi / sides) == pytest.approx(s, abs=1e-3)
    assert min(r) * 2 == pytest.approx(1.08 * d, abs=1e-3)


@pytest.mark.parametrize("d", [5, 6, 8, 10, 12])
def test_flange_din_6923(d):
    dc, c = {5: (11.8, 1), 6: (14.2, 1.1), 8: (17.9, 1.2), 10: (21.8, 1.5), 12: (26, 1.8)}[d]
    r, z = points(build("nut", style="flange", thread=thread(d)).solids[0])
    assert (max(r) * 2, max(z)) == pytest.approx((dc, c))


# hole, outside, thickness
WASHERS = {
    # ISO 7089 (fasten.it; bd_warehouse plain_washer, which lists the largest h)
    "flat": "M2 2.2 5 0.3; M2.5 2.7 6 0.5; M3 3.2 7 0.5; M4 4.3 9 0.8; M5 5.3 10 1;"
    " M6 6.4 12 1.6; M8 8.4 16 1.6; M10 10.5 20 2; M12 13 24 2.5",
    # ISO 7093-1 (fasten.it; cq_warehouse)
    "large": "M3 3.2 9 0.8; M4 4.3 12 1; M5 5.3 15 1.2; M6 6.4 18 1.6; M8 8.4 24 2;"
    " M10 10.5 30 2.5; M12 13 37 3",
    # DIN 127 B (fasten.it din_127, one source)
    "spring": "M2 2.1 4.4 0.5; M2.5 2.6 5.1 0.6; M3 3.1 6.2 0.8; M4 4.1 7.6 0.9;"
    " M5 5.1 9.2 1.2; M6 6.1 11.8 1.6; M8 8.1 14.8 2; M10 10.2 18.1 2.2; M12 12.2 21.1 2.5",
}


@pytest.mark.parametrize(("style", "d"), [(k, d) for k, v in WASHERS.items() for d in rows(v)])
def test_washer_rows(style, d):
    hole, outside, h = rows(WASHERS[style])[d]
    r, z = points(build("washer", style=style, thread=thread(d)).solids[0])
    assert (min(r) * 2, max(r) * 2, max(z)) == pytest.approx((hole, outside, h))


# ISO 7046-1 and ISO 14581, real head (published tables of the two; bd_warehouse's
# iso14581 k agrees, its dk is the sharp one): dk, k
CROSS_COUNTERSUNK = rows(
    "M2 3.8 1.2; M2.5 4.7 1.5; M3 5.5 1.65; M4 8.4 2.7; M5 9.3 2.7; M6 11.3 3.3;"
    " M8 15.8 4.65; M10 18.3 5"
)
# ISO 7045 and ISO 14583 (bd_warehouse iso14583; Fuller Fasteners' ISO 7045): dk, k
CROSS_PAN = rows(
    "M2 4 1.6; M2.5 5 2.1; M3 5.6 2.4; M4 8 3.1; M5 9.5 3.7; M6 12 4.6; M8 16 6; M10 20 7.5"
)


@pytest.mark.parametrize("drive", ["phillips", "torx"])
@pytest.mark.parametrize("head, table", [("countersunk", CROSS_COUNTERSUNK), ("pan", CROSS_PAN)])
def test_a_head_goes_by_its_drive(head, table, drive):
    for d, (dk, k) in table.items():
        spec = {"head": head, "thread": thread(d), "length": 20, "drive": drive}
        r, z = points(build("screw", **spec).solids[0])
        assert max(r) * 2 == pytest.approx(dk)
        if head == "pan":
            assert max(z) == pytest.approx(k)
        else:
            assert [d / 2, -k] in [pytest.approx([a, b]) for a, b in zip(r, z, strict=True)]


def test_other_threads_go_by_proportion():
    assert diameter("#4-40") == pytest.approx(2.8448)
    assert diameter("1/4-20") == pytest.approx(6.35)
    assert diameter("ST2.9") == 2.9
    # a metric size the standard lacks, and a thread that is not metric
    for name, d in (("M16", 16), ("ST3.5", 3.5), ("#6-32", diameter("#6-32"))):
        r, z = points(build("screw", head="socket", thread=name, length=10).solids[0])
        assert (max(r) * 2, max(z)) == pytest.approx((1.7 * d, d), abs=1e-3)
    r, _ = points(build("screw", head="countersunk", thread="M2", length=6).solids[0])
    assert max(r) * 2 == pytest.approx(3.8)


# Below M3: ISO 7046-1 (fasten.it din_en_iso_7046_1).
@pytest.mark.parametrize(
    "thread, dk, sharp",
    [("M1.6", 3, 3.6), ("M2", 3.8, 4.4), ("M2.5", 4.7, 5.5),
     ("M3", 5.54, 6.72), ("M16", 29.92, 35.2), ("1/4-20", 11.875, 13.97)],
)  # fmt: skip
def test_a_countersunk_head_is_real_and_seats_flush(thread, dk, sharp):
    solid = build("screw", head="countersunk", thread=thread, length=20).solids[0]
    r, z = points(solid)
    assert max(r) * 2 == pytest.approx(dk, abs=1e-2)
    rim = min(z for radius, z in zip(r, z, strict=True) if radius == max(r))
    assert (max(r) - rim) * 2 == pytest.approx(sharp, abs=1e-2)  # the cone, at the seat


def _catalogue() -> list[tuple[str, dict]]:
    """Every seeded entry, and the categories and styles the seed lacks."""
    path = next((BACKEND_DIR / "alembic" / "versions").glob("b7e2c9a4d1f6_*.py"))
    module = importlib.util.module_from_spec(
        spec := importlib.util.spec_from_file_location("s", path)
    )
    spec.loader.exec_module(module)
    seeded = [r.get("spec", r) for r in module.seed_rows()]
    seeded = [json.loads(s) if isinstance(s, str) else s for s in seeded]
    extra = [
        {"category": "screw", "head": "set", "thread": "M3", "length": 4},
        {"category": "screw", "head": "countersunk", "thread": "M8", "length": 3},
        {"category": "screw", "head": "pan", "thread": "ST2.2", "length": 0.5},
        {"category": "nut", "style": "square", "thread": "M5"},
        {"category": "nut", "style": "flange", "thread": "M5"},
        {"category": "nut", "style": "t_slot", "thread": "M5"},
        {"category": "washer", "style": "large", "thread": "M3"},
        {"category": "washer", "style": "spring", "thread": "M3"},
        {"category": "standoff", "ends": "male_female", "thread": "M2.5", "length": 11},
        {"category": "standoff", "ends": "female_female", "thread": "M3", "length": 0.5},
        {"category": "magnet", "shape": "block", "length": 10, "width": 5, "thickness": 2},
    ]
    built = [hardware.build(HardwareEntryIn.model_validate({"spec": e}).spec) for e in extra]
    return [(s["category"], s) for s in seeded + [b["spec"] | {} for b in built]]


def test_every_category_and_style_makes_a_closed_mesh():
    seen = set()
    for category, spec in _catalogue():
        found = shape(category, {"category": category, **spec})
        mesh = hardware_mesh.build(found.model_dump(mode="json"))
        assert np.isfinite(mesh.vertices).all() and mesh.is_watertight, spec
        assert mesh.volume > 0 and len(mesh.faces) < 1500, spec
        assert np.ptp(mesh.vertices[:, 2]) == pytest.approx(found.length, abs=1e-3), spec
        seen.add((category, spec.get("head") or spec.get("style") or spec.get("ends")))
    assert len(seen) >= 19


def test_tones():
    assert build("insert", thread="M3", length=4, outside_diameter=4.6).tone == "brass"
    assert screw("socket", 3).tone == "steel"
    black = build("screw", head="socket", thread="M3", length=8, finish="black oxide")
    assert black.tone == "dark"
    assert build("magnet", shape="disc", diameter=6, thickness=2).tone == "magnet"


@pytest.mark.parametrize(
    ("axis", "turn"), [((0, 0, 1), 0), ((0, 0, -1), 0), ((1, 0, 0), 90), ((0.6, 0, 0.8), 30)]
)
def test_frame_turns_z_onto_the_axis(axis, turn):
    matrix = hardware_mesh.frame(axis, turn)
    assert matrix[:3, :3] @ [0, 0, 1] == pytest.approx(axis, abs=1e-9)
    assert np.linalg.det(matrix[:3, :3]) == pytest.approx(1)


SAMPLES = [
    ("screw", {"head": h, "thread": "M3", "length": 8})
    for h in ("socket", "button", "countersunk", "pan", "hex", "set")
] + [
    ("nut", {"style": s, "thread": "M5"})
    for s in ("hex", "lock", "square", "square_thin", "flange", "t_slot")
] + [
    ("washer", {"style": "flat", "thread": "M3"}),
    ("insert", {"thread": "M3", "length": 4, "outside_diameter": 4.6}),
    ("standoff", {"ends": "male_female", "thread": "M3", "length": 10}),
    ("magnet", {"shape": "block", "length": 10, "width": 5, "thickness": 2}),
    ("bearing", {"code": "608", "bore": 8, "outside_diameter": 22, "width": 7}),
]  # fmt: skip


def test_the_snapshot_the_web_compares_with():
    out = []
    for category, spec in SAMPLES:
        found = build(category, **spec).model_dump(mode="json", exclude_none=True)
        mesh = hardware_mesh.build(found)
        name = " ".join([category, *(str(v) for v in spec.values())])
        box = [[round(float(v), 3) + 0.0 for v in corner] for corner in mesh.bounds]
        out.append({"name": name, "shape": found, "box": box, "volume": round(mesh.volume, 3)})
    if os.environ.get("HARDWARE_MESH_UPDATE"):
        SNAPSHOT.write_text(json.dumps(out, indent=1) + "\n")
    assert json.loads(SNAPSHOT.read_text()) == json.loads(json.dumps(out))
