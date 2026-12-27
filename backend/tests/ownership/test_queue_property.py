"""Whatever a member does with their own entries, on no printer does anyone
else's entry end up behind more of that member's entries than before, counting
what could still run once everything is released."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.models import Printer, PrintRecipe
from app.models.enums import Fanout, QueueState, ReviewState
from app.models.library import PrintQueueEntry
from tests.ownership.test_foreign import gcode  # noqa: F401  (fixture)
from tests.ownership.test_owned import people  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")

# These never print again (a failed one only by a retry).
_DEAD = (QueueState.DONE, QueueState.DISPATCHED, QueueState.FAILED)


async def _rows(db) -> list[PrintQueueEntry]:
    q = select(PrintQueueEntry).order_by(PrintQueueEntry.position)
    rows = list((await db.scalars(q.execution_options(populate_existing=True))).all())
    await db.commit()
    return rows


async def _targets(db) -> dict[int, int | None]:
    """recipe id -> the printer it names."""
    q = select(PrintRecipe.id, PrintRecipe.target_printer_id)
    out = dict((await db.execute(q)).all())
    await db.commit()
    return out


def _ahead(rows, targets, member: int, printers: list[int], retried: int | None):
    """``(printer, other's entry) -> how many of member's entries that could run
    there are ahead of it``."""
    out = {}
    for p in printers:
        mine = 0
        for e in rows:
            if (e.printer_id or targets.get(e.recipe_id)) not in (None, p):
                continue
            if e.created_by_user_id == member:
                mine += e.state not in _DEAD or e.id == retried
            elif e.state not in (QueueState.DONE, QueueState.DISPATCHED):
                out[p, e.id] = mine
    return out


def _later() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


@pytest.mark.parametrize("seed", range(12))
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
    base = await w.recipe()
    recipes = {}
    for who in members:
        row = await w.add(
            PrintRecipe(
                name=who,
                printer_profile_id=base.printer_profile_id,
                process_profile_id=base.process_profile_id,
                filament_profile_ids=[],
                bed_type="textured_plate",
                options={},
                fanout=Fanout.SINGLE,
                created_by_user_id=ids[who],
            )
        )
        recipes[who] = row.id

    async def add(who: str, **extra) -> int:
        body = {"file_id": gcode.id, "printer_id": rng.choice([None, None, *printers]), **extra}
        r = await clients[who].post("/api/queue", json=body)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    kinds = ["ready"] * 5 + ["done", "dispatched", "failed", "held", "scheduled", "pending", "hold"]
    for _ in range(14):
        who = rng.choice([*members, *members, "admin"])
        row = await db_session.get(PrintQueueEntry, await add(who))
        kind = rng.choice(kinds)
        if kind in ("done", "dispatched", "failed"):
            row.state = QueueState(kind)
        elif kind == "held":
            row.hold_reason = "over_budget"
        elif kind == "scheduled":
            row.scheduled_at = datetime.now(UTC) + timedelta(hours=1)
        elif kind == "pending":
            row.review_state = ReviewState.PENDING
        elif kind == "hold":
            row.manual_start = True
        if who in members and row.printer_id is None and rng.random() < 0.5:
            row.recipe_id = recipes[who]
        await db_session.commit()

    actions = ["front", "front_hold", "front_later", "move", "move", "move", "release", "start"]
    actions += ["approve", "schedule", "unschedule", "hold", "retry", "retarget"]
    for _ in range(40):
        who = rng.choice(members)
        client = clients[who]
        before, was_to = await _rows(db_session), await _targets(db_session)
        mine = [e for e in before if e.created_by_user_id == ids[who]]
        action = rng.choice(actions)
        retried = None
        if action.startswith("front") or not mine:
            extra = {
                "front_hold": {"manual_start": True},
                "front_later": {"scheduled_at": _later()},
            }
            await add(who, front=True, **extra.get(action, {}))
        elif action == "retarget":
            r = await client.patch(
                f"/api/recipes/{recipes[who]}",
                json={"target_printer_id": rng.choice([None, *printers])},
            )
            assert r.status_code == 200, r.text
        else:
            e = rng.choice(mine)
            url = f"/api/queue/{e.id}"
            position = {"position": rng.randint(1, len(before))}
            if action == "move":
                r = await client.patch(url, json=position)
            elif action in ("release", "hold"):
                body = {"manual_start": action == "hold"}
                r = await client.patch(url, json=body | (position if rng.random() < 0.5 else {}))
            elif action == "schedule":
                r = await client.patch(url, json={"scheduled_at": _later()} | position)
            elif action == "unschedule":
                r = await client.post(f"{url}/cancel-schedule")
            elif action == "approve":
                r = await clients["admin"].post(f"{url}/review", json={"action": "approve"})
                if e.review_state == ReviewState.PENDING:
                    assert r.status_code == 200, r.text
            else:
                retried = e.id if action == "retry" else None
                r = await client.post(f"{url}/{action}")
            assert r.status_code in (200, 403, 409, 422), (action, r.text)
        after, now_to = await _rows(db_session), await _targets(db_session)
        was = _ahead(before, was_to, ids[who], printers, retried)
        now = _ahead(after, now_to, ids[who], printers, retried)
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


@pytest.mark.parametrize("dead", ["done", "dispatched", "failed"])
@pytest.mark.parametrize("how", ["release", "unschedule"])
async def test_a_dead_place_is_never_taken(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    dead,
    how,
):
    _, clients = people
    me = clients["intruder"]

    async def add(client, **body) -> dict:
        r = await client.post("/api/queue", json={"file_id": gcode.id, **body})
        assert r.status_code == 201, r.text
        return r.json()

    first = await add(me)
    row = await db_session.get(PrintQueueEntry, first["id"])
    row.state = QueueState(dead)
    await db_session.commit()
    other = await add(clients["owner"])
    extra = {"manual_start": True} if how == "release" else {"scheduled_at": _later()}
    new = await add(me, front=True, **extra)
    assert new["swap_group"] is None
    url = f"/api/queue/{new['id']}"
    if how == "release":
        assert (await me.patch(url, json={"position": 1})).status_code == 403
        await me.patch(url, json={"manual_start": False})
    else:
        await me.post(f"{url}/cancel-schedule")
    assert [e.id for e in await _rows(db_session)] == [first["id"], other["id"], new["id"]]


async def test_retargeting_a_recipe_goes_to_the_back(
    people,  # noqa: F811
    db_session,
    gcode,  # noqa: F811
    printer_row,
):
    w, clients = people
    me = clients["intruder"]
    w.owner = await w.db.get(type(w.owner), (await me.get("/api/auth/me")).json()["id"])
    recipe = await w.recipe()

    async def add(client) -> int:
        r = await client.post("/api/queue", json={"file_id": gcode.id})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    mine = await add(me)
    theirs = await add(clients["owner"])
    for entry_id in (mine, theirs):
        (await db_session.get(PrintQueueEntry, entry_id)).recipe_id = recipe.id
    await db_session.commit()
    r = await me.patch(f"/api/recipes/{recipe.id}", json={"target_printer_id": printer_row.id})
    assert r.status_code == 200, r.text
    assert [e.id for e in await _rows(db_session)] == [theirs, mine]
