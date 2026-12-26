"""Regressions from the final review of assemblies."""

import math
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
import trimesh
from sqlalchemy import func, select, update

from app.models import BlobParts, Job
from app.models.enums import BlobFormat, PartsStatus
from app.pipeline import convert, parts
from app.services import blob_parts
from app.tasks import pipeline
from app.tasks.base import sync_session
from tests.assembly_helpers import BASE, NEW, file_id, make_model, mint, upload
from tests.test_pipeline_parts import TWO_PARTS, _obj, _row, _seed, make_3mf

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


def _killed_worker(file_id_: int, blob_hash: str) -> str:
    """A worker that died hours ago in the middle of ``extract_parts``."""
    old = func.now() - timedelta(hours=4)
    with sync_session() as s:
        assert blob_parts.claim(s, blob_hash)
        job = Job(
            type="extract_parts",
            subject_type="file",
            subject_id=file_id_,
            state="running",
            attempts=1,
        )
        s.add(job)
        s.commit()
        s.execute(update(Job).where(Job.id == job.id).values(updated_at=old))
        s.execute(update(BlobParts).values(updated_at=old))
        s.commit()
        return str(job.id)


async def test_interrupted_parts_run_recovers(db_session, seed_file, monkeypatch) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    fid, h = f.id, f.blob_hash
    queued: list = []
    monkeypatch.setattr(pipeline.backfill_parts, "apply_async", lambda **kw: queued.append(kw))
    jid = _killed_worker(fid, h)
    assert pipeline.backfill_parts() == 0  # at startup the job still reads as running
    queued.clear()
    pipeline.reap_stuck_jobs()
    assert queued
    assert pipeline.backfill_parts() == 1
    assert (await _row(db_session, h)).status == PartsStatus.OK
    pipeline.extract_parts.apply(args=[jid, h])  # the late redelivery
    assert await db_session.scalar(select(Job.state).where(Job.subject_id == fid)) == "done"


async def test_a_killer_file_ends_failed_and_so_does_its_job(
    db_session, seed_file, monkeypatch
) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    fid, h = f.id, f.blob_hash
    monkeypatch.setattr(pipeline.backfill_parts, "apply_async", lambda **kw: None)
    jid = _killed_worker(fid, h)
    with sync_session() as s:
        assert blob_parts.claim(s, h)  # the second run dies too
    with pytest.raises(RuntimeError):
        pipeline.extract_parts.apply(args=[jid, h])
    row = await _row(db_session, h)
    assert row.status == PartsStatus.FAILED and "gave up" in row.error
    job = await db_session.scalar(
        select(Job).where(Job.subject_id == fid).execution_options(populate_existing=True)
    )
    assert job.state != "done" and "gave up" in job.error


def _transform(linear: np.ndarray, offset=(0, 0, 0)) -> str:
    return " ".join(f"{v:.8f}" for v in [*linear.T.reshape(-1), *offset])


@pytest.mark.parametrize(
    ("name", "scale", "baked"),
    [
        ("shear", np.diag([3.0, 1, 1]), True),
        ("mirror", np.diag([-1.0, 1, 1]), False),
        ("uniform", np.eye(3) * 2, False),
    ],
)
def test_sheared_parts_are_baked(tmp_path: Path, name, scale, baked) -> None:
    c = math.cos(math.pi / 4)
    turn = np.array([[c, -c, 0], [c, c, 0], [0, 0, 1]])
    group = (
        '<object id="3" name="g" type="model"><components>'
        f'<component objectid="1" transform="{_transform(turn, (50, 0, 0))}"/>'
        f'<component objectid="2" transform="{_transform(turn, (0, 50, 0))}"/>'
        "</components></object>"
    )
    path = tmp_path / f"{name}.3mf"
    path.write_bytes(
        make_3mf(
            _obj(1, "a") + _obj(2, "b") + group,
            f'<item objectid="3" transform="{_transform(scale)}"/>',
        )
    )
    result = parts.extract_parts(path, BlobFormat.THREEMF, tmp_path)
    scene = result.scene
    for part in result.parts:
        matrix, geom = scene.graph.get(part["node"], frame_from="root")
        assert parts._splits(matrix)
        np.testing.assert_allclose(matrix.reshape(-1), part["transform"], atol=1e-5)
        assert np.allclose(matrix, np.eye(4)) is baked
        mesh = scene.geometry[geom]
        world = trimesh.transformations.transform_points(mesh.vertices, matrix)
        np.testing.assert_allclose([world.min(0), world.max(0)], part["bbox"], atol=1e-3)
        assert parts.fingerprint(mesh.vertices, mesh.faces, matrix) == part["fingerprint"]
        assert mesh.volume > 0  # winding follows a mirrored bake
    merged = tmp_path / "merged.glb"
    convert.convert_to_glb_file(path, BlobFormat.THREEMF, merged)
    np.testing.assert_allclose(scene.bounds, trimesh.load_scene(merged).bounds, atol=1e-3)


async def test_marking_again_never_reuses_a_version(authenticated_client, db_session) -> None:
    client = authenticated_client
    h = await mint(client)
    _, vid = await make_model(client, h)
    await upload(client, h, vid, "a.fcstd")
    url = f"{BASE}/files/{await file_id(db_session, vid, 'a.fcstd')}/design-source"
    old = await client.put(url, json={"notes": "old"}, headers={**h, **NEW})
    stale = {**h, "If-Match": old.headers["ETag"]}
    assert (await client.put(url, json={"marked": False}, headers=stale)).status_code == 200
    new = await client.put(url, json={"notes": "new"}, headers={**h, **NEW})
    assert new.headers["ETag"] != old.headers["ETag"]
    assert (await client.put(url, json={"notes": "stale"}, headers=stale)).status_code == 412
    assert (await client.get(url, headers=h)).json()["notes"] == "new"
