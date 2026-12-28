"""Sizes from a GLB's JSON: a broken or hostile file has none."""

from __future__ import annotations

import json
import struct

import pytest

from app.pipeline.glb_bounds import print_space_bbox

BOX = {"min": [0, 0, 0], "max": [1, 2, 3]}
MESHES = [{"primitives": [{"attributes": {"POSITION": 0}}]}]


def glb(tmp_path, nodes, accessor=BOX, text: str | None = None):
    text = text or json.dumps(
        {"scenes": [{"nodes": [0]}], "nodes": nodes, "meshes": MESHES, "accessors": [accessor]}
    )
    data = text.encode()
    path = tmp_path / "f.glb"
    head = struct.pack("<4sIII4s", b"glTF", 2, 20 + len(data), len(data), b"JSON")
    path.write_bytes(head + data)
    return path


def test_a_sound_file(tmp_path):
    assert print_space_bbox(glb(tmp_path, [{"mesh": 0}])) == [[0, -3, 0], [1, 0, 2]]


@pytest.mark.parametrize(
    "bad",
    [
        {"nodes": [{"mesh": 0, "children": [0]}]},
        {"nodes": [{"children": [1]}, {"mesh": 0, "children": [0]}]},
        {"nodes": [], "text": "[" * 100_000 + "]" * 100_000},
        {"nodes": [{"mesh": 0}], "accessor": {**BOX, "max": [10**400, 1, 1]}},
        {"nodes": [{"mesh": 0}], "accessor": {**BOX, "max": [float("nan"), 1, 1]}},
        {"nodes": [{"mesh": 0, "translation": [float("inf"), 0, 0]}]},
    ],
    ids=["self loop", "loop", "deep", "huge", "nan", "infinite"],
)
def test_no_size_for_a_bad_file(tmp_path, bad):
    assert print_space_bbox(glb(tmp_path, **bad)) is None
