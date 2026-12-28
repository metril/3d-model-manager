"""Failures around hardware files and places that a review found."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest
import trimesh
from sqlalchemy import select

from app.config import get_settings
from app.models.enums import BlobFormat
from app.models.library import Blob
from app.pipeline import hardware_cad as cad
from app.pipeline import sandbox
from app.tasks import assembly_views as task
from tests.assembly_helpers import BASE, match, upload
from tests.test_guide_hardware import _holes, action, document, place, plate  # noqa: F401
from tests.test_guides import env, rds  # noqa: F401  (fixtures)
from tests.test_hardware_cad import entry, made, put  # noqa: F401

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

CLIP = {"category": "custom", "kind": "Clip", "label": "cable"}  # no size: no shape
SIZED = {"category": "custom", "kind": "Clip", "label": "big", "size": [4, 4, 4]}


async def _patch(env, version: int, *operations):
    return await env.client.patch(
        f"{BASE}/versions/{env.vid}/guide",
        content=json.dumps({"operations": list(operations)}),
        headers={**env.h, **match(version)},
    )


async def test_patch_refuses_places_without_a_shape_as_put_does(env, rds):
    clip = await entry(env, CLIP)
    doc = document(clip, action())
    assert (await env.put(doc)).status_code == 200
    step = {**doc["sections"][0]["steps"][0], "actions": [action(places=[place()])]}
    r = await _patch(env, 1, {"op": "put_step", "section": "a", "step": step})
    assert r.status_code == 422 and r.json()["code"] == "no_shape", r.text


async def test_a_guide_whose_item_lost_its_shape_is_still_saved(env, rds):
    hid = await entry(env, SIZED)
    doc = document(hid, action(places=[place()]))
    assert (await env.put(doc)).status_code == 200
    bare = {k: v for k, v in SIZED.items() if k != "size"}
    r = await env.session.patch(f"/api/hardware/{hid}", json={"spec": bare})
    assert r.status_code == 200, r.text
    step = doc["sections"][0]["steps"][0]
    r = await _patch(env, 1, {"op": "put_step", "section": "a", "step": step})
    assert r.status_code == 200, r.text
    r = await env.put(doc, match(2))
    assert r.status_code == 200, r.text
    more = {**step, "actions": [action(places=[place(), place("new")])]}
    r = await _patch(env, 3, {"op": "put_step", "section": "a", "step": more})
    assert r.status_code == 422 and r.json()["code"] == "no_shape", r.text


async def test_a_conversion_the_broker_missed_is_queued_again(env, made, rds, monkeypatch):
    sent: list = []
    away = [True]

    def send(args, **_):
        if away[0]:
            raise ConnectionError("no broker")
        sent.append(args)

    monkeypatch.setattr(task.convert_hardware_cad, "apply_async", send)
    hid = await entry(env)
    r = await put(env.session, hid, "m3.stl", made)
    assert r.status_code == 200 and r.json()["cad"]["state"] == "pending", r.text
    away[0] = False
    task.requeue_hardware_cad()
    task.requeue_hardware_cad()  # once is enough
    assert len(sent) == 1
    task.convert_hardware_cad(*sent[0])
    assert (await env.session.get(f"/api/hardware/{hid}")).json()["cad"]["state"] == "ready"
    task.requeue_hardware_cad()
    assert len(sent) == 1
    assert "hardware-cad-requeue" in task.celery_app.conf.beat_schedule


async def test_using_a_file_again_queues_it(env, made, rds, monkeypatch):
    sent: list = []
    hid = await entry(env)
    url = f"/api/hardware/{hid}"
    monkeypatch.setattr(
        task.convert_hardware_cad, "apply_async", lambda args, **_: sent.append(args)
    )
    r = await put(env.session, hid, "m3.stl", made)
    fid = r.json()["files"][0]["id"]
    r = await env.session.patch(f"{url}/cad", json={"file_id": fid})
    assert r.status_code == 200 and r.json()["cad"]["state"] == "pending", r.text
    assert len(sent) == 2


async def test_a_missing_part_mesh_is_not_asked_for_again_and_again(env, plate, monkeypatch):
    await _holes(env)

    def gone(*_):
        raise FileNotFoundError("no GLB")

    monkeypatch.setattr(task, "_part_mesh", gone)
    task.find_part_holes(*plate[0])
    found = (await _holes(env)).json()
    assert found["failed"] == ["plate"] and found["pending"] == [] and len(plate) == 1


async def test_a_new_size_with_the_mesh_gone_makes_it_again(env, made, rds):
    hid = await entry(env)
    assert (await put(env.session, hid, "m3.stl", made)).status_code == 200
    for path in (Path(get_settings().data_dir) / "hardware").rglob("*.glb"):
        path.unlink()
    spec = {"category": "screw", "head": "socket", "thread": "M3", "length": 10}
    r = await env.session.patch(f"/api/hardware/{hid}", json={"spec": spec})
    assert r.status_code == 200, r.text
    got = (await env.session.get(f"/api/hardware/{hid}")).json()["cad"]
    assert got["state"] == "ready" and got["size_differs"], got
    assert (await env.session.get(got["mesh_url"])).status_code == 200


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (ValueError("boom"), "could not read the file"),
        (sandbox.TooMuchMemory("too big: 4096 MB"), "too big: 4096 MB"),
    ],
)
async def test_why_a_conversion_failed_is_said_plainly(env, made, rds, monkeypatch, raised, said):
    def broken(*_):
        raise raised

    monkeypatch.setattr(cad, "convert_file", broken)
    hid = await entry(env)
    r = await put(env.session, hid, "m3.stl", made)
    assert r.json()["cad"]["error"] == said, r.text


async def test_bytes_first_seen_as_dat_still_get_a_view(env, made, rds):
    hid = await entry(env)
    r = await put(env.session, hid, "part.dat", made)
    assert r.status_code == 200, r.text
    got = await upload(env.client, env.h, env.vid, "same.stl", made)
    blob = await env.db.scalar(select(Blob).where(Blob.hash == got["blob_hash"]))
    await env.db.refresh(blob)
    assert blob.format == BlobFormat.STL
    # the entry's own copy is still there
    fid = r.json()["files"][0]["id"]
    assert (await env.session.get(f"/api/hardware/{hid}/files/{fid}")).content == made


async def test_uploads_at_once(env, rds):
    ids = [await entry(env)]
    for length in (10, 12, 14):
        spec = {"category": "screw", "head": "socket", "thread": "M3", "length": length}
        ids.append(await entry(env, spec))
    ball = io.BytesIO()
    trimesh.creation.icosphere(subdivisions=2).export(ball, file_type="stl")
    body = ball.getvalue()
    done = await asyncio.gather(
        *(put(env.session, hid, "same.stl", body) for hid in ids for _ in range(3)),
        *(put(env.session, ids[0], f"{i}.txt", body) for i in range(4)),
    )
    assert [r.status_code for r in done] == [200] * 16, [r.text for r in done if r.is_error]
    for hid in ids:
        names = [f["name"] for f in (await env.session.get(f"/api/hardware/{hid}/files")).json()]
        assert names.count("same.stl") == 1
    assert len((await env.session.get(f"/api/hardware/{ids[0]}/files")).json()) == 5
