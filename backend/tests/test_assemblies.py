"""Assemblies: validation, references, preconditions, and what file and
version changes do to them."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import redis as redis_lib
import trimesh
from sqlalchemy import func, select

from alembic import command
from app.config import get_settings
from app.models import (
    Blob,
    Derivative,
    File,
    Model,
    RevisionAssembly,
)
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import convert
from app.services import blob_sweep, derivatives
from app.tasks import base as tasks_base
from app.tasks.importing import _store_redownload_as_new_revision
from tests.assembly_helpers import (
    BASE,
    NEW,
    component,
    file_id,
    make_model,
    match,
    mint,
    part,
    set_parts,
    upload,
)
from tests.migration_helpers import _run_alembic

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


class Env:
    def __init__(self, client, db, h, mid, vid, blob):
        self.client, self.db, self.h = client, db, h
        self.mid, self.vid, self.blob = mid, vid, blob

    async def put(self, doc, headers=NEW, vid=None):
        content = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        return await self.client.put(
            f"{BASE}/versions/{self.vid if vid is None else vid}/assembly",
            content=content,
            headers={**self.h, **headers},
        )

    async def get(self, vid=None):
        return await self.client.get(
            f"{BASE}/versions/{self.vid if vid is None else vid}/assembly", headers=self.h
        )

    async def statuses(self, vid=None) -> dict[str, str]:
        r = await self.get(vid)
        assert r.status_code == 200, r.text
        return {c["id"]: c["status"] for c in r.json()["components"]}

    async def new_version(self, **body):
        r = await self.client.post(
            f"{BASE}/models/{self.mid}/versions",
            json={"base_version_id": self.vid, **body},
            headers=self.h,
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]


@pytest.fixture
async def env(client, db_session, make_user, login_as):
    user = await make_user("member")
    session = await login_as(user)
    h = await mint(session)
    mid, vid = await make_model(client, h)
    blob = (await upload(client, h, vid, "out.3mf"))["blob_hash"]
    await upload(client, h, vid, "knob.stl")
    await set_parts(db_session, blob, "frame", "lid")
    e = Env(client, db_session, h, mid, vid, blob)
    e.session = session
    return e


def _target(env, path: str) -> dict:
    return {"model_id": env.mid, "revision_id": env.vid, "rel_path": path}


def doc(*components, **extra) -> dict:
    return {
        "components": list(components)
        or [component("frame", "out.3mf", "frame"), component("knob", "knob.stl")],
        **extra,
    }


def move(cid: str, **extra) -> dict:
    return {"component": cid, "direction": [2, 0, 0], "distance": 5, **extra}


async def test_round_trip(env):
    r = await env.put(
        doc(
            component("frame", "out.3mf", "frame", group="body"),
            component(
                "knob",
                "knob.stl",
                placements=[{}, {"position": [1, 2, 3], "rotation": [0, 0, 0, 1.0005]}],
            ),
            groups=[{"id": "body", "name": " Body "}],
            views=[{"id": "build", "name": "Build steps", "moves": [move("frame", step=2)]}],
        )
    )
    assert r.status_code == 200, r.text
    assert r.headers["ETag"] == '"v1"'
    out = r.json()
    assert out == (await env.get()).json()
    frame, knob = out["components"]
    assert (out["version"], out["revision_id"]) == (1, env.vid)
    assert frame["status"] == "ok" and frame["node"] == "p0000"
    assert frame["bbox"] == [[0, 0, 0], [1, 2, 3]] and frame["format"] == "3mf"
    assert frame["blob_hash"] == env.blob and frame["file_id"]
    assert knob["status"] == "ok" and knob["node"] is None and knob["bbox"] is None  # no GLB
    assert frame["placements"] == [{"position": [0, 0, 0], "rotation": [0, 0, 0, 1]}]
    assert knob["placements"][1]["rotation"] == [0, 0, 0, 1]
    assert out["groups"] == [{"id": "body", "name": "Body", "parent": None}]
    assert out["views"][0]["moves"] == [
        {"component": "frame", "direction": [1, 0, 0], "distance": 5, "step": 2}
    ]
    assert "seen" not in r.text
    session = await env.session.get(f"/api/revisions/{env.vid}/assembly")
    assert session.status_code == 200 and session.json() == out


async def test_none_and_empty(env):
    r = await env.get()
    assert r.status_code == 404 and r.json()["code"] == "no_assembly"
    assert (await env.session.get(f"/api/revisions/{env.vid}/assembly")).status_code == 204
    assert (await env.put({"components": [], "views": []})).status_code == 200
    assert (await env.session.get(f"/api/revisions/{env.vid}/assembly")).status_code == 204
    # the key still sees it, so that it can be written again
    assert (await env.get()).json()["components"] == []
    assert (await env.put(doc(), match(1))).json()["version"] == 2


async def test_no_session_route_writes(env):
    r = await env.session.put(f"/api/revisions/{env.vid}/assembly", json=doc(), headers=NEW)
    assert r.status_code == 405


def _groups(n: int) -> list[dict]:
    return [{"id": f"g{i}", "name": "g", "parent": f"g{i - 1}" if i else None} for i in range(n)]


def _many(n: int, **extra) -> list[dict]:
    return [component(f"c{i}", "knob.stl", **extra) for i in range(n)]


_K = component("k", "knob.stl")
_V = {"id": "v", "name": "v"}

BAD = [
    ({"nope": 1}, "/nope"),
    (doc(component("A", "knob.stl")), "/components/0/id"),
    (doc(component("a" * 65, "knob.stl")), "/components/0/id"),
    (doc(_K, _K), "/components/1/id"),
    (doc({**_K, "name": "  "}), "/components/0/name"),
    (doc({**_K, "name": "x" * 201}), "/components/0/name"),
    (doc({**_K, "name": "a\x00"}), "/components/0/name"),
    (doc({**_K, "name": "\ud800"}), "/components/0/name"),
    (doc({**_K, "status": "ok"}), "/components/0/status"),
    (doc({**_K, "seen": {}}), "/components/0/seen"),
    (doc({**_K, "a/b~c": 1}), "/components/0/a~1b~0c"),
    (doc({**_K, "\ud800": 1}), "/components/0"),
    (doc(_K, groups=_groups(201)), "/groups"),
    (doc(_K, groups=_groups(9)), "/groups/8/parent"),
    (doc(_K, groups=[{"id": "a", "name": "a", "parent": "a"}]), "/groups/0/parent"),
    (
        doc(
            _K,
            groups=[
                {"id": "a", "name": "a", "parent": "b"},
                {"id": "b", "name": "b", "parent": "a"},
            ],
        ),
        "/groups/0/parent",
    ),
    (doc(_K, groups=[{"id": "a", "name": "a", "parent": "z"}]), "/groups/0/parent"),
    (doc(_K, groups=[*_groups(1), *_groups(1)]), "/groups/1/id"),
    (doc({**_K, "group": "z"}), "/components/0/group"),
    ({"components": [], "views": [_V]}, "/components"),
    ({"groups": _groups(1)}, "/components"),
    (doc(*_many(501)), "/components"),
    (doc({**_K, "placements": []}), "/components/0/placements"),
    (doc({**_K, "placements": [{}] * 201}), "/components/0/placements"),
    (doc(*_many(11, placements=[{}] * 200)), "/components"),
    (doc({**_K, "placements": [{"position": [0, 0]}]}), "/components/0/placements/0/position"),
    (
        doc({**_K, "placements": [{"position": [0, 0, 100001]}]}),
        "/components/0/placements/0/position/2",
    ),
    (
        doc({**_K, "placements": [{"position": ["1", 0, 0]}]}),
        "/components/0/placements/0/position/0",
    ),
    (
        doc({**_K, "placements": [{"rotation": [0, 0, 0, 1.01]}]}),
        "/components/0/placements/0/rotation",
    ),
    (
        doc({**_K, "placements": [{"rotation": [0, 0, 0, 0]}]}),
        "/components/0/placements/0/rotation",
    ),
    (doc(_K, views=[{**_V, "id": f"v{i}", "name": f"v{i}"} for i in range(21)]), "/views"),
    (doc(_K, views=[_V, {**_V, "id": "w"}]), "/views/1/name"),
    (doc(_K, views=[_V, {**_V, "name": "w"}]), "/views/1/id"),
    (doc(_K, views=[{**_V, "moves": [move("z")]}]), "/views/0/moves/0/component"),
    (doc(_K, views=[{**_V, "moves": [move("k"), move("k")]}]), "/views/0/moves/1/component"),
    (doc(_K, views=[{**_V, "moves": [move("k", step=0)]}]), "/views/0/moves/0/step"),
    (doc(_K, views=[{**_V, "moves": [move("k", step=1000)]}]), "/views/0/moves/0/step"),
    (doc(_K, views=[{**_V, "moves": [move("k", step=1.5)]}]), "/views/0/moves/0/step"),
    (doc(_K, views=[{**_V, "moves": [move("k", step=True)]}]), "/views/0/moves/0/step"),
    (doc(_K, views=[{**_V, "moves": [move("k", distance=-1)]}]), "/views/0/moves/0/distance"),
    (doc(_K, views=[{**_V, "moves": [move("k", distance=1e9)]}]), "/views/0/moves/0/distance"),
    (
        doc(_K, views=[{**_V, "moves": [move("k", direction=[0, 0, 0])]}]),
        "/views/0/moves/0/direction",
    ),
]


async def test_validation(env):
    for body, loc in BAD:
        r = await env.put(body)
        assert r.status_code == 422, (loc, r.status_code, r.text[:300])
        assert loc in [e["loc"] for e in r.json()["errors"]], (loc, r.json()["errors"][:3])
        assert r.json()["code"] == "invalid"
    assert (await env.get()).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"\xff\xfe\x00",
        b"[" * 100_000,
        b'{"views": ' * 50_000,
        b'{"components": [{"id": "k", "name": "k", "ref": {"path": "knob.stl"}, '
        b'"placements": [{"position": [NaN, Infinity, 1e999]}]}]}',
        b'{"views": [{"id": "v", "name": "v", "moves": [{"component": "k", '
        b'"direction": [1,0,0], "distance": ' + b"9" * 5000 + b"}]}]}",
        b'{"components": []' + b" " * (1024 * 1024) + b"}",
    ],
    ids=["empty", "cut", "list", "null", "binary", "deep", "nested", "nonfinite", "digits", "huge"],
)
async def test_hostile_bodies(env, body):
    r = await env.put(body)
    assert r.status_code == 422, r.text[:300]
    assert len(r.content) < 10_000


async def test_limits_are_inclusive(env):
    r = await env.put(doc(*_many(10, placements=[{}] * 200), groups=_groups(8)))
    assert r.status_code == 200, r.text[:300]
    r = await env.put(doc(*_many(500)), match(1))
    assert r.status_code == 200, r.text[:300]


async def test_references(env):
    await upload(env.client, env.h, env.vid, "notes.txt")
    for path, key, loc in (
        ("gone.3mf", None, "/components/0/ref/path"),
        ("OUT.3mf", None, "/components/0/ref/path"),
        ("./out.3mf", None, "/components/0/ref/path"),
        ("out.3mf", "nope", "/components/0/ref/part"),
        ("knob.stl", "frame", "/components/0/ref/part"),
    ):
        r = await env.put(doc(component("x", path, key)))
        assert r.status_code == 422 and r.json()["code"] == "unknown_ref", (path, r.text)
        assert r.json()["errors"][0]["loc"] == loc
    for state in ("failed", "single", "too_large"):
        await set_parts(env.db, env.blob, state=state)
        r = await env.put(doc(component("x", "out.3mf", "frame")))
        assert r.status_code == 422 and state in r.json()["detail"]
    await set_parts(env.db, env.blob, state="pending")
    r = await env.put(doc(component("x", "out.3mf", "frame")))
    assert r.status_code == 409 and r.json()["code"] == "parts_pending"
    assert r.headers["Retry-After"]
    # the whole file needs no parts
    assert (await env.put(doc(component("x", "out.3mf")))).status_code == 200


async def test_preconditions(env):
    r = await env.put(doc(), {})
    assert r.status_code == 428 and r.json()["code"] == "precondition_required"
    r = await env.put(doc(), match(1))
    assert r.status_code == 412 and r.json()["code"] == "version_mismatch"
    assert (await env.put(doc())).status_code == 200
    assert (await env.put(doc(), match(1))).status_code == 200
    for headers in (NEW, match(1), match(3), {"If-Match": "*"}, {"If-Match": "v2"}):
        r = await env.put(doc(), headers)
        assert r.status_code == 412, (headers, r.text)
    assert (await env.put(doc(), match(1))).headers["ETag"] == '"v2"'
    r = await env.put(doc(), {**NEW, **match(2)})
    assert r.status_code == 422
    assert (await env.get()).json()["version"] == 2


@pytest.mark.parametrize("headers", [NEW, match(1)], ids=["create", "update"])
async def test_concurrent_writes(env, headers):
    if headers != NEW:
        await env.put(doc())
    results = await asyncio.gather(env.put(doc(), headers), env.put(doc(), headers))
    assert sorted(r.status_code for r in results) == [200, 412], [r.text for r in results]


async def test_access(env, make_user, login_as):
    await env.put(doc())
    admin = await login_as(await make_user("admin"))
    other = await mint(admin)
    url = f"{BASE}/versions/{env.vid}/assembly"
    # any key reads, only the creator writes, admin or not
    assert (await env.client.get(url, headers=other)).status_code == 200
    r = await env.client.put(url, json=doc(), headers={**other, **match(1)})
    assert r.status_code == 403 and r.json()["code"] == "not_owner"
    assert (await env.client.get(url)).status_code == 401
    for vid in (0, 999999, 2**70):
        assert (await env.get(vid)).status_code == 404
        assert (await env.put(doc(), vid=vid)).status_code == 404
    v2 = await env.new_version()
    r = await env.put(doc(), match(1))
    assert r.status_code == 409 and r.json()["code"] == "not_current"
    assert (await env.get()).status_code == 200  # old versions stay readable

    model = await env.db.get(Model, env.mid)
    model.is_archived = True
    await env.db.commit()
    assert (await env.put(doc(), match(1), vid=v2)).status_code == 200
    model.deleted_at = datetime.now(UTC)
    await env.db.commit()
    assert (await env.get(v2)).status_code == 404
    assert (await env.put(doc(), match(2), vid=v2)).status_code == 404
    assert (await env.session.get(f"/api/revisions/{v2}/assembly")).status_code == 404
    r = await env.session.post("/api/trash/restore", json={"ids": [env.mid]})
    assert r.status_code == 200, r.text
    assert (await env.get(v2)).json()["version"] == 2


@pytest.mark.parametrize("omit", [[], ["out.3mf"]], ids=["all", "replace_paths"])
async def test_copy_to_a_new_version(env, omit):
    await env.put(doc())
    await env.put(doc(), match(1))
    v2 = await env.new_version(replace_paths=omit)
    out = (await env.get(v2)).json()
    assert out["version"] == 1
    assert {c["id"]: c["status"] for c in out["components"]} == {
        "frame": "missing" if omit else "ok",
        "knob": "ok",
    }
    assert (await env.get()).json()["version"] == 2
    if not omit:
        return
    missing = out["components"][0]
    assert missing["file_id"] is None and missing["node"] is None
    # a stored reference may be sent back while missing
    assert (await env.put(doc(), match(1), vid=v2)).status_code == 200
    blob = (await upload(env.client, env.h, v2, "out.3mf", b"new bytes"))["blob_hash"]
    await set_parts(env.db, blob, state="pending")
    assert (await env.statuses(v2))["frame"] == "pending"
    assert (await env.put(doc(), match(2), vid=v2)).status_code == 200
    # the same geometry in a new file is still ok
    await set_parts(env.db, blob, "frame")
    assert (await env.statuses(v2))["frame"] == "ok"
    await set_parts(env.db, blob, "lid")
    assert (await env.statuses(v2))["frame"] == "missing"


async def test_replaced_file_and_accept_changed(env):
    await env.put(doc())
    for path, content in (("out.3mf", b"v2 parts"), ("knob.stl", b"v2 knob")):
        r = await env.session.put(
            "/api/uploads",
            params={**_target(env, path), "replace": True},
            content=content,
        )
        assert r.status_code == 201, r.text
        if path == "out.3mf":
            blob = r.json()["blob_hash"]
    await set_parts(env.db, blob, part("frame", "moved"))
    assert await env.statuses() == {"frame": "changed", "knob": "changed"}
    # an unrelated edit does not clear the warning
    edit = doc()
    edit["components"][0]["name"] = "Frame"
    assert (await env.put(edit, match(1))).status_code == 200
    assert await env.statuses() == {"frame": "changed", "knob": "changed"}
    r = await env.put({**edit, "accept_changed": True}, match(2))
    assert r.status_code == 200
    assert await env.statuses() == {"frame": "ok", "knob": "ok"}
    assert "accept_changed" not in r.text


async def test_duplicated_part_names(env):
    await set_parts(env.db, env.blob, "peg", part("peg#2"))
    r = await env.put(doc(component("a", "out.3mf", "peg"), component("b", "out.3mf", "peg#2")))
    assert r.status_code == 200 and {c["status"] for c in r.json()["components"]} == {"ok"}


async def _move(env, fid: int, to: str) -> None:
    r = await env.session.patch(f"/api/files/{fid}", json={"rel_path": to})
    assert r.status_code == 202, r.text


async def test_rename_and_delete(env):
    await env.put(doc())
    v2 = await env.new_version()
    env.vid, old = v2, env.vid
    await _move(env, await file_id(env.db, v2, "out.3mf"), "parts/body.3mf")
    out = (await env.get()).json()
    assert out["version"] == 2
    assert out["components"][0]["ref"]["path"] == "parts/body.3mf"
    assert out["components"][0]["status"] == "ok"
    assert (await env.get(old)).json()["components"][0]["ref"]["path"] == "out.3mf"
    r = await env.session.delete(f"/api/files/{await file_id(env.db, v2, 'knob.stl')}")
    assert r.status_code == 204, r.text
    assert await env.statuses() == {"frame": "ok", "knob": "missing"}


async def test_vanished_file(env):
    await env.put(doc())
    row = await env.db.get(File, await file_id(env.db, env.vid, "knob.stl"))
    await env.db.delete(row)
    await env.db.commit()
    assert (await env.statuses())["knob"] == "missing"


async def test_redownload_as_new_version(env):
    await env.put(doc())

    def run() -> None:
        with tasks_base.sync_session() as s:
            model = s.get(Model, env.mid)
            _store_redownload_as_new_revision(s, get_settings(), model, [], [], None, [])

    await asyncio.to_thread(run)
    model = await env.db.get(Model, env.mid, populate_existing=True)
    assert model.current_revision_id != env.vid
    out = (await env.get(model.current_revision_id)).json()
    assert out["version"] == 1 and out["components"][0]["status"] == "missing"


async def test_seen_blob_is_still_swept(env):
    await env.put(doc())
    r = await env.session.put(
        "/api/uploads",
        params={**_target(env, "out.3mf"), "replace": True},
        content=b"replacement",
    )
    assert r.status_code == 201, r.text
    row = (await env.db.scalars(select(RevisionAssembly))).one()
    assert row.doc["components"][0]["seen"]["blob_hash"] == env.blob

    def sweep() -> None:
        with tasks_base.sync_session() as s:
            blob_sweep.sweep(s, get_settings(), grace=timedelta(0))

    await asyncio.to_thread(sweep)
    assert await env.db.get(Blob, env.blob, populate_existing=True) is None
    assert (await env.statuses())["frame"] in ("changed", "pending", "missing")


async def test_purge_cascades(env):
    await env.put(doc())
    model = await env.db.get(Model, env.mid)
    model.deleted_at = datetime.now(UTC)
    await env.db.commit()
    r = await env.session.post("/api/trash/purge", json={"ids": [env.mid]})
    assert r.status_code == 200, r.text
    assert await env.db.scalar(select(func.count(RevisionAssembly.id))) == 0


async def test_file_parts_route_and_conversion(env):
    fid = await file_id(env.db, env.vid, "out.3mf")
    r = await env.client.get(f"{BASE}/files/{fid}/parts", headers=env.h)
    assert r.json()["status"] == "ok" and [p["key"] for p in r.json()["parts"]] == ["frame", "lid"]
    assert not {"node", "fingerprint"} & r.json()["parts"][0].keys()
    r = await env.client.get(f"{BASE}/versions/{env.vid}", headers=env.h)
    assert [f["conversion"]["parts"] for f in r.json()["files"]] == ["single", "ok"]
    await set_parts(env.db, env.blob, state="failed")
    r = await env.client.get(f"{BASE}/files/{fid}/parts", headers=env.h)
    assert r.json()["status"] == "failed" and "/srv" not in r.json()["error"]
    r = await env.client.get(f"{BASE}/files/999999/parts", headers=env.h)
    assert r.status_code == 404


async def test_upgrade_and_downgrade(scratch_db):
    sa_url, _ = scratch_db
    await _run_alembic(sa_url, command.upgrade, "e5a7b9d1f3c5")
    await _run_alembic(sa_url, command.downgrade, "d4f6a8c0e2b4")
    await _run_alembic(sa_url, command.upgrade, "head")


async def test_a_converted_whole_file_has_a_size(env):
    mesh = convert.to_y_up(trimesh.creation.box(extents=(10, 20, 30)))
    blob = await env.db.scalar(select(File.blob_hash).where(File.rel_path == "knob.stl"))
    path = derivatives.derivative_path(get_settings(), blob, DerivativeKind.GLB)
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.Scene(mesh).export(path, file_type="glb")
    row = await env.db.scalar(
        select(Derivative).where(
            Derivative.blob_hash == blob, Derivative.kind == DerivativeKind.GLB
        )
    )
    if row is None:
        row = Derivative(blob_hash=blob, kind=DerivativeKind.GLB)
        env.db.add(row)
    row.status = DerivativeStatus.OK
    await env.db.commit()
    r = await env.put(doc(component("knob", "knob.stl")))
    assert r.status_code == 200, r.text
    assert r.json()["components"][0]["bbox"] == [[-5, -10, -15], [5, 10, 15]]
