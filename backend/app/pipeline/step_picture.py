"""The drawing side of guide step pictures: colours, the camera and the arrows.
The camera is computed here, not by f3d, so that arrows can be projected onto
the finished picture and always stay visible."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw

VIEW_ANGLE = 30.0  # degrees, of a fitted picture; the picture is square
# Of a picture with a given distance: the 3D view's own, for which it was set.
GIVEN_VIEW_ANGLE = 75.0
LIGHT_INTENSITY = 1.7  # f3d's own light leaves the highlight brown
_MARGIN = 1.15  # what is fitted fills up to 87% of the frame
_NEW = (1.0, 0.33, 0.02, 1.0)  # linear RGB
_FITTED = (0.33, 0.34, 0.36, 1.0)
_METAL = (0.11, 0.115, 0.13, 1.0)  # fitted hardware: apart from fitted parts
_ARROW = (40, 170, 255)
_OUTLINE = (10, 20, 35)
_SS = 3  # supersampling of the arrows


@dataclass
class Pose:
    position: tuple[float, ...]
    focal_point: tuple[float, ...]
    view_up: tuple[float, ...]
    view_angle: float = VIEW_ANGLE


def painted(mesh: trimesh.Trimesh, new: bool, hardware: bool = False) -> trimesh.Trimesh:
    """A copy in one flat colour, whatever the file's own colours."""
    out = mesh.copy()
    out.visual = trimesh.visual.TextureVisuals(
        material=trimesh.visual.material.PBRMaterial(
            baseColorFactor=_NEW if new else (_METAL if hardware else _FITTED),
            metallicFactor=0.0,
            roughnessFactor=0.6,
        )
    )
    return out


def _unit(v) -> np.ndarray:
    return np.asarray(v, dtype=float) / np.linalg.norm(v)


def _basis(direction, up) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(right, up, towards the camera)``. Y is up; a view along ``up`` takes
    another one (looking down, the front stays at the bottom)."""
    back = _unit(direction)
    for candidate in (up, (0, 1, 0), (0, 0, -1)):
        if candidate is not None:
            right = np.cross(candidate, back)
            if np.linalg.norm(right) > 1e-6:
                right = _unit(right)
                return right, np.cross(back, right), back
    raise AssertionError("unreachable: two of the candidates are not parallel")


def fit(points, direction, up=None, target=None, distance: float | None = None) -> Pose:
    """A camera looking from ``direction``; what is not given is chosen so that
    all ``points`` are in the frame."""
    points = np.asarray(points, dtype=float)
    right, top, back = _basis(direction, up)
    if target is None:
        target = (points.min(axis=0) + points.max(axis=0)) / 2
    angle = VIEW_ANGLE if distance is None else GIVEN_VIEW_ANGLE
    if distance is None:
        rel = points - target
        half = math.tan(math.radians(VIEW_ANGLE) / 2)
        reach = np.maximum(np.abs(rel @ right), np.abs(rel @ top)) * _MARGIN / half
        distance = max(float(np.max(rel @ back + reach)), 1.0)
    return Pose(
        tuple(float(v) for v in target + back * distance),
        tuple(float(v) for v in target),
        tuple(float(v) for v in top),
        angle,
    )


def project(points, pose: Pose, size: int) -> list[tuple[float, float] | None]:
    """Pixel positions; ``None`` behind the camera."""
    position = np.asarray(pose.position)
    right, top, back = _basis(position - pose.focal_point, pose.view_up)
    rel = np.asarray(points, dtype=float) - position
    scale = size / 2 / math.tan(math.radians(pose.view_angle) / 2)
    out = []
    for x, y, depth in zip(rel @ right, rel @ top, -(rel @ back), strict=True):
        if depth <= 1e-6:
            out.append(None)
        else:
            out.append((size / 2 + x * scale / depth, size / 2 - y * scale / depth))
    return out


def _arrow(draw: ImageDraw.ImageDraw, points: list[np.ndarray], unit: float) -> None:
    """A polyline ending in a head; the outline keeps it readable on any part."""
    kept = [points[0]]
    for point in points[1:]:  # steps too short to see have no direction
        if np.linalg.norm(point - kept[-1]) > unit:
            kept.append(point)
    length = sum(np.linalg.norm(b - a) for a, b in zip(kept, kept[1:], strict=False))
    if length < 6 * unit:  # towards the camera: nothing to see
        return
    last, tip = kept[-2], kept[-1]
    along = _unit(tip - last)
    side = np.array([-along[1], along[0]])
    head = min(24 * unit, 0.6 * np.linalg.norm(tip - last))
    neck = tip - along * head
    body = [*kept[:-1], neck]
    for colour, grow in ((_OUTLINE, 2 * unit), (_ARROW, 0)):
        xy = [tuple(p) for p in body]
        draw.line(xy, fill=colour, width=round(5 * unit + 2 * grow), joint="curve")
        corners = [
            tip + along * grow * 2,
            neck - along * grow + side * (head * 0.45 + grow),
            neck - along * grow - side * (head * 0.45 + grow),
        ]
        draw.polygon([tuple(p) for p in corners], fill=colour)


def draw_arrows(png: Path, pose: Pose, arrows: list[np.ndarray]) -> None:
    """Draw each path (3D points, start first) over the picture, keeping the
    picture's transparency."""
    if not arrows:
        return
    with Image.open(png) as source:
        picture = source.convert("RGBA")
    size = picture.width
    layer = Image.new("RGBA", (size * _SS, size * _SS))
    draw = ImageDraw.Draw(layer)
    for path in arrows:
        pixels = project(path, pose, size * _SS)
        if all(p is not None for p in pixels):
            _arrow(draw, [np.asarray(p) for p in pixels], _SS * size / 1024)
    layer = layer.resize(picture.size, Image.Resampling.LANCZOS)
    picture.alpha_composite(layer)
    picture.save(png, format="PNG")
