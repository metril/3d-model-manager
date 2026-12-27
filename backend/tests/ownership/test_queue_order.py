"""A member reorders only their own places; nobody else's position moves."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.enums import QueueState
from app.models.library import PrintQueueEntry
from tests.ownership.test_foreign import gcode  # noqa: F401  (fixture)
from tests.ownership.test_owned import people  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")


async def _add(client, f, **body) -> int:
    r = await client.post("/api/queue", json={"file_id": f.id, **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _order(db) -> list[int]:
    q = select(PrintQueueEntry.id).order_by(PrintQueueEntry.position)
    ids = list((await db.scalars(q)).all())
    await db.commit()  # not rollback: that would expire the fixtures
    return ids


async def _set(db, entry_id: int, **values) -> None:
    row = await db.get(PrintQueueEntry, entry_id)
    for k, v in values.items():
        setattr(row, k, v)
    await db.commit()


async def test_front_takes_only_own_places(people, db_session, gcode):  # noqa: F811
    _, c = people
    other, me = c["owner"], c["intruder"]
    a, b = await _add(other, gcode), await _add(me, gcode)
    x, d = await _add(other, gcode), await _add(me, gcode)
    e = await _add(other, gcode)

    n1 = await _add(me, gcode, front=True)
    assert await _order(db_session) == [a, n1, x, b, e, d]
    n2 = await _add(me, gcode, front=True)
    assert await _order(db_session) == [a, n2, x, n1, e, b, d]


async def test_front_without_own_entries_is_the_end(people, db_session, gcode):  # noqa: F811
    _, c = people
    a = await _add(c["owner"], gcode)
    n = await _add(c["intruder"], gcode, front=True)
    assert await _order(db_session) == [a, n]


@pytest.mark.parametrize(
    "stuck", [{"state": QueueState.FAILED}, {"hold_reason": "over_budget"}], ids=["failed", "held"]
)
async def test_failed_and_held_places_are_not_jumped_into(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    stuck,
):
    _, c = people
    old = await _add(c["intruder"], gcode)
    await _set(db_session, old, **stuck)
    a = await _add(c["owner"], gcode)
    n = await _add(c["intruder"], gcode, front=True)
    assert await _order(db_session) == [old, a, n]
    r = await c["intruder"].patch(f"/api/queue/{n}", json={"position": 1})
    assert r.status_code == 403
    assert await _order(db_session) == [old, a, n]


async def test_admin_front_is_the_head(people, db_session, gcode):  # noqa: F811
    _, c = people
    a = await _add(c["owner"], gcode)
    n = await _add(c["admin"], gcode, front=True)
    assert await _order(db_session) == [n, a]


async def test_ext_front_keeps_others_places(people, db_session, gcode):  # noqa: F811
    w, c = people
    a = await _add(c["owner"], gcode)
    w.client = c["intruder"]
    r = await c["intruder"].post(
        "/api/ext/v2/queue",
        json={"file_id": gcode.id, "front": True},
        headers=await w.key("queue"),
    )
    assert r.status_code == 201, r.text
    assert await _order(db_session) == [a, r.json()["id"]]
