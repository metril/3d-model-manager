"""Deleting several entries at once."""

from __future__ import annotations

import asyncio
import json

import asyncpg
import pytest

from app.models import Project, ProjectItem
from app.services import hardware
from tests.assembly_helpers import BASE, NEW, make_model
from tests.test_hardware import add, entry, mint, screw
from tests.test_hardware import member as member  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

URL = "/api/hardware/delete"
M3 = {"category": "screw", "key": "socket|M3"}
NONE_KEPT = {"not_yours": 0, "in_guide": 0, "in_stock": 0}


async def preview(client, body, **more) -> dict:
    r = await client.post(URL, json=body | {"count": True} | more)
    assert r.status_code == 200, r.text
    return r.json()


async def delete(client, body) -> dict:
    """The preview and the delete agree."""
    before = await preview(client, body)
    r = await client.post(URL, json=body | {"digest": before["digest"]})
    assert r.status_code == 200, r.text
    done = r.json()
    assert (done["deleted"], done["kept"]) == (before["deleted"], before["kept"])
    return {"deleted": done["deleted"], "kept": done["kept"]}


async def names(client) -> set[str]:
    r = await client.get("/api/hardware", params={"page_size": 200})
    return {i["name"] for i in r.json()["items"]}


async def test_ids_groups_match_and_exclude(member):  # noqa: F811
    items = await add(
        member, screw(8), screw(10), screw(12), screw(8, thread="M4"), screw(8, thread="M5")
    )
    ids = [i["item"]["id"] for i in items]
    done = await delete(member, {"groups": [M3], "exclude": ids[:1], "ids": [ids[3], ids[3]]})
    assert done == {"deleted": 3, "kept": NONE_KEPT}
    assert len(await names(member)) == 2
    assert (await delete(member, {"match": {"thread": "M5"}}))["deleted"] == 1
    assert (await delete(member, {"ids": [999999]}))["deleted"] == 0
    assert await names(member) == {"Screw, socket head, M3 x 8"}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"ids": []},
        {"groups": []},
        {"exclude": [1]},
        {"match": {}},
        {"match": {"q": "  ", "mine": False, "thread": ""}},
        {"files": "all", "ids": [1]},
        # a search that narrows nothing adds everything to what else is named
        {"ids": [1], "match": {}},
        {"groups": [M3], "match": {"q": " \t "}},
        {"ids": [1], "match": {"q": None, "kind": "", "head": "", "mine": False}},
        {"ids": [1], "match": {"q": " (,_) ", "thread": None, "length_from": None}},
    ],
)
async def test_an_empty_choice_is_never_everything(member, body):  # noqa: F811
    await add(member, screw(8))
    for count in (True, False):
        r = await member.post(URL, json=body | {"count": count, "digest": "x"})
        assert r.status_code == 422, r.text
    assert len(await names(member)) == 1


async def test_what_cannot_go_is_kept(client, member, make_user, login_as):  # noqa: F811
    other = await login_as(await make_user("member"))
    (theirs,) = await add(other, screw(20))
    mine = await add(member, screw(8), screw(10), screw(12))
    used, stocked, free = (i["item"]["id"] for i in mine)
    for i in (used, stocked):
        r = await member.post(
            "/api/hardware-stock", json={"entries": [{"hardware_id": i, "quantity": 1}]}
        )
        assert r.status_code == 200, r.text
    h = await mint(member, "library")
    _, vid = await make_model(client, h)
    doc = {"items": [{"id": "s", "hardware_id": used, "quantity": 1}]}
    r = await client.put(f"{BASE}/versions/{vid}/guide", json=doc, headers={**h, **NEW})
    assert r.status_code == 200, r.text
    body = {"ids": [used, stocked, free, theirs["item"]["id"]]}
    kept = {"not_yours": 1, "in_guide": 1, "in_stock": 1}
    assert await delete(member, body) == {"deleted": 1, "kept": kept}
    assert (await delete(member, body))["kept"] == kept


async def test_many_are_announced_once(member, monkeypatch):  # noqa: F811
    sent = []

    async def announce(settings, ids):
        sent.append(ids)

    monkeypatch.setattr(hardware, "_announce", announce)
    spec = lambda n: entry(category="custom", kind="Clip", label=f"c{n}")  # noqa: E731
    await add(member, *[spec(n) for n in range(150)])
    sent.clear()
    assert (await delete(member, {"match": {"category": "custom"}}))["deleted"] == 150
    assert [len(ids) for ids in sent] == [150]


async def test_a_delete_is_of_what_was_previewed(member):  # noqa: F811
    await add(member, screw(8), screw(10))
    body = {"groups": [M3]}
    assert (await member.post(URL, json=body)).status_code == 422  # no digest
    seen = await preview(member, body)
    await add(member, screw(12))
    r = await member.post(URL, json=body | {"digest": seen["digest"]})
    assert (r.status_code, r.json()["code"]) == (409, "changed"), r.text
    assert len(await names(member)) == 3
    assert (await delete(member, body))["deleted"] == 3


async def test_a_part_edited_after_the_preview_is_not_deleted(member):  # noqa: F811
    (item,) = await add(member, screw(8))
    body = {"ids": [item["item"]["id"]]}
    seen = await preview(member, body)
    url = f"/api/hardware/{body['ids'][0]}"
    r = await member.patch(url, json={"spec": screw(10)["spec"]})
    assert r.status_code == 200, r.text
    r = await member.post(URL, json=body | {"digest": seen["digest"]})
    assert (r.status_code, r.json()["code"]) == (409, "changed"), r.text
    assert await names(member) == {"Screw, socket head, M3 x 10"}


async def test_the_preview_counts_parts_on_parts_lists(member, db_session):  # noqa: F811
    items = await add(member, screw(8), screw(10), screw(12))
    a, b, kept = (i["item"]["id"] for i in items)
    r = await member.post(
        "/api/hardware-stock", json={"entries": [{"hardware_id": kept, "quantity": 1}]}
    )
    assert r.status_code == 200, r.text
    lists = [Project(name="P"), Project(name="Q")]
    db_session.add_all(lists)
    await db_session.flush()
    for project, part in ((0, a), (1, a), (0, kept)):
        line = ProjectItem(project_id=lists[project].id, kind="purchased", hardware_id=part)
        db_session.add(line)
    await db_session.commit()
    body = {"ids": [a, b, kept]}
    assert (await preview(member, body))["on_parts_lists"] == 1  # parts that go, once each
    assert (await delete(member, body))["deleted"] == 2


async def test_the_preview_lists_every_part_in_pages(client, member, make_user, login_as):  # noqa: F811
    other = await login_as(await make_user("member"))
    await add(other, screw(6))
    mine = await add(member, *[screw(n) for n in range(8, 130)])
    stocked = mine[0]["item"]["id"]
    r = await member.post(
        "/api/hardware-stock", json={"entries": [{"hardware_id": stocked, "quantity": 1}]}
    )
    assert r.status_code == 200, r.text
    body = {"match": {"category": "screw"}}
    first = await preview(member, body)
    assert len(first["items"]) == 100 and first["next"] == 100
    second = await preview(member, body, start=first["next"])
    assert second["next"] is None and second["digest"] == first["digest"]
    listed = first["items"] + second["items"]
    assert len({i["id"] for i in listed}) == 123
    assert [i["why"] for i in listed[:121]] == [None] * 121  # what goes comes first
    assert sorted(i["why"] for i in listed[121:]) == ["in_stock", "not_yours"]
    assert listed[0]["name"] == "Screw, socket head, M3 x 9"


async def test_many_groups_fit_in_one_request(member):  # noqa: F811
    await add(member, screw(8))
    groups = [{"category": "screw", "key": f"socket|M{n}", "q": "x" * 60} for n in range(12_000)]
    body = {"groups": groups}
    assert len(json.dumps(body)) > 1024 * 1024
    assert (await preview(member, body))["deleted"] == 0
    r = await member.post("/api/hardware/export", json=body | {"count": True})
    assert r.status_code == 200, r.text


async def test_a_key_export_takes_as_large_a_choice(client, member):  # noqa: F811
    groups = [{"category": "screw", "key": f"socket|M{n}", "q": "x" * 60} for n in range(12_000)]
    body = {"groups": groups, "count": True}
    assert len(json.dumps(body)) > 1024 * 1024
    key = await mint(member, "library")
    r = await client.post("/api/ext/v2/library/hardware/export", json=body, headers=key)
    assert r.status_code == 200, r.text


async def test_waits_for_an_import_batch_instead_of_deadlocking(member, migrated_db):  # noqa: F811
    """An undo holds the batch lock and locks entries newest first."""
    items = await add(member, screw(8), screw(10))
    low, high = sorted(i["item"]["id"] for i in items)
    seen = await preview(member, {"ids": [low, high]})
    conn = await asyncpg.connect(migrated_db.replace("+asyncpg", ""))
    lock = "select id from hardware_items where id = $1 for update"
    try:
        async with conn.transaction():
            await conn.execute("select pg_advisory_xact_lock($1)", hardware.BATCH_LOCK)
            await conn.execute(lock, high)
            task = asyncio.create_task(
                member.post(URL, json={"ids": [low, high], "digest": seen["digest"]})
            )
            waiting = "select count(*) from pg_locks where not granted"
            async with asyncio.timeout(20):
                while not await conn.fetchval(waiting):
                    await asyncio.sleep(0.02)
            await conn.execute(lock, low)  # a deadlock here, or in the request
        r = await task
    finally:
        await conn.close()
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 2
