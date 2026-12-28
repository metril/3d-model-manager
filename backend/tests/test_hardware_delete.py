"""Deleting several entries at once."""

from __future__ import annotations

import pytest

from app.services import hardware
from tests.assembly_helpers import BASE, NEW, make_model
from tests.test_hardware import add, entry, mint, screw
from tests.test_hardware import member as member  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

URL = "/api/hardware/delete"
M3 = {"category": "screw", "key": "socket|M3"}
NONE_KEPT = {"not_yours": 0, "in_guide": 0, "in_stock": 0}


async def delete(client, body) -> dict:
    """The preview and the delete agree."""
    preview = await client.post(URL, json=body | {"count": True})
    assert preview.status_code == 200, preview.text
    r = await client.post(URL, json=body)
    assert r.status_code == 200, r.text
    assert r.json() == preview.json()
    return r.json()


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
    ],
)
async def test_an_empty_choice_is_never_everything(member, body):  # noqa: F811
    await add(member, screw(8))
    for count in (True, False):
        r = await member.post(URL, json=body | {"count": count})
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
