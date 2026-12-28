"""Round holes of a triangle mesh: the inside walls of cylinders.

A wall of a hole along ``a`` is a connected patch of faces whose normals are
across ``a``, however it is triangulated (an exact export, or a remeshed one
with slivers). So for each likely axis (x, y, z and the directions of the
largest flat areas) the faces across it are split into patches, and a patch
that fits a circle, faces inwards and goes (almost) all the way round is a
hole. What borders each end says whether it is open: a face leading further in
is a floor or a shoulder, one leading out is the mouth, and a cone there is a
countersink.

The mesh comes from an upload: faces, holes and time are bounded."""

from __future__ import annotations

import math
import time

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

VERSION = 1
MAX_FACES = 1_500_000
MAX_HOLES = 2000
MIN_D, MAX_D = 1.0, 60.0
_MIN_DEPTH = 0.4
_MAX_COORD = 1e6
_MAX_GAP = math.radians(60)  # a hole goes at least 300 degrees around
_MIN_FACES = 7
_ACROSS = 0.2  # a wall face's normal along the axis, at most
_TYPICAL = 0.08  # and half of the wall's area no more than this
# Between neighbours of one wall: coarse cylinders first, then stricter, to cut
# a wall off what it runs into smoothly. A hexagon (60) is not one.
_SHARP = tuple(math.radians(a) for a in (55, 30, 12))
_AXES = 12  # directions of flat areas tried besides x, y, z


class TooLarge(ValueError):
    pass


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-30)


def _components(count: int, pairs: np.ndarray) -> np.ndarray:
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(count, count))
    return connected_components(graph, directed=False)[1]


def _groups(labels: np.ndarray) -> list[np.ndarray]:
    order = np.argsort(labels, kind="stable")
    cuts = np.flatnonzero(np.diff(labels[order])) + 1
    return np.split(order, cuts)


class _Mesh:
    def __init__(self, vertices: np.ndarray, faces: np.ndarray) -> None:
        vertices = np.asarray(vertices, dtype=np.float64)
        faces = np.asarray(faces, dtype=np.int64)
        if len(faces) > MAX_FACES:
            raise TooLarge(f"more than {MAX_FACES} triangles")
        good = np.isfinite(vertices).all(axis=1) & (np.abs(vertices) < _MAX_COORD).all(axis=1)
        faces = faces[((faces >= 0) & (faces < len(vertices))).all(axis=1)]
        faces = faces[good[faces].all(axis=1)]
        vertices = np.where(good[:, None], vertices, 0.0)
        # one vertex per place: files and colours repeat them
        rounded = np.round(vertices, 4)
        self.v, inverse = np.unique(rounded, axis=0, return_inverse=True)
        faces = inverse.reshape(-1)[faces]
        a, b, c = (self.v[faces[:, i]] for i in range(3))
        cross = np.cross(b - a, c - a)
        area = np.linalg.norm(cross, axis=1)
        keep = (
            (area > 1e-7)
            & (faces[:, 0] != faces[:, 1])
            & (faces[:, 1] != faces[:, 2])
            & (faces[:, 2] != faces[:, 0])
        )
        faces, cross, area = faces[keep], cross[keep], area[keep]
        # the same triangle twice (overlapping shells) is one
        _, first = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
        self.f, cross, self.area = faces[first], cross[first], area[first]
        self.n = cross / self.area[:, None]
        self.centre = self.v[self.f].mean(axis=1)
        self._edges()

    def _edges(self) -> None:
        """``pairs`` of faces sharing an edge, and its two vertices."""
        e = np.sort(self.f[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
        face = np.repeat(np.arange(len(self.f)), 3)
        key = e[:, 0] * len(self.v) + e[:, 1]
        order = np.argsort(key, kind="stable")
        key, e, face = key[order], e[order], face[order]
        same = np.flatnonzero(key[1:] == key[:-1])
        self.pairs = np.stack([face[same], face[same + 1]], axis=1)
        self.edge = e[same]
        cos = np.einsum("ij,ij->i", self.n[self.pairs[:, 0]], self.n[self.pairs[:, 1]])
        self.angle = np.arccos(np.clip(cos, -1, 1))


def _axes(mesh: _Mesh) -> list[np.ndarray]:
    """x, y, z and the directions of the largest flat areas."""
    normals = mesh.n.copy()
    lead = np.argmax(np.abs(normals) > 0.3, axis=1)
    normals *= np.sign(normals[np.arange(len(normals)), lead])[:, None]
    _, first, label = np.unique(
        np.round(normals * 200).astype(np.int64), axis=0, return_index=True, return_inverse=True
    )
    area = np.bincount(label.reshape(-1), weights=mesh.area)
    out = [np.eye(3)[i] for i in (2, 0, 1)]
    for i in np.argsort(area)[::-1]:
        if len(out) >= 3 + _AXES or area[i] < 0.002 * mesh.area.sum():
            break
        axis = normals[first[i]]
        if all(abs(axis @ other) < math.cos(math.radians(3)) for other in out):
            out.append(axis)
    return out


def _walls(mesh: _Mesh, axis: np.ndarray, sharp: float, free: np.ndarray):
    """Patches of at least ``_MIN_FACES`` faces across ``axis``, not yet used."""
    across = free & (np.abs(mesh.n @ axis) < _ACROSS)
    use = (mesh.angle < sharp) & across[mesh.pairs].all(axis=1)
    faces = np.flatnonzero(across)
    if len(faces) < _MIN_FACES:
        return
    index = np.cumsum(across) - 1
    labels = _components(len(faces), index[mesh.pairs[use]])
    sizes = np.bincount(labels)
    # All the way round, a wall's normals nearly cancel (0.19 at 300 degrees):
    # flat patches, by far the most, are dropped here for all of them at once.
    area = mesh.area[faces]
    total = np.bincount(labels, weights=area)
    normal = [np.bincount(labels, weights=area * mesh.n[faces, i]) for i in range(3)]
    likely = (sizes >= _MIN_FACES) & (np.linalg.norm(normal, axis=0) < 0.35 * total)
    if not likely.any():
        return
    wanted = np.flatnonzero(likely[labels])
    for group in _groups(labels[wanted]):
        yield faces[wanted[group]]


def _circle(points: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Least squares ``(centre, radius, worst miss)``."""
    mean = points.mean(axis=0)
    p = points - mean
    a = np.c_[2 * p, np.ones(len(p))]
    x, *_ = np.linalg.lstsq(a, (p**2).sum(axis=1), rcond=None)
    centre = x[:2]
    radius = math.sqrt(max(x[2] + centre @ centre, 0))
    miss = np.abs(np.linalg.norm(p - centre, axis=1) - radius).max()
    return centre + mean, radius, float(miss)


def _fit(mesh: _Mesh, faces: np.ndarray, axis: np.ndarray) -> dict | None:
    """The patch as a hole: axis, centre line, radius and extent, or ``None``."""
    normals, area = mesh.n[faces], mesh.area[faces]
    # the patch's own axis, which the likely one only approximates
    values, vectors = np.linalg.eigh((normals * area[:, None]).T @ normals)
    if values[1] > 1e-12:
        own = vectors[:, 0]
        if abs(own @ axis) > math.cos(math.radians(3)):
            axis = own * np.sign(own @ axis)
    lean = np.abs(normals @ axis)
    order = np.argsort(lean)
    middle = lean[order][np.searchsorted(np.cumsum(area[order]), area.sum() / 2)]
    if middle > _TYPICAL:  # a ball or a ring, not a tube
        return None
    verts = np.unique(mesh.f[faces])
    points = mesh.v[verts]
    u = _unit(np.cross(axis, (1.0, 0, 0) if abs(axis[0]) < 0.9 else (0, 1.0, 0)))
    w = np.cross(axis, u)
    flat = np.stack([points @ u, points @ w], axis=1)
    centre, radius, miss = _circle(flat)
    if not MIN_D / 2 <= radius <= MAX_D / 2 or miss > max(0.05, 0.02 * radius):
        return None
    rel = flat - centre
    angles = np.sort(np.arctan2(rel[:, 1], rel[:, 0]))
    gaps = np.diff(np.append(angles, angles[0] + 2 * math.pi))
    if gaps.max() > _MAX_GAP:
        return None
    line = centre[0] * u + centre[1] * w  # the axis' point at height 0
    out = line + np.outer(mesh.centre[faces] @ axis, axis) - mesh.centre[faces]
    inward = np.einsum("ij,ij->i", normals, out) > 0
    if area[inward].sum() < 0.98 * area.sum():
        return None
    height = points @ axis
    low, high = float(height.min()), float(height.max())
    if high - low < _MIN_DEPTH:
        return None
    return {"axis": axis, "line": line, "r": radius, "low": low, "high": high, "verts": verts}


def _end(mesh: _Mesh, order, faces_at, mine: np.ndarray, hole: dict, sign: int):
    """``(open, countersunk, height of the mouth)`` of the end towards ``sign``."""
    axis = hole["axis"]
    level = hole["high"] if sign > 0 else hole["low"]
    verts = hole["verts"]
    rim = verts[np.abs(mesh.v[verts] @ axis - level) < 0.05]
    near = np.unique(np.concatenate([order[faces_at[v] : faces_at[v + 1]] for v in rim]))
    near = near[~np.isin(near, mine)]
    if not len(near):
        return True, False, level
    rel = mesh.centre[near] - hole["line"]
    radial = np.linalg.norm(rel - np.outer(rel @ axis, axis), axis=1)
    lean = np.abs(mesh.n[near] @ axis)
    # a face wholly on the circle beside the wall is more wall
    side = lean < 0.2
    outward = radial > hole["r"] * 1.001
    weight = mesh.area[near] * ~side
    if not weight.sum():
        return True, False, level
    open_ = weight[outward].sum() >= 0.5 * weight.sum()
    cone = near[outward & (lean > 0.3) & (lean < 0.95)]
    if not open_ or not len(cone):
        return bool(open_), False, level
    # a countersink or lead-in: the mouth is where it meets the surface
    points = mesh.v[np.unique(mesh.f[cone])] - hole["line"]
    heights = points @ axis
    radii = np.linalg.norm(points - np.outer(heights, axis), axis=1)
    mouth = float((heights * sign).max())
    wide = radii[heights * sign > mouth - 0.05].max()
    if not 1.05 * hole["r"] < wide < 3.5 * hole["r"] or mouth - level * sign > 2 * hole["r"]:
        return True, False, level
    return True, True, mouth * sign


class Holes(list):
    """``incomplete``: the search stopped before the end of the mesh."""

    incomplete = False


def find(vertices, faces, deadline: float | None = None) -> Holes:
    """``{at, axis, d, depth, through, countersunk?}`` in the mesh's frame.
    ``deadline``: ``time.monotonic`` by which to stop with what was found."""
    mesh = _Mesh(vertices, faces)
    if not len(mesh.f):
        return Holes()
    order = np.argsort(mesh.f.reshape(-1), kind="stable")
    faces_at = np.searchsorted(mesh.f.reshape(-1)[order], np.arange(len(mesh.v) + 1))
    order = order // 3
    found = Holes()
    seen: set[tuple] = set()
    free = np.ones(len(mesh.f), dtype=bool)

    def take(mine: np.ndarray, hole: dict) -> None:
        axis = hole["axis"]
        lead = int(np.argmax(np.abs(axis) > 0.3))
        upright = axis * np.sign(axis[lead])
        key = tuple(np.round(np.r_[hole["line"], upright, hole["r"]], 1))
        span = sorted((hole["low"] * np.sign(axis[lead]), hole["high"] * np.sign(axis[lead])))
        if (*key, *np.round(span, 1)) in seen:
            return
        seen.add((*key, *np.round(span, 1)))
        ends = {s: _end(mesh, order, faces_at, mine, hole, s) for s in (1, -1)}
        through = ends[1][0] and ends[-1][0]
        depth = ends[1][2] - ends[-1][2]
        for sign, (open_, sunk, level) in ends.items():
            if not open_:
                continue
            at = hole["line"] + level * axis
            entry = {
                "at": [round(float(x), 3) + 0.0 for x in at],
                "axis": [round(float(x), 4) + 0.0 for x in sign * axis],
                "d": round(2 * hole["r"], 2),
                "depth": round(float(depth), 2),
                "through": bool(through),
            }
            if sunk:
                entry["countersunk"] = True
            found.append(entry)

    axes = _axes(mesh)
    for sharp in _SHARP:
        for likely in axes:
            for mine in _walls(mesh, likely, sharp, free):
                late = deadline is not None and time.monotonic() > deadline
                if late or len(found) >= MAX_HOLES:
                    found.incomplete = True
                    del found[MAX_HOLES:]
                    return found
                if (hole := _fit(mesh, mine, likely)) is not None:
                    take(mine, hole)
                    free[mine] = False
    if len(found) > MAX_HOLES:
        found.incomplete = True
        del found[MAX_HOLES:]
    return found


def find_in(mesh: trimesh.Trimesh, deadline: float | None = None) -> Holes:
    return find(mesh.vertices, mesh.faces, deadline)
