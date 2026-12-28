"""Ticks on a guide: each person's own rows, idempotent, and announced to that
person only."""

from __future__ import annotations

import json

import pytest
import redis as redis_lib
from sqlalchemy import func, select

from app.api.events import _forward
from app.models import GuideProgress
from app.services.events import CHANNEL
from tests.assembly_helpers import make_model, mint

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

EMPTY = {"step": [], "part": [], "item": [], "tool": []}


def _doc(*tools: str) -> dict:
    step = {"id": "one", "title": "Build"}
    return {
        "items": [{"id": "s", "name": "Screw", "quantity": 1}],
        "tools": [{"id": t, "name": t} for t in tools],
        "sections": [{"id": "a", "title": "A", "steps": [step]}],
    }


@pytest.fixture
async def guided(client, make_user, login_as):
    """``(owner id, other id, progress address, guide address, login)``."""
    owner, other = await make_user("member"), await make_user("member")
    session = await login_as(owner)
    _, vid = await make_model(client, await mint(session))
    url = f"/api/revisions/{vid}/guide"
    r = await session.put(
        url, content=json.dumps(_doc("hex", "saw")), headers={"If-None-Match": "*"}
    )
    assert r.status_code == 200, r.text
    return owner, other, f"{url}/progress", url, login_as


def _tick(kind: str, item: str, done: bool = True) -> dict:
    return {"kind": kind, "id": item, "done": done}


async def test_ticks(guided, db_session):
    owner, other, url, guide_url, login = guided
    session = await login(owner)
    assert (await session.get(url)).json() == EMPTY
    for _ in range(2):  # idempotent
        r = await session.put(url, json=_tick("step", "one"))
        assert r.json() == {**EMPTY, "step": ["one"]}
    await session.put(url, json=_tick("item", "s"))
    await session.put(url, json=_tick("tool", "hex"))
    await session.put(url, json=_tick("tool", "saw"))
    r = await session.put(url, json=_tick("part", "nope"))  # not in the guide
    assert r.status_code == 200 and r.json()["part"] == []
    count = select(func.count()).select_from(GuideProgress)
    assert await db_session.scalar(count) == 4
    r = await session.put(url, json=_tick("item", "s", False))
    assert r.json()["item"] == []
    assert (await session.put(url, json=_tick("nail", "s"))).status_code == 422

    # someone else, who can only read, has their own list
    session = await login(other)
    assert (await session.get(url)).json() == EMPTY
    assert (await session.put(url, json=_tick("tool", "saw"))).json()["tool"] == ["saw"]
    assert (await session.delete(url)).status_code == 204
    assert (await session.get(url)).json() == EMPTY

    # ids that leave the guide are left out
    session = await login(owner)
    assert (await session.get(url)).json()["tool"] == ["hex", "saw"]
    r = await session.put(guide_url, content=json.dumps(_doc("saw")), headers={"If-Match": '"v1"'})
    assert r.status_code == 200, r.text
    assert (await session.get(url)).json() == {**EMPTY, "step": ["one"], "tool": ["saw"]}

    assert (await session.delete(url)).status_code == 204  # start over
    assert (await session.get(url)).json() == EMPTY
    assert await db_session.scalar(count) == 0


async def test_refused(guided, client):
    owner, _, url, _, login = guided
    client.cookies.clear()
    assert (await client.get(url)).status_code == 401
    assert (await client.put(url, json=_tick("step", "one"))).status_code == 401
    session = await login(owner)
    missing = "/api/revisions/999999/guide/progress"
    assert (await session.get(missing)).status_code == 404
    assert (await session.delete(missing)).status_code == 404


async def test_announced_to_the_owner_only(guided, redis_url):
    owner, other, url, _, login = guided
    session = await login(owner)
    sub = redis_lib.Redis.from_url(redis_url).pubsub(ignore_subscribe_messages=True)
    sub.subscribe(CHANNEL)
    sub.get_message(timeout=1)
    for _ in range(2):  # the second changes nothing, so says nothing
        await session.put(url, json=_tick("step", "one"))
    seen = []
    while message := sub.get_message(timeout=1):
        seen.append(message["data"].decode())
    sub.close()
    assert [json.loads(m) for m in seen] == [
        {
            "type": "guide_progress.updated",
            "revision_id": int(url.split("/")[3]),
            "user_id": owner.id,
        }
    ]
    assert _forward(seen[0], set(), False, False, user_id=owner.id)
    assert not _forward(seen[0], set(), False, False, user_id=other.id)
    assert not _forward(seen[0], set(), True, True)  # API keys
