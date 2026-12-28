"""Meshes of bought parts from their ``Shape`` (``services.hardware_shapes``),
the same forms the web viewer builds, and where a piece sits."""

from __future__ import annotations

import math

import numpy as np
import trimesh

VERSION = 1  # of the meshes; part of a picture's key
_POLY_STEPS = 24  # around a hexagon or square that has a round hole: corners included


def _turned(profile: list, sides: int, round_: float | None) -> trimesh.Trimesh:
    """The outline turned about z. ``sides`` 6 has corners at 0 degrees, 4 at
    45 (flats along x and y); points up to ``round_`` stay circular."""
    steps = sides if sides == 32 or round_ is None else _POLY_STEPS
    start = math.pi / 4 if sides == 4 else 0.0
    angles = start + np.arange(steps) * (2 * math.pi / steps)
    scale = np.ones(steps)
    if sides != 32 and steps != sides:
        sector = 2 * math.pi / sides
        scale = math.cos(sector / 2) / np.cos(np.mod(angles - start, sector) - sector / 2)
    points = np.asarray(profile, dtype=float)
    n = len(points)
    radii = np.repeat(points[:, :1], steps, axis=1)
    if round_ is None:
        radii = radii * scale
    else:
        radii = np.where(points[:, :1] > round_ + 1e-6, radii * scale, radii)
    vertices = np.stack(
        [radii * np.cos(angles), radii * np.sin(angles), np.repeat(points[:, 1:], steps, axis=1)],
        axis=2,
    ).reshape(-1, 3)
    i = np.arange(n)[:, None]
    j = np.arange(steps)[None, :]
    a, b = i * steps + j, i * steps + (j + 1) % steps
    c, d = (i + 1) % n * steps + (j + 1) % steps, (i + 1) % n * steps + j
    faces = np.concatenate(
        [np.stack([a, b, c], axis=2).reshape(-1, 3), np.stack([a, c, d], axis=2).reshape(-1, 3)]
    )
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    mesh.merge_vertices()  # the points on the axis are one
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.remove_unreferenced_vertices()
    return mesh


def build(shape: dict) -> trimesh.Trimesh:
    """``shape``: a dumped ``Shape``. In its own frame, mm."""
    pieces = []
    for solid in shape["solids"]:
        if solid["kind"] == "box":
            box = trimesh.creation.box(solid["size"])
            box.apply_translation((0, 0, solid["z"]))
            pieces.append(box)
        else:
            pieces.append(_turned(solid["profile"], solid["sides"], solid.get("round")))
    return trimesh.util.concatenate(pieces)


def frame(axis, turn: float = 0.0) -> np.ndarray:
    """Turns +z onto ``axis`` by the shortest arc (opposite: half a turn about
    y), after ``turn`` degrees about z. The web viewer does the same."""
    x, y, z = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    # quaternion w, x, y, z
    q = (0.0, 0.0, 1.0, 0.0) if z < -1 + 1e-9 else (1.0 + z, -y, x, 0.0)
    out = trimesh.transformations.quaternion_matrix(q)
    if turn:
        out = out @ trimesh.transformations.rotation_matrix(math.radians(turn), (0, 0, 1))
    return out
