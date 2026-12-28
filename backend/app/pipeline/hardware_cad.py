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


def size_differs(
    vertices: np.ndarray, shape: dict | None, pose: dict, known: dict | None = None
) -> bool:
    """More than 10 % off the entry's size in some direction. ``known``: where the
    drawn shape is a guess, the sizes that are not: of the posed file its
    ``height``, its ``above`` and
    ``depth`` below the seat and the ``shaft``'s diameter there."""
    if shape is None:
        return False
    if known is None:
        want = np.sort(hardware_mesh.build(shape).extents)
        have = np.sort(np.ptp(vertices, axis=0)) * (INCH if pose["unit"] == "inch" else 1.0)
    else:
        placed = posed(vertices, pose)
        z = placed[:, 2]
        measured = {
            "height": lambda: np.ptp(z),
            "above": lambda: z.max(),
            "depth": lambda: -z.min(),
            "shaft": lambda: _across(placed[z < 0.2 * z.min()]),
        }
        want = np.array(list(known.values()), dtype=float)
        have = np.array([measured[name]() for name in known], dtype=float)
    return bool((np.abs(have - want) > 0.1 * np.maximum(want, 1e-6)).any())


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


def _narrow(points: np.ndarray) -> int:
    """1 when the lower end is the narrower one, -1 the upper, 0 when alike."""
    profile = _profile(points, points[:, 2].min(), points[:, 2].max())
    for low, high in ((profile[0], profile[-1]), (profile[:6].mean(), profile[-6:].mean())):
        if abs(low - high) > 0.03 * profile.max():
            return 1 if low < high else -1
    return 0


def fit(mesh: trimesh.Trimesh, shape: dict | None, fmt: BlobFormat, known=None) -> dict:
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
    tree = cKDTree(goal)
    found = []  # (score, box error, unit, turn, seat, placed samples)
    for unit, scale in (("mm", 1.0), ("inch", INCH)):
        if unit == "inch" and fmt not in _UNITLESS:
            continue
        for turn in _turns():
            solid = corners * scale @ turn.T
            seat = centre - (solid.min(axis=0) + solid.max(axis=0)) / 2
            solid = solid + seat
            seat[2] += (shift := _seated(solid, mesh.faces, low[2], high[2]))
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

    # A drawn lead end goes in: it chooses between two ends otherwise alike.
    lead = _narrow(np.vstack([goal, target.vertices]))
    told, unknown = False, False
    if lead:
        near = [f for f in found if flipped(f) and f[0] - best[0] < 0.05]
        ends = _narrow(best[5])
        if near and ends == -lead:
            best, told = min(near, key=lambda f: f[0]), True
        elif near and ends == lead:
            told = True
        elif near:
            unknown = apart(min(near, key=lambda f: f[0])) > 0.01
    score, box, unit, turn, seat, placed = best

    def other(f) -> bool:
        """A different pose, not one that puts the piece the same way."""
        if told and flipped(f):
            return False
        return f[2] != unit or apart(f) > 0.03

    # nearest first: the dense tree is asked only about close scores
    alike = unknown or any(other(f) for f in found if f[0] - score < 0.02)
    out = {
        "unit": unit,
        "rotation": [round(float(v), 7) + 0.0 for v in Rotation.from_matrix(turn).as_quat()],
        "seat": [round(float(v), 4) + 0.0 for v in seat],
        "sure": bool(box <= 0.15 and not alike),
    }
    out["size_differs"] = size_differs(corners, shape, out, known)
    return out
