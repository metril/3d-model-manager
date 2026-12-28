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
from app.schemas.hardware import HardwareEntryIn
from app.services import hardware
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
    assert built(bearing)["name"] == "Bearing 608"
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
    assert r.status_code == 422


async def test_concurrent_duplicates(member):
    both = await asyncio.gather(add(member, screw(), screw(10)), add(member, screw(10), screw()))
    states = sorted(r["status"] for out in both for r in out)
    assert states == ["added", "added", "exists", "exists"]


async def test_hourly_limit(member, monkeypatch):
    monkeypatch.setattr(hardware, "MAX_NEW_PER_HOUR", 1)
    out = await add(member, screw(8), screw(10), screw(8))
    assert [r["status"] for r in out] == ["added", "invalid", "exists"]


async def test_admin_only_change_and_delete(client, member, make_user, login_as):
    first, second = await add(member, screw(8), screw(10))
    hid = first["item"]["id"]
    url = f"/api/hardware/{hid}"
    assert (await member.patch(url, json={"notes": "n"})).status_code == 403
    assert (await member.delete(url)).status_code == 403
    admin = await login_as(await make_user("admin"))
    r = await admin.patch(url, json={"brand": "Acme", "spec": screw(12)["spec"]})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Screw, socket head, M3 x 12" and r.json()["brand"] == "Acme"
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
        assert error is None and out["results"][0]["item"]["added_by_ai"] is True, error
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
        assert built({"spec": row["spec"]}) == {k: v for k, v in row.items() if k != "builtin"}


async def test_upgrade_and_downgrade(scratch_db):
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, "head")
    conn = await asyncpg.connect(dsn)
    try:
        count = await conn.fetchval("select count(*) from hardware_items where builtin")
        assert count == len(list(_migration().seed_rows()))
        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert await conn.fetchval("select to_regclass('hardware_items')") is None
        await _run_alembic(sa_url, command.upgrade, _REV)
    finally:
        await conn.close()
