"""Hole finding on small made meshes, and on meshes that try to break it."""

from __future__ import annotations

import math
import time

import numpy as np
import pytest
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from shapely.geometry import Polygon

from app.models.enums import BlobFormat
from app.pipeline import convert, holes
from tests import cad_parts


def turned(profile, sections: int = 32) -> trimesh.Trimesh:
    mesh = trimesh.creation.revolve(np.array(profile, dtype=float), sections=sections)
    mesh.merge_vertices()
    if mesh.volume < 0:
        mesh.invert()
    return mesh


THROUGH = [(1.7, 0), (8, 0), (8, 4), (1.7, 4), (1.7, 0)]
BLIND = [(0, 0), (8, 0), (8, 5), (2, 5), (2, 1), (0, 1)]
SUNK = [(1.7, 0), (8, 0), (8, 4), (3.2, 4), (1.7, 2.5), (1.7, 0)]


def summary(found: list[dict]) -> list[tuple]:
    return sorted(
        (h["d"], h["depth"], h["through"], round(h["axis"][2]), round(h["at"][2], 1),
         h.get("countersunk", False))
        for h in found
    )  # fmt: skip


def test_through_blind_and_countersunk():
    assert summary(holes.find_in(turned(THROUGH))) == [
        (3.4, 4, True, -1, 0, False),
        (3.4, 4, True, 1, 4, False),
    ]
    assert summary(holes.find_in(turned(BLIND))) == [(4, 4, False, 1, 5, False)]
    sunk = holes.find_in(turned(SUNK))
    assert sorted((round(h["axis"][2]), h.get("countersunk", False)) for h in sunk) == [
        (-1, False),
        (1, True),
    ]
    assert max(h["at"][2] for h in sunk) == pytest.approx(4)


def test_a_tilted_part():
    mesh = turned(THROUGH)
    mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(45), (1, 0, 0)))
    found = holes.find_in(mesh)
    assert len(found) == 2 and {h["d"] for h in found} == {3.4}
    half = math.sqrt(0.5)
    assert sorted(h["axis"][2] for h in found) == pytest.approx([-half, half], abs=1e-3)


@pytest.mark.parametrize(
    "mesh",
    [
        turned([(0, 0), (4, 0), (4, 9), (0, 9)]),  # a pin: its wall faces out
        turned([(2, 0), (8, 0), (8, 4), (2, 4), (2, 0)], sections=6),  # a nut pocket
        trimesh.creation.box((10, 10, 10)),
        trimesh.creation.icosphere(subdivisions=2, radius=5),
        turned([(40, 0), (50, 0), (50, 4), (40, 4), (40, 0)], sections=96),  # too wide
    ],
    ids=["pin", "hexagon", "box", "ball", "wide"],
)
def test_what_is_no_hole(mesh):
    assert holes.find_in(mesh) == []


def test_broken_and_hostile_meshes():
    assert holes.find(np.zeros((0, 3)), np.zeros((0, 3))) == []
    mesh = turned(THROUGH)
    vertices = np.vstack([mesh.vertices, [[np.nan, 0, 0], [np.inf, 1, 1], [1e300, 0, 0]]])
    n = len(mesh.vertices)
    faces = np.vstack([mesh.faces, [[n, n + 1, n + 2], [0, 0, 1], [-1, 5, 10**9]], mesh.faces])
    assert len(holes.find(vertices, faces)) == 2
    rng = np.random.default_rng(1)
    soup = rng.uniform(-20, 20, (3000, 3))
    assert holes.find(soup, rng.integers(0, 3000, (6000, 3))) == []
    with pytest.raises(holes.TooLarge):
        holes.find(vertices, np.zeros((holes.MAX_FACES + 1, 3), dtype=int))
    late = holes.find_in(turned(THROUGH), deadline=time.monotonic() - 1)
    assert late.incomplete and not late
    assert not holes.find_in(turned(THROUGH)).incomplete


def test_the_number_of_holes_is_bounded(monkeypatch):
    monkeypatch.setattr(holes, "MAX_HOLES", 3)
    plates = [turned(THROUGH).apply_translation((20 * i, 0, 0)) for i in range(4)]
    assert len(holes.find_in(trimesh.util.concatenate(plates))) == 3


@pytest.mark.parametrize("suffix", ["step", "stl"])
@pytest.mark.parametrize(
    ("r", "wide"), [(1.1, 2.2), (1.7, 3.2), (2.2, 4.4), (2.7, 5.6), (3.3, 6.7)]
)
def test_the_mouth_of_a_countersink_of_several_rings(tmp_path, r, wide, suffix):
    up = gp_Dir(0, 0, 1)
    solid = BRepPrimAPI_MakeBox(gp_Pnt(-10, -10, 0), 20, 20, 8).Shape()
    for tool in (
        BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, -1), up), r, 10),
        BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(0, 0, 8 - (wide - r)), up), r, wide, wide - r),
    ):
        solid = BRepAlgoAPI_Cut(solid, tool.Shape()).Shape()
    path = cad_parts.export(solid, tmp_path / f"p.{suffix}", np.eye(3).tolist(), [0, 0, 0])
    if suffix == "step":
        convert.convert_to_glb_file(path, BlobFormat.STEP, tmp_path / "p.glb")
        mesh = trimesh.load(tmp_path / "p.glb", force="mesh")
        mesh.apply_transform(convert._Y_UP_TO_Z_UP)
    else:
        mesh = trimesh.load(path)
    (mouth,) = [h for h in holes.find_in(mesh) if h.get("countersunk")]
    assert mouth["at"][2] == pytest.approx(8, abs=0.05)
    assert mouth["depth"] == pytest.approx(8, abs=0.05) and mouth["through"]


BOX = (20, 20, 20)


def drilled(*tools: trimesh.Trimesh) -> trimesh.Trimesh:
    box = trimesh.creation.box(BOX)
    return trimesh.boolean.difference([box, *tools], engine="manifold")


def along(mesh: trimesh.Trimesh, axis) -> trimesh.Trimesh:
    return mesh.apply_transform(trimesh.geometry.align_vectors((0, 0, 1), axis))


def through_ends(found) -> list[tuple]:
    return sorted(
        (h["d"], h["depth"], h["through"], tuple(round(v) for v in h["at"])) for h in found
    )


@pytest.mark.parametrize("sections", [30, 32, 64])
def test_holes_of_one_size_that_cross(sections):
    tools = [
        along(trimesh.creation.cylinder(2, 30, sections=sections), a)
        for a in ((0, 0, 1), (1, 0, 0))
    ]
    assert through_ends(holes.find_in(drilled(*tools))) == [
        (4, 20, True, at) for at in ((-10, 0, 0), (0, 0, -10), (0, 0, 10), (10, 0, 0))
    ]


def outline(points, axis=(0, 1, 0)) -> trimesh.Trimesh:
    prism = trimesh.creation.extrude_polygon(Polygon(points), 30).apply_translation((0, 0, -15))
    return along(prism, axis)


def arc(radius, start, stop, count) -> list[tuple]:
    return [
        (radius * math.cos(a), radius * math.sin(a))
        for a in np.linspace(math.radians(start), math.radians(stop), count)
    ]


@pytest.mark.parametrize("sections", [16, 28])
@pytest.mark.parametrize("flat", [None, 2.0], ids=["point", "flat"])
def test_a_teardrop(sections, flat):
    points = arc(2, 135, 405, sections)
    if flat is None:
        points.append((0, 2 * math.sqrt(2)))
    else:
        x = 2 * math.sqrt(2) - flat
        points += [(x, flat), (-x, flat)]
    found = holes.find_in(drilled(outline(points)))
    assert through_ends(found) == [(4, 20, True, (0, -10, 0)), (4, 20, True, (0, 10, 0))]


@pytest.mark.parametrize(
    "tool",
    [
        outline(arc(2, -50, 230, 24)),  # a shaft's flat: the flat cuts into the circle
        outline(arc(2, -90, 90, 16) + [(x - 3, y) for x, y in arc(2, 90, 270, 16)]),  # a slot
    ],
    ids=["d", "slot"],
)
def test_what_is_no_teardrop(tool):
    assert holes.find_in(drilled(tool)) == []


def test_two_plates_in_line_are_two_holes():
    plates = [turned(THROUGH), turned(THROUGH).apply_translation((0, 0, 7))]
    found = holes.find_in(trimesh.util.concatenate(plates))
    assert [h["depth"] for h in found] == [4] * 4
