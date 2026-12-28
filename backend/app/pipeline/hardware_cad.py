"""A catalogue item's own CAD file: kept by blob, converted to a small mesh in
the file's coordinates, and posed in the frame of ``services.hardware_shapes``
(seat at 0, z out of the hole): ``p_frame = R(rotation) (unit * p_file) + seat``."""

from __future__ import annotations

import itertools
import tempfile
from pathlib import Path

import numpy as np
import trimesh
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

from app.config import Settings
from app.models.enums import BlobFormat
from app.pipeline import convert, hardware_mesh, sandbox

VERSION = 1
MAX_FACES = 5_000  # a guide shows hundreds of copies
INCH = 25.4
FORMATS = (BlobFormat.STL, BlobFormat.THREEMF, BlobFormat.OBJ, BlobFormat.STEP, BlobFormat.IGES)
_UNITLESS = (BlobFormat.STL, BlobFormat.OBJ)
_SAMPLES = 1500
_BINS = 24
_SAME = 0.05  # this far apart, on average, of the largest size: the same pose


# -- where ----------------------------------------------------------------


def folder(settings: Settings, blob_hash: str) -> Path:
    return settings.data_dir / "hardware" / blob_hash[:2]


def files(settings: Settings, blob_hash: str) -> list[Path]:
    """Everything kept for a blob; gone with its row."""
    d = folder(settings, blob_hash)
    return list(d.glob(f"{blob_hash}.*")) if d.is_dir() else []


def source_path(settings: Settings, blob_hash: str, fmt: str) -> Path:
    """The same whatever ``fmt``: a blob's format can be learnt later, and the
    readers take it from the file's name."""
    return folder(settings, blob_hash) / f"{blob_hash}.file"


def mesh_path(settings: Settings, blob_hash: str) -> Path:
    return folder(settings, blob_hash) / f"{blob_hash}.v{VERSION}.mesh.glb"


# -- the mesh -------------------------------------------------------------


def reduce(mesh: trimesh.Trimesh, limit: int = MAX_FACES) -> trimesh.Trimesh:
    """Vertices merged on a grid, coarser until few enough faces."""
    vertices = np.asarray(mesh.vertices, dtype=float)
    faces = np.asarray(mesh.faces)
    low, size = vertices.min(axis=0), float(np.ptp(vertices, axis=0).max())
    cells = 400
    out_v, out_f = vertices, faces
    while len(out_f) > limit and cells > 2:
        keys = np.floor((vertices - low) / (size / cells)).astype(np.int64)
        _, label = np.unique(keys, axis=0, return_inverse=True)
        label = label.reshape(-1)
        count = np.bincount(label)
        out_v = np.stack(
            [np.bincount(label, weights=vertices[:, i]) / count for i in range(3)], axis=1
        )
        out_f = label[faces]
        a, b, c = out_f.T
        out_f = out_f[(a != b) & (b != c) & (c != a)]
        _, first = np.unique(np.sort(out_f, axis=1), axis=0, return_index=True)
        out_f = out_f[np.sort(first)]
        cells = int(cells * 0.75)
    if not len(out_f) or len(out_f) > limit:
        raise ValueError("the mesh could not be made small enough")
    out = trimesh.Trimesh(out_v, out_f, process=False)
    out.remove_unreferenced_vertices()
    return out


@sandbox.bounded
def convert_file(src: Path, fmt: BlobFormat) -> trimesh.Trimesh:
    """The library's converter, then back to the file's own axes."""
    with tempfile.TemporaryDirectory(prefix="tdmm-cad-") as tmp:
        glb = Path(tmp) / "out.glb"
        convert.convert_to_glb_file(src, fmt, glb)
        mesh = trimesh.load(glb, force="mesh")
    if not len(mesh.faces):
        raise ValueError("no geometry found")
    mesh.apply_transform(convert._Y_UP_TO_Z_UP)
    if not np.isfinite(mesh.vertices).all() or not np.ptp(mesh.vertices, axis=0).max() > 0:
        raise ValueError("the geometry has no size")
    return reduce(trimesh.Trimesh(mesh.vertices, mesh.faces))


# -- the pose -------------------------------------------------------------


def _turns() -> list[np.ndarray]:
    """The 24 right-angled turns."""
    out = []
    for order in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            m = np.zeros((3, 3))
            m[range(3), order] = signs
            if np.linalg.det(m) > 0:
                out.append(m)
    return out


def posed(vertices: np.ndarray, pose: dict) -> np.ndarray:
    scale = INCH if pose["unit"] == "inch" else 1.0
    turn = Rotation.from_quat(pose["rotation"]).as_matrix()
    return np.asarray(vertices) * scale @ turn.T + np.asarray(pose["seat"])


def posed_length(pose: dict) -> float:
    """z extent of the posed bounding box of a converted file."""
    return float(np.ptp(posed(trimesh.bounds.corners(pose["box"]), pose)[:, 2]))


def _sample(mesh: trimesh.Trimesh) -> np.ndarray:
    points, _ = trimesh.sample.sample_surface(mesh, _SAMPLES, seed=0)
    return np.asarray(points)


def _profile(points: np.ndarray, low: float, high: float) -> np.ndarray:
    """The largest distance from the axis in slices along z."""
    centre = (points[:, :2].min(axis=0) + points[:, :2].max(axis=0)) / 2
    radius = np.linalg.norm(points[:, :2] - centre, axis=1)
    slot = np.clip((points[:, 2] - low) / max(high - low, 1e-9) * _BINS, 0, _BINS - 1)
    out = np.zeros(_BINS)
    np.maximum.at(out, slot.astype(int), radius)
    return out


def _across(points: np.ndarray) -> float:
    """The diameter about the points' own middle."""
    if not len(points):
        return 0.0
    centre = (points[:, :2].min(axis=0) + points[:, :2].max(axis=0)) / 2
    return float(2 * np.linalg.norm(points[:, :2] - centre, axis=1).max())


def _bore(points: np.ndarray) -> float:
    centre = (points[:, :2].min(axis=0) + points[:, :2].max(axis=0)) / 2
    return float(2 * np.linalg.norm(points[:, :2] - centre, axis=1).min())


def _outward(mesh: trimesh.Trimesh) -> np.ndarray:
    """The faces, turned round where the file has its mesh inside out."""
    a, b, c = np.moveaxis(mesh.triangles - mesh.vertices.mean(axis=0), 1, 0)
    inside_out = np.einsum("ij,ij->", a, np.cross(b, c)) < 0  # six times the volume
    return mesh.faces[:, ::-1] if inside_out else mesh.faces


def size_differs(
    mesh: trimesh.Trimesh, shape: dict | None, pose: dict, hints: dict | None = None
) -> bool:
    """A size of the file that does not fit the entry's. Where the drawn shape is
    a guess, ``hints["sizes"]`` has what is stated, as ``{what: (low, high,
    reach)}``; else the file is to be within 10 % of the shape in each direction.
    Measured on the file alone, so not by where its pose puts the seat."""
    if shape is None:
        return False
    scale = INCH if pose["unit"] == "inch" else 1.0
    sizes = (hints or {}).get("sizes")
    if sizes is None:
        want = np.sort(hardware_mesh.build(shape).extents)
        have = np.sort(np.ptp(mesh.vertices, axis=0)) * scale
        return bool((np.abs(have - want) > 0.1 * np.maximum(want, 1e-6)).any())
    if not sizes:
        return False
    turn = Rotation.from_quat(pose["rotation"]).as_matrix()
    solid = np.asarray(mesh.vertices) * scale @ turn.T
    low, high = hardware_mesh.build(shape).bounds[:, 2]
    solid[:, 2] += _seated(solid, _outward(mesh), low, high)
    shift = solid[0] - np.asarray(mesh.vertices[0]) * scale @ turn.T
    points = np.vstack([_sample(mesh) * scale @ turn.T + shift, solid])
    z, bottom = points[:, 2], solid[:, 2].min()

    def measure(what: str, reach) -> float:
        if what == "height":
            return float(np.ptp(solid[:, 2]))
        if what == "above":
            return float(solid[:, 2].max())
        if what == "depth":
            return float(-bottom)
        if what == "bore":
            return _bore(points)
        if what == "shoulder":  # its middle, ``reach`` long, under the seat
            return _across(points[(z < -0.2 * reach) & (z > -0.8 * reach)])
        return _across(points[z < bottom + reach])  # the shaft, from its end

    return any(
        not low_ <= measure(what, reach) <= high_ for what, (low_, high_, reach) in sizes.items()
    )


def _shoulder(solid: np.ndarray, faces: np.ndarray) -> float | None:
    """The height of the largest flat face looking down, above the lower end:
    the underside of a head, or of a standoff's body over its stud."""
    a, b, c = (solid[faces[:, i]] for i in range(3))
    normal = np.cross(b - a, c - a)
    area = np.linalg.norm(normal, axis=1)
    z = (a[:, 2] + b[:, 2] + c[:, 2]) / 3
    low, height = solid[:, 2].min(), np.ptp(solid[:, 2])
    down = (normal[:, 2] < -0.99 * area) & (z > low + 0.02 * height) & (area > 0)
    if not down.any():
        return None
    _, label = np.unique(np.round(z[down] / (0.005 * height)), return_inverse=True)
    most = label.reshape(-1) == np.bincount(label.reshape(-1), area[down]).argmax()
    return float(np.average(z[down][most], weights=area[down][most]))


def _seated(solid: np.ndarray, faces: np.ndarray, low: float, high: float) -> float:
    """How far to move the file along z so that its seat face is on the seat. The
    drawn shape says which face that is, whatever the file's own height."""
    if low > -1e-6:  # all above: stands on it
        return low - float(solid[:, 2].min())
    if high > 1e-6 and (shoulder := _shoulder(solid, faces)) is not None:
        return -shoulder
    return high - float(solid[:, 2].max())  # all below, or no face to go by


def _end(points: np.ndarray, kind: str) -> int:
    """1 when the ends are the right way round, -1 the other way, 0 when they do
    not say. ``lead``: the narrower end is below. ``drive``: the end with the
    deeper recess is above."""
    z = points[:, 2]
    low, high = z.min(), z.max()
    centre = (points[:, :2].min(axis=0) + points[:, :2].max(axis=0)) / 2
    radius = np.linalg.norm(points[:, :2] - centre, axis=1)
    if kind == "lead":
        slab = 0.02 * (high - low)
        below, above = radius[z <= low + slab].max(), radius[z >= high - slab].max()
        more, limit = above - below, 0.01
    else:
        axis = z[radius < 0.15 * radius.max()]
        if not len(axis):
            return 0
        more, limit = (high - axis.max()) - (axis.min() - low), 0.05
    return 0 if abs(more) <= limit * radius.max() else (1 if more > 0 else -1)


def fit(mesh: trimesh.Trimesh, shape: dict | None, fmt: BlobFormat, hints=None) -> dict:
    """``{unit, rotation, seat, sure, size_differs}``. Without a shape to
    compare with, the file stands as it is, on its seat."""
    if shape is None:
        low, high = mesh.bounds
        seat = [-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]]
        seat = [round(float(v), 4) + 0.0 for v in seat]
        out = {"unit": "mm", "rotation": [0.0, 0.0, 0.0, 1.0], "seat": seat}
        return out | {"sure": False, "size_differs": False}
    target = hardware_mesh.build(shape)
    goal = _sample(target)
    low, high = target.bounds
    want = high - low
    centre = (low + high) / 2
    profile = _profile(np.vstack([goal, target.vertices]), low[2], high[2])
    points = _sample(mesh)
    corners = np.asarray(mesh.vertices)
    faces = _outward(mesh)
    tree = cKDTree(goal)
    found = []  # (score, box error, unit, turn, seat, placed samples)
    for unit, scale in (("mm", 1.0), ("inch", INCH)):
        if unit == "inch" and fmt not in _UNITLESS:
            continue
        for turn in _turns():
            solid = corners * scale @ turn.T
            seat = centre - (solid.min(axis=0) + solid.max(axis=0)) / 2
            solid = solid + seat
            seat[2] += (shift := _seated(solid, faces, low[2], high[2]))
            solid[:, 2] += shift
            placed = points * scale @ turn.T + seat
            box = float((np.abs(np.ptp(solid, axis=0) - want) / want).max())
            seen = _profile(np.vstack([placed, solid]), low[2], high[2])
            width = np.abs(seen - profile).mean() / want[:2].max()
            near = float(tree.query(placed)[0].mean()) / want.max()
            score = min(box, 3.0) + float(width) + near
            found.append((score, box, unit, turn, seat, placed))
    best = min(found, key=lambda f: f[0])
    # denser than the samples, so that the same pose reads as the same
    dense = np.asarray(trimesh.sample.sample_surface(mesh, 8 * _SAMPLES, seed=1)[0])

    def apart(f) -> float:
        """How far ``f`` puts the piece from where ``best`` does."""
        scale = INCH if best[2] == "inch" else 1.0
        own = cKDTree(dense * scale @ best[3].T + best[4])
        return float(own.query(f[5])[0].mean()) / want.max()

    def flipped(f) -> bool:
        return f[2] == best[2] and float(f[3][2] @ best[3][2]) < -0.5

    # the ends of some parts say which way up, where the drawn shape barely does
    kind = (hints or {}).get("end")
    flips = [f for f in found if flipped(f)]
    way = 0
    if kind and flips:
        way = _end(dense @ best[3].T, kind)
        if way == -1:
            best = min(flips, key=lambda f: f[0])
            flips = [f for f in found if flipped(f)]
    score, box, unit, turn, seat, placed = best

    # either way up is the same: then a size off says nothing against the pose
    same = not way and kind != "lead" and any(apart(f) <= _SAME for f in flips)

    def other(f) -> bool:
        """A different pose, not one that puts the piece the same way."""
        if way and flipped(f):
            return False
        return f[2] != unit or apart(f) > _SAME

    # nearest first: the dense tree is asked only about close scores
    alike = (kind == "lead" and not way) or any(other(f) for f in found if f[0] - score < 0.02)
    out = {
        "unit": unit,
        "rotation": [round(float(v), 7) + 0.0 for v in Rotation.from_matrix(turn).as_quat()],
        "seat": [round(float(v), 4) + 0.0 for v in seat],
        "sure": bool((box <= 0.15 or same) and not alike),
    }
    out["size_differs"] = size_differs(mesh, shape, out, hints)
    return out
