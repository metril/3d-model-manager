"""``POST /api/admin/ownership/assign``."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import AuditLog, PrintJob
from app.models.enums import PrintJobOrigin, PrintJobState
from app.models.inventory import Spool
from app.models.kprofiles import SpoolKProfile
from app.models.library import Print
from app.schemas.admin import OwnedType
from app.services import ownership_admin

URL = "/api/admin/ownership/assign"


@pytest.fixture
async def team(make_user, login_as, authenticated_client):
    old, new = await make_user("member"), await make_user("member")
    return old, new, await login_as(old), await login_as(new), authenticated_client


async def _spool(db, owner_id: int | None) -> Spool:
    row = Spool(material_type="PLA", created_by_user_id=owner_id)
    db.add(row)
    await db.commit()
    return row


def test_every_type_is_handled():
    assert set(OwnedType.__args__) == set(ownership_admin.TYPES)


async def test_hand_over_moves_the_right_to_edit(team, db_session, printer_row):
    old, new, old_c, new_c, admin = team
    spool = await _spool(db_session, old.id)
    k = SpoolKProfile(
        spool_id=spool.id,
        printer_id=printer_row.id,
        extruder=0,
        nozzle_diameter=Decimal("0.4"),
        k_value=Decimal("0.02"),
        created_by_user_id=old.id,
    )
    db_session.add(k)
    await db_session.commit()
    body = {"type": "spools", "from_user": old.id, "to_user": new.id}

    r = await admin.post(URL, json={**body, "dry_run": True})
    assert r.json() == {"type": "spools", "count": 1, "dry_run": True}
    await db_session.refresh(spool)
    assert spool.created_by_user_id == old.id

    assert (await admin.post(URL, json=body)).json()["count"] == 1
    for row in (spool, k):
        await db_session.refresh(row)
        assert row.created_by_user_id == new.id
    url = f"/api/spools/{spool.id}"
    assert (await new_c.patch(url, json={"brand": "x"})).status_code == 200
    assert (await old_c.patch(url, json={"brand": "y"})).status_code == 403
    log = await db_session.scalar(select(AuditLog).where(AuditLog.action == "ownership.assign"))
    assert log.payload["count"] == 1 and log.payload["to_user"] == new.id


async def test_ownerless_items_and_selected_ids(team, db_session):
    old, new, *_, admin = team
    orphan, theirs = await _spool(db_session, None), await _spool(db_session, old.id)
    body = {"type": "spools", "from_user": None, "to_user": new.id}
    assert (await admin.post(URL, json=body)).json()["count"] == 1
    await db_session.refresh(orphan)
    assert orphan.created_by_user_id == new.id
    body = {"type": "spools", "ids": [orphan.id, theirs.id], "to_user": new.id}
    assert (await admin.post(URL, json=body)).json()["count"] == 1  # one was theirs already


@pytest.mark.parametrize("kind", sorted(ownership_admin.TYPES))
async def test_every_type_runs(team, kind):
    old, new, *_, admin = team
    r = await admin.post(URL, json={"type": kind, "from_user": old.id, "to_user": new.id})
    assert r.status_code == 200, r.text


async def test_refusals(team, db_session):
    old, new, old_c, _, admin = team
    body = {"type": "spools", "from_user": old.id, "to_user": new.id}
    assert (await old_c.post(URL, json=body)).status_code == 403
    assert (await admin.post(URL, json={**body, "to_user": 999999})).status_code == 404
    assert (await admin.post(URL, json={"type": "spools", "to_user": new.id})).status_code == 422
    assert (await admin.post(URL, json={**body, "ids": [1]})).status_code == 422
    new.is_active = False
    db_session.add(new)
    await db_session.commit()
    assert (await admin.post(URL, json=body)).status_code == 409


async def test_job_rows_follow_history_not_prints(team, db_session):
    old, new, *_, admin = team
    job = PrintJob(
        origin=PrintJobOrigin.EXTERNAL,
        subtask_name="j",
        state=PrintJobState.FINISHED,
        created_by_user_id=old.id,
    )
    db_session.add(job)
    await db_session.commit()
    logged = Print(print_job_id=job.id, source="auto", created_by_user_id=old.id)
    manual = Print(source="manual", created_by_user_id=old.id)
    db_session.add_all([logged, manual])
    await db_session.commit()
    body = {"from_user": old.id, "to_user": new.id}

    assert (await admin.post(URL, json={"type": "prints", **body})).json()["count"] == 1
    await db_session.refresh(logged)
    assert logged.created_by_user_id == old.id
    assert (await admin.post(URL, json={"type": "print_history", **body})).json()["count"] == 1
    for row in (job, logged, manual):
        await db_session.refresh(row)
        assert row.created_by_user_id == new.id
