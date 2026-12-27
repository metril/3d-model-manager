"""Deleting a printer keeps its print history, under the printer's saved name."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime

import anyio
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import archives as archives_api
from app.config import get_settings
from app.models import Model, Printer, PrintJob, SpoolUsage
from app.models.enums import ArchiveResult, PrintJobState, PrintSource, SpoolUsageSource
from app.models.library import Print, Revision
from app.models.printing import PrintArchive
from app.services import camera_state, layer_timelapse
from app.services.archive import archive_job
from app.services.redis_pool import get_sync_redis
from app.tasks import archive as archive_tasks
from app.tasks import media as media_tasks
from app.tasks.base import sync_session
from tests.test_archives_api import _archive, _printer

pytestmark = pytest.mark.usefixtures("library_root", "printer_enabled")


async def _history(db: AsyncSession, owner_id: int | None):
    """A printer with one finished, archived run (photo, usage, project)."""
    from app.models.inventory import Spool
    from app.models.projects import Project

    printer = await _printer(db, "Garage")
    model = Model(slug="kept", name="Kept")
    project = Project(name="proj", created_by_user_id=owner_id)
    spool = Spool(material_type="PLA", label_weight_g=1000)
    db.add_all([model, project, spool])
    await db.commit()
    arc = await _archive(db, printer, model=model, blobs=True)
    job = await db.get(PrintJob, arc.print_job_id)
    job.created_by_user_id = owner_id
    arc.created_by_user_id = owner_id
    arc.project_id = project.id
    arc.photos = [{"filename": "p.jpg", "blob": "a" * 64, "kind": "photo"}]
    run = await db.scalar(select(Print).where(Print.print_job_id == job.id))
    run.source = PrintSource.AUTO
    run.archive_id, run.printer_id, run.printer_name = arc.id, printer.id, printer.name
    run.printed_at = datetime.now(UTC)
    job.finished_at = datetime.now(UTC)
    db.add(
        SpoolUsage(
            spool_id=spool.id, print_job_id=job.id, grams=5, source=SpoolUsageSource.THREE_MF
        )
    )
    await db.commit()
    return printer, model, project, spool, arc


async def _revision(db: AsyncSession, model: Model) -> Revision:
    rev = Revision(model_id=model.id, number=1, dir_name="rev-001")
    db.add(rev)
    await db.commit()
    return rev


async def test_delete_keeps_history(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession, admin_user
) -> None:
    c = authenticated_client
    printer, model, project, spool, arc = await _history(db_session, admin_user.id)
    pid, job_id = printer.id, arc.print_job_id
    before = {
        "stats": (await c.get("/api/stats/printers")).json(),
        "project": (await c.get(f"/api/projects/{project.id}")).json(),
    }
    frames = layer_timelapse.frames_dir(get_settings(), pid, job_id)
    frames.mkdir(parents=True)

    assert (await c.delete(f"/api/printers/{pid}")).status_code == 204
    assert not frames.exists()

    job = (await c.get(f"/api/print-jobs/{job_id}")).json()
    assert (job["printer_id"], job["printer_name"]) == (None, "Garage")
    assert [j["id"] for j in (await c.get("/api/print-jobs")).json()] == [job_id]
    assert (await c.get(f"/api/print-jobs?printer_id={pid}")).json() == []
    [row] = (await c.get("/api/archives")).json()
    assert (row["printer_id"], row["printer_name"]) == (None, "Garage")
    assert row["photos"][0]["filename"] == "p.jpg"
    [run] = (await c.get(f"/api/archives/{arc.id}/runs")).json()
    assert (run["printer_id"], run["printer_name"]) == (None, "Garage")
    [printed] = (await c.get(f"/api/models/{model.id}/prints")).json()
    assert printed["printer_deleted"] is True
    [stat] = (await c.get("/api/stats/printers")).json()
    assert stat == {**before["stats"][0], "printer_id": None}
    [group] = (await c.get("/api/stats/failures")).json()["by_printer"] or [None]
    assert group is None  # nothing failed
    assert (await c.get(f"/api/projects/{project.id}")).json() == before["project"]
    usage = (await c.get(f"/api/spools/{spool.id}")).json()["usage"]
    assert [(u["print_job_id"], u["archive_id"]) for u in usage] == [(job_id, arc.id)]
    assert (await c.patch(f"/api/archives/{arc.id}", json={"notes": "n"})).status_code == 200


@pytest.mark.parametrize("own", [True, False])
async def test_non_admin_sees_only_their_own_deleted_printer_runs(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_user,
    make_user,
    make_group,
    login_as,
    own,
) -> None:
    user = await make_user("viewer", username="printer_user")
    printer, model, project, _spool, arc = await _history(
        db_session, user.id if own else admin_user.id
    )
    await make_group(
        "g",
        permissions=["printers:print"],
        members=[user],
        printer_access={printer.id: (True, False, False)},
    )
    assert (await authenticated_client.delete(f"/api/printers/{printer.id}")).status_code == 204
    c = await login_as(user)
    n = 1 if own else 0
    assert len((await c.get("/api/archives")).json()) == n
    assert len((await c.get("/api/print-jobs")).json()) == n
    assert len((await c.get(f"/api/models/{model.id}/prints")).json()) == n
    assert len((await c.get("/api/stats/printers")).json()) == n
    trend = (await c.get("/api/stats/filament-trends")).json()
    assert len(trend) == n
    status = 200 if own else 404
    assert (await c.get(f"/api/print-jobs/{arc.print_job_id}")).status_code == status
    assert (await c.get(f"/api/archives/{arc.id}")).status_code == status


async def test_reprint_of_a_deleted_printers_run_asks_for_a_printer(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_user,
    seed_file,
    monkeypatch,
) -> None:
    printer, _m, _p, _s, arc = await _history(db_session, admin_user.id)
    arc.est_filament = [{"filament_id": 1, "tray": 2}]
    job = await db_session.get(PrintJob, arc.print_job_id)
    model_file = await seed_file(_m, await _revision(db_session, _m), "a.gcode.3mf", b"3mf")
    job.file_id = model_file.id
    await db_session.commit()
    assert (await authenticated_client.delete(f"/api/printers/{printer.id}")).status_code == 204
    seen: dict = {}

    async def plan(db, settings, client, ctx, body, *, auto_pick=True):
        seen.update(body=body, auto_pick=auto_pick)
        from fastapi import HTTPException

        raise HTTPException(418, "stop")

    monkeypatch.setattr(archives_api, "build_plan", plan)
    r = await authenticated_client.post(f"/api/archives/{arc.id}/reprint")
    assert r.status_code == 418, r.text
    assert seen["auto_pick"] is False
    assert seen["body"].printer_id is None and seen["body"].overrides == {}


async def test_run_finished_just_before_deletion_is_still_archived(
    db_session: AsyncSession, admin_user
) -> None:
    job = PrintJob(
        printer_id=None,
        printer_name="Garage",
        state=PrintJobState.FINISHED,
        created_by_user_id=admin_user.id,
    )
    db_session.add(job)
    await db_session.commit()

    def run() -> None:
        with sync_session() as s:
            archive_job(s, get_settings(), job.id, ArchiveResult.COMPLETED)

    await anyio.to_thread.run_sync(run)
    arc = await db_session.scalar(select(PrintArchive).where(PrintArchive.print_job_id == job.id))
    assert arc is not None
    printed = await db_session.scalar(select(Print).where(Print.print_job_id == job.id))
    assert (printed.printer_id, printed.printer_name) == (None, "Garage")
    assert await db_session.scalar(select(Printer.id)) is None


async def test_media_survives_deleting_before_archiving(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession, admin_user, monkeypatch
) -> None:
    settings = get_settings()
    printer = await _printer(db_session, "Garage")
    pid = printer.id
    job = PrintJob(printer_id=pid, state=PrintJobState.FINISHED, created_by_user_id=admin_user.id)
    db_session.add(job)
    await db_session.commit()
    r = get_sync_redis(settings.redis_url)
    r.set(camera_state.job_frame_key(pid, job.id), b"jpeg", ex=600)
    r.set(camera_state.frame_key(pid), b"live", ex=600)
    frames = layer_timelapse.frames_dir(settings, pid, job.id)
    frames.mkdir(parents=True)
    (frames / "000001.jpg").write_bytes(b"jpeg")

    assert (await authenticated_client.delete(f"/api/printers/{pid}")).status_code == 204
    assert not r.keys(f"printer:{pid}:*")

    queued: list[int] = []
    monkeypatch.setattr(media_tasks.assemble_layer_timelapse, "delay", queued.append)
    monkeypatch.setattr(layer_timelapse, "stitch", lambda src, n, out: bool(out.write_bytes(b"v")))

    def run() -> None:
        with sync_session() as s:
            archive_job(s, settings, job.id, ArchiveResult.COMPLETED)
        archive_tasks._snapshot_and_schedule_timelapse(settings, job.id)
        media_tasks.assemble_layer_timelapse(queued[0])

    await anyio.to_thread.run_sync(run)
    arc = await db_session.scalar(select(PrintArchive).where(PrintArchive.print_job_id == job.id))
    assert arc.snapshot_blob and arc.timelapse_blob and arc.timelapse_frames == 1
    assert not layer_timelapse.frames_dir(settings, layer_timelapse.NO_PRINTER, job.id).exists()


def test_kept_frames_nobody_used_are_swept() -> None:
    settings = get_settings()
    old = layer_timelapse.frames_dir(settings, layer_timelapse.NO_PRINTER, 1)
    new = layer_timelapse.frames_dir(settings, layer_timelapse.NO_PRINTER, 2)
    for d in (old, new):
        d.mkdir(parents=True)
    past = time.time() - layer_timelapse.FRAMES_TTL_S - 60
    os.utime(old, (past, past))
    layer_timelapse.sweep_kept(settings)
    assert not old.exists() and new.exists()


async def test_dashboard_and_spool_detail_name_only_visible_prints(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_user,
    make_user,
    login_as,
) -> None:
    _p, model, _proj, spool, arc = await _history(db_session, admin_user.id)
    db_session.add(Print(model_id=model.id, printer_name="by hand", printed_at=datetime.now(UTC)))
    await db_session.commit()

    async def seen(c: httpx.AsyncClient) -> tuple[set, list]:
        recent = (await c.get("/api/stats")).json()["recent_prints"]
        usage = (await c.get(f"/api/spools/{spool.id}")).json()["usage"]
        return {p["printer_name"] for p in recent}, [
            (u["archive_id"], u["model_name"], u["grams"]) for u in usage
        ]

    assert await seen(authenticated_client) == ({"Garage", "by hand"}, [(arc.id, "Kept", 5.0)])
    other = await login_as(await make_user("viewer", username="outsider"))
    # served from the same totals cache, filtered per caller
    assert await seen(other) == ({"by hand"}, [(None, None, 5.0)])
