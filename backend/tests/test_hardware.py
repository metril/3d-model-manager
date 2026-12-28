"""The hardware catalogue: identity, search, bulk add, admin changes, scopes,
MCP and the migration's seed."""

from __future__ import annotations

import asyncio
import importlib.util
import json

import asyncpg
import pytest
import redis as redis_lib

from alembic import command
from app.api.events import _forward
from app.schemas.hardware import HardwareEntryIn
from app.services import hardware
from app.services.events import CHANNEL
from tests.assembly_helpers import BASE, NEW, make_model
from tests.migration_helpers import BACKEND_DIR, _run_alembic
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

_PREV, _REV = "a9d4c7e2f1b8", "b7e2c9a4d1f6"


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


def screw(length=8, head="socket", thread="M3", **extra) -> dict:
    spec = {"category": "screw", "head": head, "thread": thread, "length": length}
    return {"spec": {**spec, **extra}}


def entry(**spec) -> dict:
    return {"spec": spec}


def built(e: dict) -> dict:
    return hardware.build(HardwareEntryIn.model_validate(e).spec)


def test_key_and_name_normalisation():
    a, b = built(screw(8, thread=" m 3 ")), built(screw(8.0, self_tapping=False))
    assert a == b and a["name"] == "Screw, socket head, M3 x 8" and a["standard"] == "ISO 4762"
    assert built(screw(material="Stainless"))["key"] == built(screw(material="stainless "))["key"]
    assert built(screw(self_tapping=True))["standard"] is None
    assert built(screw(thread="m3.0X0.350"))["spec"]["thread"] == "M3x0.35"
    for thread in ("st2.2", "#4-40", "1/4-20"):
        assert built(screw(thread=thread))["standard"] is None
    insert = entry(category="insert", thread="M3", length=4, outside_diameter=4.6)
    assert built(insert)["name"] == "Heat-set insert, M3 x 4, OD 4.6"
    assert built(entry(category="nut", style="hex", thread="M3"))["name"] == "Nut, hex, M3"
    disc = entry(category="magnet", shape="disc", diameter=6, thickness=2)
    assert built(disc)["name"] == "Magnet, 6 x 2"
    bearing = entry(category="bearing", code="608", bore=8, outside_diameter=22, width=7)
    assert built(bearing)["name"] == "Bearing 608, 8 x 22 x 7"
    for bad in (
        screw(thread="M"),
        screw(length=0),
        entry(category="magnet", shape="disc", thickness=2),
        {**screw(), "name": "x"},
        {**screw(), "key": "x"},
    ):
        with pytest.raises(ValueError):
            HardwareEntryIn.model_validate(bad)


@pytest.fixture
async def member(client, make_user, login_as):
    return await login_as(await make_user("member"))


async def mint(session, *scopes) -> dict[str, str]:
    r = await session.post("/api/settings/api-keys", json={"label": "k", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return {"X-API-Key": r.json()["key"]}


async def add(session, *items) -> list[dict]:
    r = await session.post("/api/hardware", json={"items": list(items)})
    assert r.status_code == 200, r.text
    return r.json()["results"]


async def names(session, q) -> list[str]:
    r = await session.get("/api/hardware", params={"q": q})
    assert r.status_code == 200, r.text
    return [i["name"] for i in r.json()["items"]]


async def test_add_mixed_and_search(member):
    out = await add(member, screw(8), {"spec": {"category": "nope"}}, screw(18), screw(8.0), 5)
    assert [r["status"] for r in out] == ["added", "invalid", "added", "exists", "invalid"]
    assert out[1]["error"] and out[3]["item"]["id"] == out[0]["item"]["id"]
    assert out[0]["item"]["added_by_ai"] is False
    eight = ["Screw, socket head, M3 x 8"]
    for q in ("m3 8", "m3x8", "M3 x 8mm", "shcs m3 x 8", "din912 m3x8", "socket iso 4762 8"):
        assert await names(member, q) == eight, q
    assert await names(member, "bhcs") == []
    assert len(await names(member, "screw")) == 2
    r = await member.post("/api/hardware", json={"items": [screw()] * 101})
    assert r.status_code == 200 and len(r.json()["results"]) == 101


async def test_concurrent_duplicates(member):
    both = await asyncio.gather(add(member, screw(), screw(10)), add(member, screw(10), screw()))
    states = sorted(r["status"] for out in both for r in out)
    assert states == ["added", "added", "exists", "exists"]


async def test_admin_only_change_and_delete(client, member, make_user, login_as):
    first, second = await add(member, screw(8), screw(10))
    hid = first["item"]["id"]
    url = f"/api/hardware/{hid}"
    other = await login_as(await make_user("member"))
    assert (await other.patch(url, json={"notes": "n"})).status_code == 403
    assert (await other.delete(url)).status_code == 403
    assert (await member.patch(url, json={"notes": "n"})).status_code == 200
    admin = await login_as(await make_user("admin"))
    r = await admin.patch(url, json={"notes": "n", "spec": screw(12)["spec"]})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Screw, socket head, M3 x 12" and r.json()["notes"] == "n"
    r = await admin.patch(url, json={"spec": screw(10)["spec"]})
    assert r.status_code == 409

    h = await mint(member, "library")
    _, vid = await make_model(client, h)
    doc = {"items": [{"id": "s", "hardware_id": hid, "quantity": 2}]}
    r = await client.put(f"{BASE}/versions/{vid}/guide", json=doc, headers={**h, **NEW})
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["name"] == "Screw, socket head, M3 x 12" and item["hardware"]["id"] == hid
    # read back and saved again, it stays the catalogue's name
    doc["items"][0]["name"] = item["name"]
    r = await client.put(
        f"{BASE}/versions/{vid}/guide", json=doc, headers={**h, "If-Match": '"v1"'}
    )
    assert r.status_code == 200
    await admin.patch(url, json={"spec": screw(14)["spec"]})
    r = await client.get(f"{BASE}/versions/{vid}/guide", headers=h)
    assert r.json()["items"][0]["name"] == "Screw, socket head, M3 x 14"
    r = await admin.delete(url)
    assert r.status_code == 409, r.text
    assert (await admin.delete(f"/api/hardware/{second['item']['id']}")).status_code == 204
    assert (await admin.delete("/api/hardware/999999")).status_code == 404


async def test_changes_are_announced(app, client, member, make_user, login_as, rds):  # noqa: F811
    sub = rds.pubsub(ignore_subscribe_messages=True)
    sub.subscribe(CHANNEL)
    sub.get_message(timeout=1)

    def sent() -> list[str]:
        found = []
        while message := sub.get_message(timeout=0.2):
            if "hardware." in (data := message["data"].decode()):
                found.append(data)
        return found

    def said(*ids) -> list[dict]:
        return [{"type": "hardware.updated", "ids": sorted(ids)}]

    ids = [r["item"]["id"] for r in await add(member, screw(8), screw(10))]
    seen = sent()
    assert [json.loads(m) for m in seen] == said(*ids)  # once per request
    assert _forward(seen[0], set(), False, False, user_id=1)
    assert not _forward(seen[0], set(), True, True)  # API keys
    await add(member, screw(8))  # nothing new
    assert sent() == []

    admin = await login_as(await make_user("admin"))
    _, vid = await make_model(client, await mint(member, "library"))
    url = f"/api/hardware/{ids[0]}"
    doc = {"items": [{"id": "s", "hardware_id": ids[0], "quantity": 2}]}
    doc["sections"] = [{"id": "a", "title": "A", "steps": [{"id": "one", "title": "One"}]}]
    guide = f"/api/revisions/{vid}/guide"
    r = await member.put(guide, json=doc, headers=NEW)
    assert r.status_code == 200, r.text
    before = await member.get(f"{guide}/warnings")
    assert "M3 x 8" in before.text

    assert (await admin.patch(url, json={"spec": screw(12)["spec"]})).status_code == 200
    assert [json.loads(m) for m in sent()] == said(ids[0])
    # The warnings name it anew, and an old copy is not confirmed.
    since = {"If-None-Match": before.headers["etag"]}
    r = await member.get(f"{guide}/warnings", headers=since)
    assert r.status_code == 200 and "M3 x 12" in r.text, r.text

    assert (await admin.delete(url)).status_code == 409
    assert sent() == []
    assert (await admin.delete(f"/api/hardware/{ids[1]}")).status_code == 204
    assert [json.loads(m) for m in sent()] == said(ids[1])

    async with connect(app, await mint(member, "library", "inventory")) as mcp:
        out, error = await call(mcp, "add_hardware", hardware_list={"items": [screw(16)]})
        assert error is None, error
    added = (await member.get("/api/hardware", params={"q": "m3 16"})).json()["items"]
    assert [json.loads(m) for m in sent()] == said(added[0]["id"])
    sub.close()


async def test_key_scopes(client, member):
    body = {"items": [screw()]}
    url = f"{BASE}/hardware"
    library = await mint(member, "library")
    r = await client.post(url, json=body, headers=library)
    assert r.status_code == 403 and r.json()["code"] == "missing_scope", r.text
    both = await mint(member, "library", "inventory")
    r = await client.post(url, json=body, headers=both)
    assert r.status_code == 200 and r.json()["results"][0]["status"] == "added", r.text
    r = await client.get(url, params={"q": "m3"}, headers=library)
    assert r.json()["total"] == 1
    assert (await client.get(url)).status_code == 401


async def test_mcp(app, member):  # noqa: F811
    library = await mint(member, "library")
    async with connect(app, library) as client:
        assert "add_hardware" not in {t.name for t in (await client.list_tools()).tools}
        _, error = await call(client, "add_hardware", hardware_list={"items": [screw()]})
        assert error["code"] == "missing_scope"
    async with connect(app, await mint(member, "library", "inventory")) as client:
        tool = {t.name: t for t in (await client.list_tools()).tools}["add_hardware"]
        assert "$" not in json.dumps(tool.input_schema["properties"])
        out, error = await call(client, "add_hardware", hardware_list={"items": [screw()]})
        assert error is None and out["results"][0]["status"] == "added", error
        listed = (await member.get("/api/hardware", params={"q": "m3 8"})).json()
        assert listed["items"][0]["added_by_ai"] is True
        found, _ = await call(client, "find_hardware", q="m3 8", category="screw")
        assert found["total"] == 1


def _migration():
    path = next((BACKEND_DIR / "alembic" / "versions").glob(f"{_REV}_*.py"))
    spec = importlib.util.spec_from_file_location("guides_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_equals_what_the_service_builds():
    rows = list(_migration().seed_rows())
    assert len({r["key"] for r in rows}) == len(rows) > 150
    for row in rows:
        now = built({"spec": row["spec"]})
        then = {k: v for k, v in row.items() if k != "builtin"}
        if row["category"] == "bearing":  # f2c7a9d4b6e1 renames these: the size is in the name
            assert now["name"].startswith(then["name"] + ", ")
            then["name"] = now["name"]
        assert now == then


async def test_upgrade_and_downgrade(scratch_db):
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _REV)
    conn = await asyncpg.connect(dsn)
    try:
        count = await conn.fetchval("select count(*) from hardware_items where builtin")
        assert count == len(list(_migration().seed_rows()))
        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert await conn.fetchval("select to_regclass('hardware_items')") is None
        await _run_alembic(sa_url, command.upgrade, "head")
    finally:
        await conn.close()


def test_one_item_one_entry():
    def key(e):
        return built(e)["key"]

    for a, b in (("M03", "M3"), ("#04-40", "#4-40"), ("4-40", "#4-40"), ("m3x0.50", "M3")):
        assert key(screw(thread=a)) == key(screw(thread=b)), a
    assert built(screw(thread="M10x1.5"))["spec"]["thread"] == "M10"
    for thread in ("M3x0.35", "M10x1.25", "1/4-20", "#00-90"):
        assert built(screw(thread=thread))["spec"]["thread"] == thread

    def block(length, width):
        return entry(category="magnet", shape="block", length=length, width=width, thickness=2)

    assert key(block(5, 10)) == key(block(10, 5))
    assert built(block(5, 10))["name"] == "Magnet, 10 x 5 x 2"

    def bearing(code):
        return built(entry(category="bearing", code=code, bore=8, outside_diameter=22, width=7))

    sealed = {bearing(c)["spec"]["code"] for c in ("608-2RS", "608 2RS", "608-2rs", "6082rs")}
    assert sealed == {"608-2RS"}
    assert bearing("608")["spec"]["code"] == "608" and bearing("MR 105")["spec"]["code"] == "MR105"
    assert bearing("6002RS")["spec"]["code"] == "6002-RS"
    for bad in (screw(thread="M\u0663"), screw(length=0.001)):
        with pytest.raises(ValueError):
            HardwareEntryIn.model_validate(bad)


async def test_search_spellings(member):
    await add(
        member,
        screw(8),
        screw(18),
        entry(category="nut", style="hex", thread="M3"),
        entry(category="nut", style="lock", thread="M3"),
        entry(category="insert", thread="M3", length=4, outside_diameter=4.6),
        entry(category="bearing", code="608-2RS", bore=8, outside_diameter=22, width=7),
    )
    screws = ["Screw, socket head, M3 x 8", "Screw, socket head, M3 x 18"]
    for q in ("screws", "m3 screws", "din 912", "iso4762", "4762", "m3x0.5 screw"):
        assert await names(member, q) == screws, q
    assert await names(member, "din 985") == ["Nut, lock, M3"]
    assert await names(member, "iso 4032") == ["Nut, hex, M3"]
    for q in ("OD4.6", "od 4.6", "inserts"):
        assert await names(member, q) == ["Heat-set insert, M3 x 4, OD 4.6"], q
    for q in ("608 2rs", "608-2RS", "bearings"):
        assert await names(member, q) == ["Bearing 608-2RS, 8 x 22 x 7"], q
    assert await names(member, "m3 8 screws") == screws[:1]


async def test_library_write_is_needed_too(
    app,  # noqa: F811
    client,
    make_user,
    make_group,
    login_as,
    db_session,
):
    user = await make_user("member")
    h = await mint(await login_as(user), "library", "inventory")
    user.role = "viewer"
    await db_session.commit()
    await make_group("inv", permissions=["inventory:write"], members=[user])
    body = {"items": [screw()]}
    r = await client.post(f"{BASE}/hardware", json=body, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "no_permission", r.text
    async with connect(app, h) as mcp:
        _, error = await call(mcp, "add_hardware", hardware_list=body)
    assert error["status"] == 403, error


async def test_the_adder_changes_their_own_until_others_use_it(client, member, make_user, login_as):
    """Spec changes stop at someone else's guide; notes and files never do."""
    owner = await login_as(await make_user("member"))
    (first,) = await add(owner, screw(16))
    url = f"/api/hardware/{first['item']['id']}"
    assert (await owner.patch(url, json={"spec": screw(18)["spec"]})).status_code == 200
    h = await mint(member, "library")
    _, vid = await make_model(client, h)
    doc = {"items": [{"id": "s", "hardware_id": first["item"]["id"], "quantity": 1}]}
    r = await client.put(f"{BASE}/versions/{vid}/guide", json=doc, headers={**h, **NEW})
    assert r.status_code == 200, r.text
    r = await owner.patch(url, json={"spec": screw(20)["spec"]})
    assert r.status_code == 409 and r.json()["code"] == "in_use", r.text
    assert (await owner.patch(url, json={"notes": "n"})).status_code == 200
    assert (await owner.delete(url)).status_code == 409

    keys = await mint(owner, "library", "inventory")
    ext = f"/api/ext/v2/library/hardware/{first['item']['id']}"
    assert (await client.patch(ext, json={"notes": "k"}, headers=keys)).status_code == 200
    assert (await client.get(ext, headers=keys)).json()["notes"] == "k"
    (second,) = await add(owner, screw(25))
    mine = f"/api/ext/v2/library/hardware/{second['item']['id']}"
    reader = await mint(owner, "library")
    assert (await client.delete(mine, headers=reader)).status_code == 403
    assert (await client.delete(mine, headers=keys)).status_code == 204
    await add(owner, {"spec": {"category": "custom", "kind": "Clip", "label": "a"}},
              {"spec": {"category": "custom", "kind": "clip", "label": "b"}},
              {"spec": {"category": "custom", "kind": "Clip", "label": "c"}})  # fmt: skip
    found = (await client.get("/api/ext/v2/library/hardware/kinds", headers=keys)).json()
    assert {"category": "custom", "kind": "Clip", "count": 3} in found, found
    assert (await owner.get("/api/hardware/kinds")).json() == found


async def test_read_one_entry(client, member):
    items = [{"spec": screw(8)["spec"], "brand": "Acme"}]
    r = await member.post("/api/hardware", json={"items": items})
    hid = r.json()["results"][0]["item"]["id"]
    r = await member.get(f"/api/hardware/{hid}")
    assert r.status_code == 200, r.text
    assert [s["brand"] for s in r.json()["sources"]] == ["Acme"]
    assert (await member.get("/api/hardware/999999")).status_code == 404
    client.cookies.clear()
    assert (await client.get(f"/api/hardware/{hid}")).status_code == 401
