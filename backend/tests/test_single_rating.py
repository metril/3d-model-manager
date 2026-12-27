"""One rating per run: verdict clear/round-trip, PATCH parity, run removal."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Model
from app.models.enums import ArchiveResult, ArchiveVerdict, PrintQuality, PrintResult
from app.models.library import Print
from app.models.printing import PrintArchive
from tests.test_archives_api import _archive, _fold_run, _printer, _two_run_archive

pytestmark = pytest.mark.usefixtures("library_root")


async def _setup(db: AsyncSession, **kw):
    p = await _printer(db, "p")
    m = Model(slug="m", name="M", print_count=1)
    db.add(m)
    await db.commit()
    arc = await _archive(db, p, model=m, **kw)
    run = (
        await db.execute(select(Print).where(Print.print_job_id == arc.print_job_id))
    ).scalar_one()
    return arc.id, run.id, m


async def _state(db: AsyncSession, arc_id: int, run_id: int):
    db.expire_all()
    return await db.get(PrintArchive, arc_id), await db.get(Print, run_id)


async def test_bad_mirrors_quality_and_clear_restores(authenticated_client, db_session):
    arc_id, run_id, _ = await _setup(db_session)
    c = authenticated_client
    r = await c.post(
        f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": "spaghetti"}
    )
    assert r.status_code == 200 and r.json()["result"] == "failed"
    arc, run = await _state(db_session, arc_id, run_id)
    assert run.quality == PrintQuality.REJECT and run.failure_reason == "spaghetti"
    assert run.result == PrintResult.FAIL
    # absent reason keeps, blank removes
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad"})
    assert (await _state(db_session, arc_id, run_id))[1].failure_reason == "spaghetti"
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": " "})
    assert (await _state(db_session, arc_id, run_id))[1].failure_reason is None
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": "x"})
    # clear
    r = await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": None})
    assert r.status_code == 200 and r.json()["result"] == "completed"
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict is None and arc.user_verdict_source is None
    assert arc.verdict_at is None and arc.verdict_by_user_id is None
    assert arc.result_override is None and arc.confirm_requested is False
    assert run.quality is None and run.failure_reason is None
    assert run.result == PrintResult.SUCCESS
    # Undo round-trip: re-post bad with the reason
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": "x"})
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict == ArchiveVerdict.BAD and run.failure_reason == "x"


async def test_good_keeps_manual_override_and_removes_reason(authenticated_client, db_session):
    arc_id, run_id, _ = await _setup(db_session, result=ArchiveResult.COMPLETED)
    arc = await db_session.get(PrintArchive, arc_id)
    arc.result_override = ArchiveResult.FAILED
    run = await db_session.get(Print, run_id)
    run.failure_reason = "spaghetti"
    await db_session.commit()
    c = authenticated_client
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "good"})
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.result_override == ArchiveResult.FAILED and run.quality == PrintQuality.GOOD
    assert run.failure_reason is None
    # clear on a manual-override archive leaves the override (verdict wasn't bad)
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": None})
    assert (await _state(db_session, arc_id, run_id))[0].result_override == ArchiveResult.FAILED


async def test_rebad_with_reason_keeps_manual_override(authenticated_client, db_session):
    arc_id, run_id, _ = await _setup(db_session, result=ArchiveResult.COMPLETED)
    c = authenticated_client
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad"})
    arc = await db_session.get(PrintArchive, arc_id)
    arc.result_override = ArchiveResult.CANCELED
    await db_session.commit()
    await c.post(f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": "x"})
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.result_override == ArchiveResult.CANCELED and run.failure_reason == "x"


async def test_reprint_keeps_old_run_rating(authenticated_client, db_session):
    from datetime import UTC, datetime

    from app.models import PrintJob
    from app.services.archive import _append_run

    arc_id, run_id, _ = await _setup(db_session)
    await authenticated_client.post(
        f"/api/archives/{arc_id}/verdict", json={"verdict": "bad", "failure_reason": "oops"}
    )
    arc = await db_session.get(PrintArchive, arc_id)
    old_job = await db_session.get(PrintJob, arc.print_job_id)
    job = PrintJob(
        printer_id=old_job.printer_id,
        state=old_job.state,
        started_at=datetime(2026, 2, 1, tzinfo=UTC),
    )
    db_session.add(job)
    await db_session.flush()
    await db_session.run_sync(lambda s: _append_run(s, arc, job))
    await db_session.commit()
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict is None and arc.result_override is None
    assert run.quality == PrintQuality.REJECT and run.failure_reason == "oops"
    assert run.result == PrintResult.FAIL


async def test_patch_quality_current_run_routes_through_verdict(authenticated_client, db_session):
    arc_id, run_id, _ = await _setup(db_session)
    c = authenticated_client
    r = await c.patch(f"/api/prints/{run_id}", json={"quality": "reject", "failure_reason": "warp"})
    assert r.status_code == 200 and r.json()["result"] == "fail"
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict == ArchiveVerdict.BAD and arc.result_override == ArchiveResult.FAILED
    assert run.failure_reason == "warp"
    # reason-only keeps verdict untouched; clearing via quality null
    r = await c.patch(f"/api/prints/{run_id}", json={"quality": None})
    assert r.json()["quality"] is None and r.json()["result"] == "success"
    arc, run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict is None and arc.result_override is None and run.failure_reason is None
    # combined with an explicit result: result wins on the run
    r = await c.patch(f"/api/prints/{run_id}", json={"quality": "good", "result": "partial"})
    assert r.json()["quality"] == "good" and r.json()["result"] == "partial"
    assert (await _state(db_session, arc_id, run_id))[0].user_verdict == ArchiveVerdict.GOOD


async def test_patch_quality_older_run_only_stores_label(authenticated_client, db_session):
    arc_id, run_id, m = await _setup(db_session)
    arc = await db_session.get(PrintArchive, arc_id)
    old_job = await _fold_run(db_session, await _printer(db_session, "q"), arc, m)
    old = (
        await db_session.execute(select(Print).where(Print.print_job_id == old_job))
    ).scalar_one()
    r = await authenticated_client.patch(f"/api/prints/{old.id}", json={"quality": "reject"})
    assert r.status_code == 200 and r.json()["quality"] == "reject"
    arc, _run = await _state(db_session, arc_id, run_id)
    assert arc.user_verdict is None


async def test_patch_forbidden_names_action(member_client, admin_user, db_session):
    row = Print(source="auto", created_by_user_id=admin_user.id)
    db_session.add(row)
    await db_session.commit()
    r = await member_client.patch(f"/api/prints/{row.id}", json={"quality": "good"})
    assert r.status_code == 403 and r.json()["detail"].endswith("or an admin can edit it.")
    assert "this print" in r.json()["detail"]


async def test_delete_latest_run_restores_previous_rating(authenticated_client, db_session):
    p = await _printer(db_session, "p")
    m = Model(slug="m", name="M", print_count=2)
    db_session.add(m)
    await db_session.commit()
    arc_id, latest_job, old_job = await _two_run_archive(db_session, p, m)
    old = (
        await db_session.execute(select(Print).where(Print.print_job_id == old_job))
    ).scalar_one()
    old.quality = PrintQuality.REJECT
    await db_session.commit()
    old_id = old.id
    latest = (
        await db_session.execute(select(Print).where(Print.print_job_id == latest_job))
    ).scalar_one()
    r = await authenticated_client.delete(f"/api/prints/{latest.id}")
    assert r.status_code == 204
    db_session.expire_all()
    arc = await db_session.get(PrintArchive, arc_id)
    assert arc.user_verdict == ArchiveVerdict.BAD and arc.result_override == ArchiveResult.FAILED
    assert (await db_session.get(Print, old_id)).result == PrintResult.FAIL
