"""The bounding box of a GLB from its JSON alone: no mesh is loaded."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import trimesh

from app.pipeline import convert


def print_space_bbox(path: Path) -> list[list[float]] | None:
    """``[min, max]`` in mm, Z up, of a whole-file GLB; ``None`` if unreadable
    or not a sound one. The file came from an upload: never raises."""
    try:
        with path.open("rb") as f:
            magic, _, _, length, kind = struct.unpack("<4sIII4s", f.read(20))
            if magic != b"glTF" or kind != b"JSON":
                return None
            gltf = json.loads(f.read(length))
        points: list[np.ndarray] = []
        nodes = gltf["nodes"]
        stack = [(i, np.eye(4)) for i in gltf["scenes"][gltf.get("scene", 0)]["nodes"]]
        seen: set[int] = set()
        while stack:
            index, parent = stack.pop()
            if index in seen:  # nodes form trees: this is a loop
                return None
            seen.add(index)
            node = nodes[index]
            matrix = parent @ _matrix(node)
            stack += [(child, matrix) for child in node.get("children", ())]
            if "mesh" not in node:
                continue
            for primitive in gltf["meshes"][node["mesh"]]["primitives"]:
                box = gltf["accessors"][primitive["attributes"]["POSITION"]]
                corners = trimesh.bounds.corners(np.array([box["min"], box["max"]]))
                points.append(
                    trimesh.transformations.transform_points(
                        corners, convert._Y_UP_TO_Z_UP @ matrix
                    )
                )
        if not points:
            return None
        every = np.concatenate(points)
        if not np.isfinite(every).all():
            return None
        return [[round(float(v), 4) + 0.0 for v in e] for e in (every.min(0), every.max(0))]
    except Exception:  # deep nesting, huge numbers and whatever else a file holds
        return None


def _matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=float).reshape(4, 4).T  # column-major
    out = np.eye(4)
    if "rotation" in node:
        x, y, z, w = node["rotation"]
        out = trimesh.transformations.quaternion_matrix([w, x, y, z])
    out[:3, :3] *= node.get("scale", (1, 1, 1))
    out[:3, 3] = node.get("translation", (0, 0, 0))
    return out
