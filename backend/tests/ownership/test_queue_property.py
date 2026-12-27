"""Whatever a member does with their own entries, on no printer does anyone
else's entry end up behind more of that member's entries than before."""

from __future__ import annotations

import random

import pytest
from sqlalchemy import select, text

from app.models import Printer
from app.models.enums import QueueState
from app.models.library import PrintQueueEntry
from tests.ownership.test_foreign import gcode  # noqa: F401  (fixture)
from tests.ownership.test_owned import people  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")


async def _rows(db) -> list[PrintQueueEntry]:
    q = select(PrintQueueEntry).order_by(PrintQueueEntry.position)
    rows = list((await db.scalars(q.execution_options(populate_existing=True))).all())
    await db.commit()
    return rows


def _ahead(rows, member: int, printers: list[int]) -> dict[tuple[int, int], int]:
    """``(printer, other's entry) -> how many of member's entries that could run
    there are ahead of it``."""
    out = {}
    for p in printers:
        mine = 0
        for e in rows:
            if e.printer_id not in (None, p):
                continue
            if e.created_by_user_id == member:
                mine += 1
            else:
                out[p, e.id] = mine
    return out


@pytest.mark.parametrize("seed", range(8))
async def test_members_never_overtake(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    printer_row,
    seed,
):
    w, clients = people
    rng = random.Random(seed)
    second = await w.add(
        Printer(name="P2", kind=printer_row.kind, host="10.0.0.2", serial="S2", access_code_enc="x")
    )
    printers = [printer_row.id, second.id]
    await db_session.execute(
        text(
            "INSERT INTO printer_access (group_id, printer_id, can_print, can_control,"
            " requires_review) SELECT id, :p, true, true, false FROM groups WHERE name = 'all'"
        ),
        {"p": second.id},
    )
    await db_session.commit()
    ids = {
        name: (await clients[name].get("/api/auth/me")).json()["id"]
        for name in ("owner", "intruder", "admin")
    }
    members = ["owner", "intruder"]

    async def add(who: str, **extra) -> None:
        target = rng.choice([None, None, *printers])
        body = {"file_id": gcode.id, "printer_id": target, **extra}
        r = await clients[who].post("/api/queue", json=body)
        assert r.status_code == 201, r.text

    for _ in range(9):
        await add(rng.choice([*members, "admin"]), manual_start=rng.random() < 0.2)
    for row in await _rows(db_session):
        roll = rng.random()
        if roll < 0.15:
            row.state = QueueState.FAILED
        elif roll < 0.25:
            row.hold_reason = "over_budget"
        db_session.add(row)
    await db_session.commit()

    for _ in range(25):
        who = rng.choice(members)
        before = await _rows(db_session)
        mine = [e for e in before if e.created_by_user_id == ids[who]]
        action = rng.choice(["front", "move", "move", "move", "schedule", "start", "retry"])
        client = clients[who]
        if action == "front" or not mine:
            await add(who, front=True, manual_start=rng.random() < 0.2)
        else:
            e = rng.choice(mine)
            url = f"/api/queue/{e.id}"
            if action == "move":
                r = await client.patch(url, json={"position": rng.randint(1, len(before))})
            elif action == "schedule":
                r = await client.patch(url, json={"manual_start": rng.random() < 0.5})
            else:
                r = await client.post(f"{url}/{action}")
            assert r.status_code in (200, 403, 409), (action, r.text)
        after = await _rows(db_session)
        was = _ahead(before, ids[who], printers)
        now = _ahead(after, ids[who], printers)
        worse = {k: (was[k], now[k]) for k in was if k in now and now[k] > was[k]}
        assert not worse, (action, who, worse)


@pytest.mark.parametrize("who,ahead", [("intruder", False), ("admin", True)])
async def test_new_target_goes_to_the_back(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    printer_row,
    who,
    ahead,
):
    """Choosing another printer for an entry whose printer was deleted."""
    _, clients = people

    async def add(client) -> int:
        r = await client.post("/api/queue", json={"file_id": gcode.id})
        return r.json()["id"]

    mine = await add(clients["intruder"])
    other = await add(clients["owner"])
    row = await db_session.get(PrintQueueEntry, mine)
    row.state, row.hold_reason = QueueState.HELD, "printer_deleted"
    await db_session.commit()
    r = await clients[who].patch(f"/api/queue/{mine}", json={"printer_id": printer_row.id})
    if r.status_code == 403:  # only the entry's owner changes its printer
        r = await clients["intruder"].patch(
            f"/api/queue/{mine}", json={"printer_id": printer_row.id}
        )
        ahead = False
    assert r.status_code == 200, r.text
    order = [e.id for e in await _rows(db_session)]
    assert order == ([mine, other] if ahead else [other, mine])


async def test_swaps_stay_within_a_target(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    printer_row,
):
    _, clients = people
    me, other = clients["intruder"], clients["owner"]

    async def add(client, **body) -> dict:
        r = await client.post("/api/queue", json={"file_id": gcode.id, **body})
        assert r.status_code == 201, r.text
        return r.json()

    pinned = await add(me, printer_id=printer_row.id)
    theirs = await add(other)
    anywhere = await add(me)
    assert pinned["swap_group"] != anywhere["swap_group"]
    r = await me.patch(f"/api/queue/{anywhere['id']}", json={"position": 1})
    assert r.status_code == 403
    front = await add(me, front=True)
    order = [e.id for e in await _rows(db_session)]
    assert order == [pinned["id"], theirs["id"], front["id"], anywhere["id"]]
