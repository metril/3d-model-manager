"""Hole finding on small made meshes, and on meshes that try to break it."""

from __future__ import annotations

import math
import time

import numpy as np
import pytest
import trimesh

from app.pipeline import holes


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
