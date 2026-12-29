"""Print archive endpoints (P2): history of finished printer runs.

Archives on printers the caller cannot see are 404 (never 403), and stay
listable when the printer feature flag is off (history outlives the flag).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (
    AuthContext,
    require_owner_or_admin,
    require_perm,
    require_session,
    visible_jobs,
)
from app.config import Settings, get_settings
from app.db import get_db
from app.models import AuditLog, File, Model, Printer, PrintJob
from app.models.enums import ArchiveResult, BlobFormat, VerdictSource
from app.models.library import Blob, Print, Revision
from app.models.printing import PrintArchive
from app.schemas.archives import (
    ArchiveOut,
    ArchivePatchIn,
    ArchiveRunOut,
    LatestRunOut,
    PhotoOut,
    VerdictIn,
)
from app.schemas.library import TagIdsIn, TagRef
from app.schemas.print_flow import PlanIn, PlanOut
from app.schemas.prints import PrintOut
from app.services import archive_confirm, library, ownership
from app.services import prints as prints_svc
from app.services import tags as tags_svc
from app.services.archive import archive_path
from app.services.archive_blobs import unlink_all
from app.services.print_plan import build_plan
from app.services.redis_pool import get_async_redis

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/archives", tags=["archives"])


def archive_select() -> Any:
    return (
        select(PrintArchive, PrintJob, Printer, Model, Print)
        .join(PrintJob, PrintJob.id == PrintArchive.print_job_id)
        .outerjoin(Printer, Printer.id == PrintJob.printer_id)
        .outerjoin(Model, Model.id == PrintArchive.model_id)
        .outerjoin(Print, Print.print_job_id == PrintArchive.print_job_id)
        .options(selectinload(Print.material))
    )


def archive_out(row: Any) -> ArchiveOut:
    a, job, printer, model, run = row
    return ArchiveOut(
        id=a.id,
        print_job_id=a.print_job_id,
        printer_id=job.printer_id,
        printer_name=printer.name if printer else job.printer_name or "",
        origin=job.origin,
        subtask_name=job.subtask_name,
        model_id=a.model_id,
        model_slug=model.slug if model else None,
        model_name=model.name if model else None,
        revision_id=a.revision_id,
        result=a.result_override or a.result,
        recorded_result=a.result,
        result_override=a.result_override,
        notes=a.notes,
        tags=list(a.tags or []),
        confirm_requested=a.confirm_requested,
        confirm_expires_at=a.confirm_expires_at,
        user_verdict=a.user_verdict,
        user_verdict_source=a.user_verdict_source,
        verdict_at=a.verdict_at,
        verdict_by_user_id=a.verdict_by_user_id,
        photos=[
            PhotoOut(
                filename=p["filename"],
                kind=p.get("kind", "photo"),
                uploaded_by=p.get("uploaded_by"),
                at=p.get("at"),
            )
            for p in (a.photos or [])
        ],
        duration_s=a.duration_s,
        est_filament=a.est_filament,
        plate=a.plate,
        fetch_state=a.fetch_state,
        fetch_error=a.fetch_error,
        has_thumbnail=a.thumbnail_blob is not None,
        has_file=a.archive_blob is not None,
        has_snapshot=a.snapshot_blob is not None,
        has_timelapse=a.timelapse_blob is not None,
        has_source=a.source_blob is not None,
        source_name=a.source_name,
        source_linked=a.source_linked,
        has_f3d=a.f3d_blob is not None,
        f3d_name=a.f3d_name,
        media_note=a.media_note,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=a.created_at,
        created_by_user_id=a.created_by_user_id,
        run_count=a.run_count,
        latest_run=LatestRunOut(
            id=run.id,
            outcome=a.result_override or a.result,
            finished_at=job.finished_at,
            duration_s=a.duration_s,
            total_cost=run.total_cost,
        )
        if run
        else None,
        run=PrintOut.from_model(
            run, model_slug=model.slug if model else None, model_name=model.name if model else None
        )
        if run
        else None,
    )


async def stamp_archives(db: AsyncSession, ctx: AuthContext, rows: list[Any]) -> list[ArchiveOut]:
    """``archive_out`` for every row, with ``can_edit`` and the owner's name."""
    outs = [archive_out(r) for r in rows]
    names = await ownership.usernames(db, [r[1].created_by_user_id for r in rows])
    for out, row in zip(outs, rows, strict=True):
        job = row[1]
        out.can_edit = can_write(ctx, job)
        out.created_by_username = names.get(job.created_by_user_id)
    return outs


async def _get_visible(db: AsyncSession, ctx: AuthContext, archive_id: int) -> Any:
    stmt = archive_select().where(PrintArchive.id == archive_id)
    visible = visible_jobs(ctx)
    if visible is not None:
        stmt = stmt.where(visible)
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "archive not found")
    return row


async def _with_tag_refs(db: AsyncSession, outs: list[ArchiveOut]) -> list[ArchiveOut]:
    refs = await tags_svc.refs_for(db, "archive", [o.id for o in outs])
    for o in outs:
        o.tag_refs = refs.get(o.id, [])
    return outs


@router.get("", response_model=list[ArchiveOut])
async def list_archives(
    printer: int | None = None,
    result: ArchiveResult | None = None,
    model: int | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    confirm_pending: bool = False,
    mine: bool = False,
    tags: Annotated[list[int] | None, Query()] = None,
    tag_mode: tags_svc.TagMode = "any",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[ArchiveOut]:
    stmt = archive_select()
    visible = visible_jobs(ctx)
    if visible is not None:
        stmt = stmt.where(visible)
    if printer is not None:
        stmt = stmt.where(PrintJob.printer_id == printer)
    if result is not None:
        stmt = stmt.where(
            func.coalesce(PrintArchive.result_override, PrintArchive.result) == result
        )
    if model is not None:
        stmt = stmt.where(PrintArchive.model_id == model)
    if from_ is not None:
        stmt = stmt.where(
            PrintArchive.created_at >= datetime(from_.year, from_.month, from_.day, tzinfo=UTC)
        )
    if to is not None:
        end = datetime(to.year, to.month, to.day, tzinfo=UTC) + timedelta(days=1)
        stmt = stmt.where(PrintArchive.created_at < end)
    if confirm_pending:
        stmt = stmt.where(
            PrintArchive.confirm_requested.is_(True), PrintArchive.user_verdict.is_(None)
        )
    if mine:
        stmt = stmt.where(PrintJob.created_by_user_id == ctx.user.id)
    if tags:
        stmt = stmt.where(tags_svc.tag_filter("archive", PrintArchive.id, tags, tag_mode))
    stmt = stmt.order_by(PrintArchive.created_at.desc(), PrintArchive.id.desc())
    rows = (await db.execute(stmt.limit(limit).offset(offset))).all()
    return await _with_tag_refs(db, await stamp_archives(db, ctx, rows))


def require_print_access(ctx: AuthContext, job: PrintJob) -> None:
    """``printers:print`` + the printer's print ACL; once the printer is
    deleted there is no ACL, so admin or the job's owner."""
    if job.printer_id is None:
        require_owner_or_admin(ctx, job.created_by_user_id, "change", "print")
    else:
        ctx.require_printer(job.printer_id, "print")


def can_write(ctx: AuthContext, job: PrintJob) -> bool:
    """Whether ``require_writer`` would pass."""
    if ownership.owns(ctx, job.created_by_user_id):
        return True
    if job.created_by_user_id is not None or job.printer_id is None:
        return False
    acl = ctx.printer_acl.get(job.printer_id)
    return ctx.can("printers:print") and acl is not None and acl.can_print


def require_writer(ctx: AuthContext, job: PrintJob) -> None:
    """Admin or the print's owner. A print nobody owns (started outside the app)
    may also be rated and annotated with ``require_print_access``."""
    if ctx.is_admin or job.created_by_user_id is not None:
        ownership.require_edit(ctx, job.created_by_user_id, "print", "edit")
    else:
        require_print_access(ctx, job)


@router.patch("/{archive_id}", response_model=ArchiveOut)
async def patch_archive(
    archive_id: int,
    body: ArchivePatchIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> ArchiveOut:
    arc, job, printer, _m, run = await _get_visible(db, ctx, archive_id)
    require_writer(ctx, job)
    fields = body.model_fields_set
    if "notes" in fields:
        arc.notes = (body.notes or "").strip() or None
    if "tags" in fields:
        seen: list[str] = []
        for t in body.tags or []:
            t = t.strip()[:40]
            if t and t not in seen:
                seen.append(t)
        if len(seen) > 20:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "at most 20 tags")
        arc.tags = seen
    if "result_override" in fields:
        # Overriding to the recorded result is the same as clearing it.
        new = None if body.result_override == arc.result else body.result_override
        if new != arc.result_override:
            db.add(
                AuditLog(
                    user_id=ctx.user.id,
                    created_by_user_id=ctx.user.id,
                    printer_id=job.printer_id,
                    action="archive.result_override",
                    payload={
                        "archive_id": arc.id,
                        "from": arc.result_override,
                        "to": new,
                        "recorded": arc.result,
                    },
                )
            )
            arc.result_override = new
            archive_confirm.sync_run_result(arc, run)
    model_changed = False
    if "model_id" in fields or "revision_id" in fields:
        model_changed = await _set_model(db, ctx, arc, job, body)
    await db.commit()
    if model_changed:
        await anyio.to_thread.run_sync(
            lambda: _resync_sources(archive_id, settings, clear_linked=True)
        )
    row = await _get_visible(db, ctx, archive_id)
    return (await _with_tag_refs(db, await stamp_archives(db, ctx, [row])))[0]


async def _set_model(
    db: AsyncSession,
    ctx: AuthContext,
    arc: PrintArchive,
    job: PrintJob,
    body: ArchivePatchIn,
) -> bool:
    """Link (or unlink) the archive's model; returns True when it changed.

    Omitted fields keep their current value; ``model_id: null`` unlinks. The
    revision is cleared only when the model changes, and is validated against
    the effective model (404 for a missing/trashed model, 422 for a revision of
    another model). Every run row of the archive (``prints.archive_id``, plus
    the latest job's legacy row) moves with it, and each model's
    ``print_count`` changes by the rows actually moved. ``print_jobs.origin``
    is left alone."""
    fields = body.model_fields_set
    await db.execute(select(PrintArchive.id).where(PrintArchive.id == arc.id).with_for_update())
    await db.refresh(arc)
    old_id, old_rev = arc.model_id, arc.revision_id
    new_id = body.model_id if "model_id" in fields else old_id
    changed_model = new_id != old_id
    new_rev = body.revision_id if "revision_id" in fields else (None if changed_model else old_rev)
    if new_id is None and new_rev is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "revision_id needs a model")
    if new_id is not None and (changed_model or new_rev != old_rev):
        model = await db.get(Model, new_id)
        if model is None or model.deleted_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"model {new_id} not found")
        if new_rev is not None:
            rev = await db.get(Revision, new_rev)
            if rev is None or rev.model_id != new_id or rev.deleted_at:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "revision does not belong to model"
                )
    if (old_id, old_rev) == (new_id, new_rev):
        return False
    arc.model_id, arc.revision_id = new_id, new_rev
    if changed_model:
        rows = (
            await db.execute(
                select(Print.id, Print.model_id)
                .where(or_(Print.archive_id == arc.id, Print.print_job_id == job.id))
                .with_for_update()
            )
        ).all()
        moved: dict[int | None, int] = {}
        for _rid, mid in rows:
            moved[mid] = moved.get(mid, 0) + 1
        if rows:
            await db.execute(
                update(Print).where(Print.id.in_([r[0] for r in rows])).values(model_id=new_id)
            )
        for mid, n in moved.items():
            if mid is not None and mid != new_id:
                await db.execute(
                    update(Model)
                    .where(Model.id == mid)
                    .values(print_count=func.greatest(Model.print_count - n, 0))
                )
        if new_id is not None:
            gained = len(rows) - moved.get(new_id, 0)
            if gained:
                await db.execute(
                    update(Model)
                    .where(Model.id == new_id)
                    .values(print_count=Model.print_count + gained)
                )
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            printer_id=job.printer_id,
            action="archive.link_model",
            payload={
                "archive_id": arc.id,
                "job_id": job.id,
                "from": old_id,
                "to": new_id,
                "revision_id": new_rev,
            },
        )
    )
    return changed_model


def _resync_sources(archive_id: int, settings: Settings, clear_linked: bool) -> None:
    """After a model change: drop a source taken from the old model, then fill
    empty slots from the new one. Best effort -- never fails the PATCH."""
    from app.services import archive_sources
    from app.tasks.base import sync_session

    try:
        with sync_session() as s:
            arc = s.get(PrintArchive, archive_id)
            if arc is None:
                return
            if clear_linked and arc.source_linked:
                archive_sources.clear(s, settings, arc, "source")
            archive_sources.link_from_model(s, settings, arc, explicit=True)
            s.commit()
    except Exception:
        logger.exception("source resync failed for archive %s", archive_id)


@router.put("/{archive_id}/tags", response_model=list[TagRef])
async def set_archive_tags(
    archive_id: int,
    body: TagIdsIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[TagRef]:
    """Replace the archive's relational tag set (same write rule as PATCH)."""
    _arc, job, printer, _m, _run = await _get_visible(db, ctx, archive_id)
    require_writer(ctx, job)
    return await tags_svc.set_entity_tags(db, "archive", archive_id, body.tag_ids)


@router.delete(
    "/{archive_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("admin"))],
)
async def delete_archive(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    arc, job, _p, _m, _r = await _get_visible(db, ctx, archive_id)
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            printer_id=job.printer_id,
            action="archive.delete",
            payload={"archive_id": arc.id, "print_job_id": arc.print_job_id},
        )
    )
    paths = await prints_svc.delete_archive_full(db, arc, settings)
    await db.commit()
    await anyio.to_thread.run_sync(unlink_all, paths)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{archive_id}/verdict", response_model=ArchiveOut)
async def post_verdict(
    archive_id: int,
    body: VerdictIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ArchiveOut:
    arc, job, printer, _m, run = await _get_visible(db, ctx, archive_id)
    require_writer(ctx, job)
    archive_confirm.apply_verdict(
        arc,
        run,
        body.verdict,
        VerdictSource(body.source),
        ctx.user.id,
        failure_reason=(
            body.failure_reason
            if "failure_reason" in body.model_fields_set
            else archive_confirm.KEEP
        ),
    )
    await db.commit()
    row = await _get_visible(db, ctx, archive_id)
    return (await _with_tag_refs(db, await stamp_archives(db, ctx, [row])))[0]


@router.get("/{archive_id}/runs", response_model=list[ArchiveRunOut])
async def list_runs(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[ArchiveRunOut]:
    """Every run of the archive, newest first."""
    arc = (await _get_visible(db, ctx, archive_id))[0]
    rows = (
        await db.scalars(
            select(Print)
            .where(Print.archive_id == archive_id)
            .order_by(Print.printed_at.desc(), Print.id.desc())
        )
    ).all()
    return [
        ArchiveRunOut(
            id=r.id,
            archive_id=archive_id,
            print_job_id=r.print_job_id,
            printer_id=r.printer_id,
            printer_name=r.printer_name,
            started_at=r.started_at,
            finished_at=r.finished_at,
            printed_at=r.printed_at,
            outcome=r.result,
            duration_min=r.duration_min,
            filament_g=r.filament_g,
            filament_cost=r.filament_cost,
            machine_cost=r.machine_cost,
            wear_cost=r.wear_cost,
            energy_cost=r.energy_cost,
            total_cost=r.total_cost,
            is_latest=r.print_job_id == arc.print_job_id,
        )
        for r in rows
    ]


@router.get("/{archive_id}", response_model=ArchiveOut)
async def get_archive(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ArchiveOut:
    row = await _get_visible(db, ctx, archive_id)
    return (await _with_tag_refs(db, await stamp_archives(db, ctx, [row])))[0]


async def _serve(
    row: Any, blob: str | None, ext: str, media_type: str, settings: Settings, filename: str | None
) -> FileResponse:
    if blob is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available")
    path = archive_path(settings, blob, ext)
    if not await anyio.to_thread.run_sync(path.exists):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available")
    return FileResponse(path, media_type=media_type, filename=filename)


@router.get("/{archive_id}/thumbnail")
async def get_thumbnail(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    row = await _get_visible(db, ctx, archive_id)
    return await _serve(row, row[0].thumbnail_blob, "png", "image/png", settings, None)


@router.get("/{archive_id}/snapshot")
async def get_snapshot(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    row = await _get_visible(db, ctx, archive_id)
    return await _serve(row, row[0].snapshot_blob, "jpg", "image/jpeg", settings, None)


_TIMELAPSE_MEDIA_TYPES = {
    BlobFormat.MP4: "video/mp4",
    BlobFormat.AVI: "video/x-msvideo",
}


@router.get("/{archive_id}/timelapse")
async def get_timelapse(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    row = await _get_visible(db, ctx, archive_id)
    blob_hash = row[0].timelapse_blob
    if blob_hash is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available")
    blob = await db.get(Blob, blob_hash)
    if blob is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available")
    media_type = _TIMELAPSE_MEDIA_TYPES.get(blob.format, "application/octet-stream")
    return await _serve(row, blob_hash, blob.format.value, media_type, settings, None)


@router.get("/{archive_id}/file")
async def get_file(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    row = await _get_visible(db, ctx, archive_id)
    name = (row[1].subtask_name or f"archive-{archive_id}").replace("/", "_")
    return await _serve(
        row,
        row[0].archive_blob,
        "gcode.3mf",
        "application/octet-stream",
        settings,
        f"{name}.gcode.3mf",
    )


@router.post(
    "/{archive_id}/reprint",
    response_model=PlanOut,
    dependencies=[Depends(require_perm("printers:print"))],
)
async def reprint_archive(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> PlanOut:
    """Rebuild a print plan for a finished archive's run (P5 Task 7):
    re-uses the job's own sent file when it's still in the library, else
    falls back to any library ``File`` sharing the archived 3MF's blob hash
    (the job's file may since have been deleted/replaced) -- 409 when
    neither exists. Filament overrides come from the archive's own
    ``est_filament[].tray`` so the same AMS mapping is proposed again.
    """
    arc, job, _printer, _model, _run = await _get_visible(db, ctx, archive_id)
    if job.printer_id is not None:
        ctx.require_printer(job.printer_id, "print")

    file_id: int | None = job.file_id
    if file_id is not None and await library.get_live_file(db, file_id) is None:
        file_id = None  # trashed since: another copy may do
    if file_id is None and arc.archive_blob is not None:
        file = await db.scalar(
            select(File)
            .join(Revision, Revision.id == File.revision_id)
            .where(File.blob_hash == arc.archive_blob, Revision.deleted_at.is_(None))
            .limit(1)
        )
        file_id = file.id if file is not None else None
    if file_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "archived file is not in the library")

    # Tray numbers belong to the printer that ran it: none to reuse once deleted.
    overrides = {
        row["filament_id"]: row["tray"]
        for row in (arc.est_filament or [])
        if job.printer_id is not None
        and row.get("filament_id") is not None
        and row.get("tray") is not None
    }
    body = PlanIn(file_id=file_id, plate=arc.plate, printer_id=job.printer_id, overrides=overrides)
    client = get_async_redis(settings.redis_url)
    try:
        # A deleted printer: the person chooses, nothing is picked for them.
        return await build_plan(
            db, settings, client, ctx, body, auto_pick=job.printer_id is not None
        )
    finally:
        await client.aclose()
