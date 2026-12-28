"""Assembly preview images: positions, the cache key, the route's states and
cleanup. The renderer and the queue are stubbed."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import numpy as np
import pytest
import redis as redis_lib
import trimesh
from sqlalchemy import select

from app.config import get_settings
from app.models import BlobMeta, Derivative, Revision
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import convert
from app.services import assembly_views, derivatives
from app.tasks import assembly_views as task
from tests.assembly_helpers import BASE, NEW, component, make_model, mint, part, set_parts, upload

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

# 90 degrees about Z, then 100 along X
TURNED = {"position": [100, 0, 0], "rotation": [0, 0, math.sqrt(0.5), math.sqrt(0.5)]}
PART_TO_FILE = trimesh.transformations.translation_matrix([10, 20, 30])


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


@pytest.fixture
def queued(monkeypatch) -> list[list]:
    calls: list[list] = []
    for job in (task.render, task.render_step):
        monkeypatch.setattr(job, "apply_async", lambda args, **_: calls.append(args))
    return calls


@pytest.fixture
def fake_f3d(monkeypatch) -> list[trimesh.Scene]:
    drawn: list[trimesh.Scene] = []

    def draw(glb: Path, out: Path, size: int = 1024, camera=None) -> None:
        drawn.append(trimesh.load_scene(glb))
        out.write_bytes(b"\x89PNG")

    monkeypatch.setattr(task, "render_glb_png", draw)
    return drawn


def _write_glbs(settings, blob: str) -> None:
    """A box at file position (10..11, 20..22, 30..33): as a whole-file GLB
    (Y-up) and as node ``p0000`` of a parts GLB."""
    box = trimesh.creation.box(bounds=[[0, 0, 0], [1, 2, 3]])
    whole = box.copy()
    whole.apply_transform(convert._Z_UP_TO_Y_UP @ PART_TO_FILE)
    parts = trimesh.Scene()
    parts.graph.update(frame_from="world", frame_to="root", matrix=convert._Z_UP_TO_Y_UP)
    parts.add_geometry(
        box, geom_name="m0", node_name="p0000", parent_node_name="root", transform=PART_TO_FILE
    )
    derivatives.publish_bytes(
        parts.export(file_type="glb"), derivatives.parts_glb_path(settings, blob)
    )
    derivatives.publish_bytes(
        whole.export(file_type="glb"),
        derivatives.derivative_path(settings, blob, DerivativeKind.GLB),
    )


class Env:
    def __init__(self, client, db, h, mid, vid, blob):
        self.client, self.db, self.h = client, db, h
        self.mid, self.vid, self.blob = mid, vid, blob

    async def put(self, components, views=(), headers=NEW):
        r = await self.client.put(
            f"{BASE}/versions/{self.vid}/assembly",
            content=json.dumps({"components": components, "views": list(views)}),
            headers={**self.h, **headers},
        )
        assert r.status_code == 200, r.text

    async def image(self, view=None, **headers):
        return await self.client.get(
            f"{BASE}/versions/{self.vid}/assembly/image",
            params={} if view is None else {"view": view},
            headers={**self.h, **headers},
        )


@pytest.fixture
async def env(client, db_session, make_user, login_as):
    user = await make_user("member")
    h = await mint(await login_as(user))
    mid, vid = await make_model(client, h)
    blob = (await upload(client, h, vid, "out.3mf"))["blob_hash"]
    await set_parts(db_session, blob, part("frame"), part("lid"))
    await _set_glb(db_session, blob, DerivativeStatus.OK)
    _write_glbs(get_settings(), blob)
    e = Env(client, db_session, h, mid, vid, blob)
    e.login = login_as
    e.user = user
    return e


async def _set_glb(db, blob: str, state: DerivativeStatus) -> None:
    row = await db.scalar(
        select(Derivative)
        .where(Derivative.blob_hash == blob, Derivative.kind == DerivativeKind.GLB)
        .execution_options(populate_existing=True)
    )
    if row is None:
        row = Derivative(blob_hash=blob, kind=DerivativeKind.GLB)
        db.add(row)
    row.status, row.version = state, convert.GLB_VERSION
    await db.commit()


FRAME = component("frame", "out.3mf", "frame", placements=[TURNED])
BUILD = {
    "id": "build",
    "name": "Build",
    "moves": [{"component": "frame", "direction": [0, 0, 2], "distance": 50}],
}


def _boxes(scene: trimesh.Scene) -> list[list[list[float]]]:
    """Each copy's bounds, back in the document's Z-up frame."""
    out = []
    for node in scene.graph.nodes_geometry:
        matrix, geometry = scene.graph[node]
        points = trimesh.transformations.transform_points(
            scene.geometry[geometry].vertices, convert._Y_UP_TO_Z_UP @ matrix
        )
        out.append(np.round([points.min(axis=0), points.max(axis=0)], 3).tolist())
    return sorted(out)


async def test_part_and_whole_file_land_where_the_viewer_puts_them(env, queued, fake_f3d):
    whole = component("whole", "out.3mf", placements=[TURNED, {"position": [0, 0, 500]}])
    moves = BUILD["moves"] + [{"component": "whole", "direction": [0, 0, 1], "distance": 50}]
    await env.put([FRAME, whole], [{**BUILD, "moves": moves}])
    assert (await env.image()).status_code == 202
    assert (await env.image("build")).status_code == 202
    for args in queued:
        task.render(*args)

    # R(90 about Z) maps (x, y) to (-y, x); the box is (10..11, 20..22, 30..33)
    turned = [[78.0, 10.0, 30.0], [80.0, 11.0, 33.0]]
    high = [[10.0, 20.0, 530.0], [11.0, 22.0, 533.0]]
    assert _boxes(fake_f3d[0]) == sorted([turned, turned, high])
    up = [[[*lo[:2], lo[2] + 50], [*hi[:2], hi[2] + 50]] for lo, hi in (turned, turned, high)]
    assert _boxes(fake_f3d[1]) == sorted(up)
    # the two whole-file copies share one mesh, the part has its own
    assert len(fake_f3d[0].geometry) == 2


async def test_states_cache_and_key(env, queued, fake_f3d, rds):
    other = {"id": "other", "name": "Other", "moves": []}
    await env.put([FRAME, component("lid", "out.3mf", "lid")], [BUILD])

    replies = await asyncio.gather(*(env.image() for _ in range(5)))
    assert {r.status_code for r in replies} == {202} and len(queued) == 1
    assert replies[0].headers["retry-after"] == "3"
    task.render(*queued[0])

    done = await env.image()
    assert done.status_code == 200 and done.content == b"\x89PNG"
    assert done.headers["content-type"] == "image/png"
    tag = done.headers["etag"]
    assert (await env.image(**{"If-None-Match": tag})).status_code == 304
    assert (await env.image("nope")).status_code == 404
    assert not rds.keys("assembly_view:*")

    # names, ids, another view and the move of a view do not change the picture
    renamed = {**FRAME, "name": "Renamed", "id": "f2"}
    moved = {**BUILD, "moves": [{**BUILD["moves"][0], "component": "f2"}]}
    lid = component("lid", "out.3mf", "lid")
    await env.put([renamed, lid], [moved, other], headers={"If-Match": '"v1"'})
    assert (await env.image()).headers["etag"] == tag
    assert (await env.image("other")).headers["etag"] == tag  # no moves: assembled

    assert (await env.image("build")).status_code == 202
    task.render(*queued[-1])
    images = assembly_views.image_dir(get_settings(), env.vid)
    assert len(list(images.glob("*.png"))) == 2

    # a new position is a new picture, and publishing it drops the stale ones
    await env.put([lid], headers={"If-Match": '"v2"'})
    assert (await env.image()).status_code == 202
    task.render(*queued[-1])
    assert [p.stem for p in images.glob("*")] == [queued[-1][1]]


async def test_unavailable(env, queued, db_session):
    assert (await env.image()).json()["code"] == "no_assembly"
    stl = (await upload(env.client, env.h, env.vid, "knob.stl"))["blob_hash"]
    knob = component("knob", "knob.stl")
    await env.put([FRAME, knob])

    await _set_glb(db_session, stl, DerivativeStatus.PENDING)
    assert (await env.image()).json()["code"] == "parts_pending"
    await set_parts(db_session, env.blob, state="pending")
    assert (await env.image()).json()["code"] == "parts_pending"

    await set_parts(db_session, env.blob, part("frame"))
    await _set_glb(db_session, stl, DerivativeStatus.FAILED)
    r = await env.image()
    assert r.status_code == 202 and r.headers["x-assembly-missing"] == "knob"
    await set_parts(db_session, env.blob, state="failed")
    r = await env.image()
    assert r.status_code == 409 and r.json()["code"] == "nothing_to_render"

    await set_parts(db_session, env.blob, part("frame"))
    await _set_glb(db_session, stl, DerivativeStatus.OK)
    db_session.add(BlobMeta(blob_hash=stl, triangle_count=assembly_views.MAX_TRIANGLES))
    await db_session.commit()
    r = await env.image()
    assert r.status_code == 409 and r.json()["code"] == "too_large"
    assert len(queued) == 1


async def test_failure_and_killed_worker(env, queued, fake_f3d, rds, monkeypatch):
    await env.put([FRAME])
    assert (await env.image()).status_code == 202
    monkeypatch.setattr(task, "render_glb_png", lambda *a, **k: 1 / 0)
    task.render(*queued[0])
    r = await env.image()
    assert r.status_code == 409 and r.json()["code"] == "render_failed"
    assert len(queued) == 1

    # a killed worker leaves only its attempt count and a short-lived lock
    rds.flushdb()
    lock, _, attempts = assembly_views.redis_keys(env.vid, queued[0][1])

    class Killed(BaseException):
        pass

    def die(*_a, **_k):
        raise Killed

    monkeypatch.setattr(task, "_draw", die)
    for _ in range(task.MAX_ATTEMPTS):
        assert (await env.image()).status_code == 202
        with pytest.raises(Killed):
            task.render(*queued[-1])
        assert 0 < rds.ttl(lock) <= task.TIME_LIMIT_S + 30
        rds.delete(lock)  # expired
    assert (await env.image()).status_code == 202
    task.render(*queued[-1])
    assert (await env.image()).json()["code"] == "render_failed"


async def test_size_is_checked_from_the_file_header(env, monkeypatch):
    instance = {"blob_hash": env.blob, "node": "p0000", "matrix": np.eye(4).reshape(-1).tolist()}
    monkeypatch.setattr(assembly_views, "MAX_TRIANGLES", 23)
    task.check_size(get_settings(), [instance])
    with pytest.raises(task.parts.PartsTooLarge):
        task.check_size(get_settings(), [instance, instance])


async def test_access_is_checked_before_the_cache(env, queued, fake_f3d, make_user):
    await env.put([FRAME])
    await env.image()
    task.render(*queued[0])
    assert (await env.image()).status_code == 200

    r = await env.client.get(f"{BASE}/versions/{env.vid}/assembly/image")
    assert r.status_code == 401
    session = await env.login(await make_user("member"))
    r = await session.post("/api/settings/api-keys", json={"label": "r", "scopes": ["read"]})
    assert (await env.image(**{"X-API-Key": r.json()["key"]})).status_code == 403

    session = await env.login(env.user)
    assert (await session.delete(f"/api/models/{await _slug(env)}")).status_code in (200, 204)
    assert (await env.image()).status_code == 404  # trashed, image still on disk


async def _slug(env) -> str:
    from app.models import Model

    return (await env.db.get(Model, env.mid, populate_existing=True)).slug


@pytest.mark.parametrize("worker", [False, True])
async def test_purge_removes_images(env, queued, fake_f3d, db_session, worker):
    from app.models import Model
    from app.services import trash
    from app.tasks import base as tasks_base

    await env.put([FRAME])
    await env.image()
    task.render(*queued[0])
    images = assembly_views.image_dir(get_settings(), env.vid)
    assert list(images.glob("*.png"))

    session = await env.login(env.user)
    slug = await _slug(env)
    assert (await session.delete(f"/api/models/{slug}")).status_code in (200, 204)
    if worker:

        def purge() -> None:
            with tasks_base.sync_session() as s:
                model = s.get(Model, env.mid)
                assert trash.purge_model_sync(s, get_settings(), model)

        await asyncio.to_thread(purge)
    else:
        r = await session.post("/api/trash/purge", json={"ids": [env.mid]})
        assert r.status_code == 200, r.text
    assert not images.exists()

    # a render that finishes after the purge leaves nothing behind
    assert await db_session.scalar(select(Revision.id).where(Revision.id == env.vid)) is None
    _write_glbs(get_settings(), env.blob)
    task.render(*queued[0])
    assert not images.exists()
