"""Design source details: validation, labels, preconditions, who may edit,
and what file and version changes do to them."""

from __future__ import annotations

import json

import pytest
import redis as redis_lib
from sqlalchemy import event

from app.db import get_engine
from app.schemas.assemblies import UNITS
from app.services.design_sources import source_label
from tests.assembly_helpers import (
    BASE,
    NEW,
    file_id,
    make_model,
    match,
    mint,
    set_parts,
    upload,
)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

FULL = {
    "tool": "Onshape",
    "tool_version": "1.2",
    "design_name": "Panel",
    "units": "mm",
    "url": "https://cad.onshape.com/documents/abc?x=1",
    "notes": "line\nline",
    "parameters": {"wall": 1.6, "count": 4, "vented": True, "note": "x"},
    "extra": {"author": "me"},
    "links": [{"path": "out.3mf", "part": "frame"}, {"path": "knob.stl", "part": None}],
}


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


class Env:
    async def put(self, body, headers=NEW, fid=None, h=None):
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return await self.client.put(
            f"{BASE}/files/{fid or self.fid}/design-source",
            content=content,
            headers={**(h or self.h), **headers},
        )

    async def get(self, fid=None):
        return await self.client.get(
            f"{BASE}/files/{fid or self.fid}/design-source", headers=self.h
        )

    async def files(self, vid=None) -> dict[str, dict]:
        r = await self.client.get(f"{BASE}/versions/{vid or self.vid}", headers=self.h)
        return {f["path"]: f for f in r.json()["files"]}


@pytest.fixture
async def env(client, db_session, make_user, login_as):
    e = Env()
    e.client, e.db = client, db_session
    e.session = await login_as(await make_user("member"))
    e.h = await mint(e.session)
    e.mid, e.vid = await make_model(client, e.h)
    e.blob = (await upload(client, e.h, e.vid, "out.3mf"))["blob_hash"]
    await upload(client, e.h, e.vid, "knob.stl")
    e.fid = (await upload(client, e.h, e.vid, "cad/panel.sc"))["file_id"]
    await set_parts(db_session, e.blob, "frame")
    return e


def test_labels():
    assert source_label("a.FCStd", None) == "FreeCAD source"
    assert source_label("a.f3z", None) == "Fusion source"
    assert source_label("a.step", "Onshape") == "Onshape source"
    assert source_label("a.xyz", None) == ".XYZ source"
    assert source_label("noext", None) == "Design source"
    assert UNITS == ("mm", "cm", "m", "um", "in", "ft", "yd")


async def test_mark_update_unmark(env):
    r = await env.get()
    assert r.status_code == 404 and r.json()["code"] == "no_design_source"
    url = f"/api/files/{env.fid}/design-source"
    assert (await env.session.get(url)).status_code == 204

    r = await env.put(FULL)
    assert r.status_code == 200, r.text
    out = r.json()
    first = out["version"]
    assert r.headers["ETag"] == f'"v{first}"'
    assert {k: out[k] for k in FULL} == FULL
    assert (out["marked"], out["label"], out["path"]) == (True, "Onshape source", "cad/panel.sc")
    assert out == (await env.get()).json() == (await env.session.get(url)).json()
    listed = await env.files()
    assert listed["cad/panel.sc"]["design_source"] == out
    assert listed["knob.stl"]["design_source"] is None

    # the whole record is replaced
    r = await env.put({"tool": "  "}, match(first))
    assert r.json()["label"] == "SolidCraft source" and r.json()["units"] is None
    second = r.json()["version"]
    assert r.json()["parameters"] == {} and second > first

    assert (await env.put({"marked": False}, match(first))).status_code == 412
    assert (await env.put({"marked": False, "notes": "x"}, match(second))).status_code == 422
    r = await env.put({"marked": False}, match(second))
    assert r.status_code == 200 and r.json()["marked"] is False and "ETag" not in r.headers
    assert (await env.get()).status_code == 404
    r = await env.put({"marked": False}, NEW)
    assert r.status_code == 404
    # nothing happened to the file
    r = await env.client.get(f"{BASE}/files/{env.fid}/content", headers=env.h)
    assert r.content == b"cad/panel.sc"


async def test_preconditions(env):
    assert (await env.put({}, {})).status_code == 428
    assert (await env.put({}, match(1))).status_code == 412
    made = await env.put({})
    assert made.status_code == 200
    r = await env.put({})
    assert r.status_code == 412 and r.headers["ETag"] == made.headers["ETag"]


BAD = [
    ({"units": "MM"}, "/units"),
    ({"units": "inch"}, "/units"),
    ({"scale": 2}, "/scale"),
    ({"url": "http://a.com"}, "/url"),
    ({"url": "javascript:alert(1)"}, "/url"),
    ({"url": "https://"}, "/url"),
    ({"url": "https://user:pw@a.com"}, "/url"),
    ({"url": "https://@a.com"}, "/url"),
    ({"url": "https://a.com\\@b.com"}, "/url"),
    ({"url": "https://a.com/a b"}, "/url"),
    ({"url": "https://a.com:99999"}, "/url"),
    ({"url": "https://[::1"}, "/url"),
    ({"url": "https://a.com/" + "x" * 2000}, "/url"),
    ({"tool": "x" * 101}, "/tool"),
    ({"tool_version": "x" * 51}, "/tool_version"),
    ({"design_name": "x" * 201}, "/design_name"),
    ({"notes": "x" * 10001}, "/notes"),
    ({"notes": "\x00"}, "/notes"),
    ({"parameters": {str(i): 1 for i in range(201)}}, "/parameters"),
    ({"parameters": {"k" * 65: 1}}, "/parameters"),
    ({"parameters": {"": 1}}, "/parameters"),
    ({"parameters": {"a": "x" * 2001}}, "/parameters"),
    ({"parameters": {"a": "\udcff"}}, "/parameters"),
    ({"parameters": {"a": [1]}}, "/parameters"),
    ({"parameters": {"a": None}}, "/parameters"),
    ({"parameters": {"a": 10**30}}, "/parameters"),
    ({"extra": {"a": float("inf")}}, "/extra"),
    ({"links": [{"path": "out.3mf"}] * 501}, "/links"),
    ({"links": [{"path": "gone"}]}, "/links/0/path"),
    ({"links": [{"path": "out.3mf", "part": "nope"}]}, "/links/0/part"),
]


async def test_validation(env):
    for body, loc in BAD:
        r = await env.put(body)
        assert r.status_code == 422, (loc, r.status_code, r.text[:300])
        assert loc in [e["loc"] for e in r.json()["errors"]], (loc, r.json()["errors"][:3])
    r = await env.put(b'{"notes": "' + b"x" * (1024 * 1024) + b'"}')
    assert r.status_code == 422
    assert (await env.get()).status_code == 404


async def test_links_are_checked_like_references(env):
    await set_parts(env.db, env.blob, state="pending")
    r = await env.put(FULL)
    assert r.status_code == 409 and r.json()["code"] == "parts_pending"
    await set_parts(env.db, env.blob, "frame")
    made = await env.put(FULL)
    assert made.status_code == 200
    # stored links may be sent back while missing
    await set_parts(env.db, env.blob, "other")
    assert (await env.put(FULL, match(made.json()["version"]))).status_code == 200


async def test_who_may_edit(env, make_user, login_as):
    first = (await env.put(FULL)).json()["version"]
    url = f"/api/files/{env.fid}/design-source"
    admin = await login_as(await make_user("admin"))
    other = await login_as(await make_user("member"))
    viewer = await login_as(await make_user("viewer"))
    r = await env.put({}, match(first), h=await mint(admin))
    assert r.status_code == 403 and r.json()["code"] == "not_owner"
    for who in (other, viewer):
        assert (await who.get(url)).status_code == 200
        assert (await who.put(url, json={}, headers=match(first))).status_code == 403
    # a session admin has the app's normal edit permission
    r = await admin.put(url, json={"tool": "FreeCAD"}, headers=match(first))
    assert r.status_code == 200 and r.json()["version"] > first, r.text
    saved = await env.session.put(url, json={}, headers=match(r.json()["version"]))
    assert saved.status_code == 200
    assert (await env.session.put(url, json={})).status_code == 428

    for fid in (999999, 2**70):
        assert (await env.get(fid)).status_code == 404
        assert (await env.put({}, fid=fid)).status_code == 404
    r = await env.client.post(
        f"{BASE}/models/{env.mid}/versions", json={"base_version_id": env.vid}, headers=env.h
    )
    assert r.status_code == 201
    r = await env.put({}, match(saved.json()["version"]))
    assert r.status_code == 409 and r.json()["code"] == "not_current"
    assert (
        await env.session.put(url, json={}, headers=match(saved.json()["version"]))
    ).status_code == 409


@pytest.mark.parametrize("omit", [[], ["cad/panel.sc"]], ids=["all", "replace_paths"])
async def test_copy_to_a_new_version(env, omit):
    first = (await env.put({})).json()["version"]
    last = (await env.put(FULL, match(first))).json()["version"]
    r = await env.client.post(
        f"{BASE}/models/{env.mid}/versions",
        json={"base_version_id": env.vid, "replace_paths": omit},
        headers=env.h,
    )
    vid = r.json()["id"]
    if omit:
        assert "cad/panel.sc" not in await env.files(vid)
        await upload(env.client, env.h, vid, "cad/panel.sc", b"new design")
    source = (await env.files(vid))["cad/panel.sc"]["design_source"]
    assert source["version"] == 1 and source["notes"] == FULL["notes"]
    assert (await env.get()).json()["version"] == last


async def _move(env, fid: int, to: str) -> None:
    r = await env.session.patch(f"/api/files/{fid}", json={"rel_path": to})
    assert r.status_code == 202, r.text


async def test_rename_and_delete(env):
    first = (await env.put(FULL)).json()["version"]
    await _move(env, env.fid, "panel2.sc")
    out = (await env.get()).json()
    assert out["path"] == "panel2.sc" and out["version"] > first
    moved = out["version"]
    await _move(env, await file_id(env.db, env.vid, "out.3mf"), "body.3mf")
    out = (await env.get()).json()
    assert [x["path"] for x in out["links"]] == ["body.3mf", "knob.stl"] and out["version"] > moved
    r = await env.session.delete(f"/api/files/{env.fid}")
    assert r.status_code == 204, r.text
    fid = (await upload(env.client, env.h, env.vid, "panel2.sc"))["file_id"]
    assert (await env.get(fid)).status_code == 404


async def test_model_detail_carries_labels_in_one_query(env):
    """The web file list shows the label without a request per file."""
    assert (await env.put({"tool": "SolidCraft"})).status_code == 200
    slug = (await env.client.get(f"{BASE}/models/{env.mid}", headers=env.h)).json()["slug"]
    seen: list[str] = []

    def record(conn, cursor, statement, *args):
        if "design_sources" in statement:
            seen.append(statement)

    event.listen(get_engine().sync_engine, "before_cursor_execute", record)
    try:
        r = await env.session.get(f"/api/models/{slug}")
    finally:
        event.remove(get_engine().sync_engine, "before_cursor_execute", record)
    files = {f["rel_path"]: f for f in r.json()["current_revision"]["files"]}
    assert files["cad/panel.sc"]["design_source_label"] == "SolidCraft source"
    assert files["out.3mf"]["design_source_label"] is None
    assert len(seen) == 1
