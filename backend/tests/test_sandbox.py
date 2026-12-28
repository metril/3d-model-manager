"""Converters of uploaded files run in a process whose memory is watched."""

from __future__ import annotations

import signal
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

from app.config import get_settings
from app.models.enums import BlobFormat
from app.pipeline import convert, hardware_cad, meshload, parts, sandbox
from tests import cad_parts


class Late(Exception):
    """As Celery's SoftTimeLimitExceeded."""


@pytest.fixture
def limit(monkeypatch):
    def set_(mb: int) -> None:
        monkeypatch.setattr(get_settings(), "convert_mem_limit", mb)

    set_(4096)
    return set_


@sandbox.bounded
def hog(mb: int) -> int:
    held = np.ones(mb << 17)
    time.sleep(2)
    return len(held)


@sandbox.bounded
def nap(seconds: float, pid_file: str) -> None:
    import os

    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(seconds)


def echo(value: str) -> str:
    return value


def refuse() -> None:
    raise ValueError("not that")


def die() -> None:
    import os

    os._exit(3)


def test_a_caller_with_its_own_limits(limit):
    limit(0)  # the setting does not keep it in the caller
    with pytest.raises(sandbox.TooMuchMemory):
        sandbox.run(hog, 600, limit=200)
    with pytest.raises(sandbox.TooSlow, match="more than 1 s"):
        sandbox.run(time.sleep, 60, timeout=1)
    with pytest.raises(sandbox.Crashed):
        sandbox.run(die)
    with pytest.raises(ValueError, match="not that") as raised:
        sandbox.run(refuse, timeout=30)
    assert raised.type is ValueError
    assert sandbox.run(echo, "a", timeout=30) == "a"


def bomb(path: Path, copies: int = 4000) -> Path:
    """A few hundred bytes that stand for millions of triangles: one mesh,
    used by components of components."""
    sphere = trimesh.creation.icosphere(subdivisions=4)
    verts = "".join(f'<vertex x="{x:.3f}" y="{y:.3f}" z="{z:.3f}"/>' for x, y, z in sphere.vertices)
    tris = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in sphere.faces)
    uses = '<component objectid="1"/>' * copies
    model = (
        '<?xml version="1.0"?><model unit="millimeter" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
        f'<object id="1"><mesh><vertices>{verts}</vertices><triangles>{tris}</triangles></mesh>'
        f'</object><object id="2"><components>{uses}</components></object></resources>'
        '<build><item objectid="2"/></build></model>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="model" '
            'ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="r" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>',
        )
    return path


def test_too_much_memory_ends_the_process(limit):
    limit(200)
    with pytest.raises(sandbox.TooMuchMemory, match="more than 200 MB"):
        hog(600)
    assert hog(10) == 10 << 17


def test_a_time_limit_of_the_caller_ends_the_process(limit, tmp_path):
    def late(*_):
        raise Late

    pid_file = tmp_path / "pid"
    old = signal.signal(signal.SIGALRM, late)
    try:
        signal.setitimer(signal.ITIMER_REAL, 30)
        nap(0, str(pid_file))  # the server is up
        signal.setitimer(signal.ITIMER_REAL, 1)
        with pytest.raises(Late):
            nap(60, str(pid_file))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    gone = Path(f"/proc/{pid_file.read_text()}")
    end = time.monotonic() + 5
    while gone.exists() and time.monotonic() < end:  # until its parent reaps it
        time.sleep(0.05)
    assert not gone.exists()


@pytest.mark.parametrize(
    "read",
    [
        lambda p, d: convert.convert_to_glb_file(p, BlobFormat.THREEMF, d / "out.glb"),
        lambda p, d: meshload.load_mesh(p, BlobFormat.THREEMF),
        lambda p, d: hardware_cad.convert_file(p, BlobFormat.THREEMF),
        lambda p, d: parts.extract_parts(p, BlobFormat.THREEMF, d),
    ],
    ids=["glb", "metadata", "hardware", "parts"],
)
def test_a_small_file_of_a_huge_mesh_is_refused(limit, tmp_path, read):
    limit(400)
    src = bomb(tmp_path / "bomb.3mf")
    assert src.stat().st_size < 200_000
    with pytest.raises((sandbox.TooMuchMemory, parts.PartsTooLarge)):
        read(src, tmp_path)


def test_real_files_still_convert(limit, tmp_path):
    step = tmp_path / "s.step"
    cad_parts.export(cad_parts.socket_head(), step, np.eye(3).tolist(), [0, 0, 0])
    stl = tmp_path / "big.stl"
    trimesh.creation.icosphere(subdivisions=7, radius=20).export(stl)  # 327k triangles
    assert convert.convert_to_glb_file(step, BlobFormat.STEP, tmp_path / "s.glb") == "cascadio"
    assert len(meshload.load_mesh(stl, BlobFormat.STL).mesh.faces) == 327_680
    assert len(hardware_cad.convert_file(step, BlobFormat.STEP).faces) <= hardware_cad.MAX_FACES
    empty = tmp_path / "empty.stl"
    empty.write_bytes(b"not a model")
    with pytest.raises(ValueError, match="no geometry"):
        meshload.load_mesh(empty, BlobFormat.STL)
