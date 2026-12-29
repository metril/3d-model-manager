"""Standalone slice jobs (``POST /files/{id}/slice``) and the shared cancel
plumbing used by both them and the queue's ``cancel-slice``.

A ``SliceJob`` is a slice with no queue entry/printer: ``app.tasks.slicing.
slice_job`` runs the same ``slice_source`` core as the queue's ``slice_file``
and stores the ``.gcode.3mf`` on the source file's revision.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from datetime import timedelta

import anyio
from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Blob, File, Model, PrintRecipe, Revision, SliceJob
from app.schemas.slice_overrides import require_base, slice_options_for
from app.schemas.slicing import SliceJobIn, SliceJobOut
from app.services import file_settings as file_settings_service
from app.services import library
from app.services.bed_fit import guard_plate_index, guard_recipe_fit
from app.services.mcp_guard import current_origin, deny_over_mcp
from app.services.permissions import PrinterAcl
from app.services.queue import SLICEABLE_FORMATS
from app.services.server_config import get_server_config
from app.services.slicer_client import client_from_config

logger = logging.getLogger(__name__)

ACTIVE_STATES = ("queued", "running")
# Over MCP, per person, across all keys and connections.
MCP_MAX_ACTIVE = 2
MCP_MAX_PER_HOUR = 20
_HOUR = timedelta(hours=1)


async def job_out(db: AsyncSession, job: SliceJob) -> SliceJobOut:
    file = await db.get(File, job.file_id)
    revision = await db.get(Revision, file.revision_id) if file is not None else None
    out = SliceJobOut.model_validate(job, from_attributes=True)
    out.model_id = revision.model_id if revision is not None else None
    model = await db.get(Model, revision.model_id) if revision is not None else None
    out.model_slug = model.slug if model is not None else None
    out.file_name = file.rel_path.rsplit("/", 1)[-1] if file is not None else None
    return out


async def require_slice_access(
    db: AsyncSession, file_id: int, *, user_id: int, is_admin: bool
) -> None:
    """A slice job adds its output to the model, so only the model's owner or
    an admin may start one. Queueing and printing (which slice on dispatch)
    don't come through here. An unknown file is left to ``create_job``'s 404."""
    if is_admin:
        return
    file = await library.get_live_file(db, file_id)
    if file is None:
        return
    revision = await library.get_revision_or_404(db, file.revision_id)
    model = await db.get(Model, revision.model_id)
    if model is None or model.created_by_user_id != user_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "only the model's owner or an admin can slice it; you can still print or queue it",
        )


async def require_mcp_start(
    db: AsyncSession,
    file_id: int,
    printer_id: int | None,
    *,
    user_id: int,
    printer_acl: Mapping[int, PrinterAcl],
) -> int | None:
    """Over MCP: only the person's own models (no admin bypass) and only a
    printer they may print on. Returns the model id of the file."""
    if printer_id is not None:
        acl = printer_acl.get(printer_id)
        if acl is None or not acl.can_print:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"no access to printer {printer_id}: leave printer_id out, or use a printer "
                "you may print on",
            )
    file = await library.get_live_file(db, file_id)
    if file is None:
        return None  # ``create_job`` answers 404
    revision = await library.get_revision_or_404(db, file.revision_id)
    model = await db.get(Model, revision.model_id)
    if model is None or model.created_by_user_id != user_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "you can only slice files of your own models; this model is someone else's",
        )
    return model.id


async def _check_mcp_limits(db: AsyncSession, user_id: int) -> None:
    """429 over the limits. Takes a per-person lock that lasts until the caller
    commits its new row, so parallel calls are counted one after another."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"mcp-slice:{user_id}", 0)))
    )
    mine = (SliceJob.created_by_user_id == user_id, SliceJob.via != "app")
    active = await db.scalar(
        select(func.count()).select_from(SliceJob).where(*mine, SliceJob.state.in_(ACTIVE_STATES))
    )
    if active >= MCP_MAX_ACTIVE:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"{MCP_MAX_ACTIVE} of your slices are still running: wait until one ends "
            "(get_slice) or cancel_slice one",
            headers={"Retry-After": "60"},
        )
    recent = await db.scalar(
        select(func.count())
        .select_from(SliceJob)
        .where(*mine, SliceJob.created_at > func.now() - _HOUR)
    )
    if recent >= MCP_MAX_PER_HOUR:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"at most {MCP_MAX_PER_HOUR} slices an hour: try again later, or slice in the app",
            headers={"Retry-After": "600"},
        )


async def create_job(
    db: AsyncSession,
    settings: Settings,
    file_id: int,
    payload: SliceJobIn,
    user_id: int,
    *,
    pipeline_id: int | None = None,
    options: dict | None = None,
) -> SliceJobOut:
    origin = current_origin()
    if origin.via != "app" and pipeline_id is not None:
        deny_over_mcp()  # a pipeline's steps can queue the result
    if not (await get_server_config(db, settings)).slicer_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "slicer_disabled")
    file = await library.get_live_file(db, file_id)
    if file is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {file_id} not found")
    base = require_base(payload.base, payload.recipe_id, payload.file_settings)
    recipe = await db.get(PrintRecipe, payload.recipe_id) if payload.recipe_id is not None else None
    if payload.recipe_id is not None and recipe is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"recipe {payload.recipe_id} not found")
    blob = await db.get(Blob, file.blob_hash)
    if blob is None or blob.format not in SLICEABLE_FORMATS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "file is not in a format the slicer can accept"
        )
    await guard_plate_index(db, file, payload.plate)
    options = slice_options_for(base, payload.overrides, options)
    if payload.printer_id is not None:
        options = {**(options or {}), "printer_id": payload.printer_id}
    if recipe is not None and not payload.force:
        await guard_recipe_fit(db, recipe, file, options, settings, payload.plate)
    if base == "file":
        await file_settings_service.require_usable(
            db,
            settings,
            file,
            recipe.printer_profile_id if recipe is not None else None,
            payload.printer_id,
            payload.overrides.explicit() if payload.overrides is not None else None,
        )
    if origin.via != "app":
        await _check_mcp_limits(db, user_id)  # holds the lock until the commit below
    await library.hold_live_file(db, file_id)
    job_id = uuid.uuid4()
    job = SliceJob(
        id=job_id,
        file_id=file_id,
        recipe_id=payload.recipe_id,
        plate=payload.plate,
        pipeline_id=pipeline_id,
        options=options or None,
        state="queued",
        celery_id=str(job_id),
        created_by_user_id=user_id,
        **asdict(origin),
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    from app.tasks.slicing import slice_job

    # Explicit task id == job id (like `app.services.jobs.create_job`) so
    # cancel can revoke it without a post-dispatch write racing the worker.
    try:
        slice_job.apply_async(args=[str(job_id)], task_id=str(job_id))
    except Exception as exc:  # broker down: don't leave a row queued forever
        logger.warning("could not enqueue slice job %s: %s", job_id, exc)
        await db.execute(
            update(SliceJob)
            .where(SliceJob.id == job_id, SliceJob.state == "queued")
            .values(state="failed", error="could not enqueue slice job")
        )
        await db.commit()
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "could not enqueue slice job"
        ) from exc
    return await job_out(db, job)


async def get_job(db: AsyncSession, job_id: uuid.UUID) -> SliceJob:
    job = await db.get(SliceJob, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"slice job {job_id} not found")
    return job


async def get_job_out(db: AsyncSession, job_id: uuid.UUID) -> SliceJobOut:
    job = await get_job(db, job_id)
    return await job_out(db, job)


async def stop_slice(
    db: AsyncSession, settings: Settings, sidecar_job_id: str, task_id: str | None
) -> None:
    """Best-effort: kill the sidecar's CLI for `sidecar_job_id` and revoke the
    Celery task. The caller has already moved the DB row out of its active
    state, so a worker that still finishes discards its result."""
    killed = False
    client = client_from_config(await get_server_config(db, settings))
    if client is not None:
        try:
            killed = await anyio.to_thread.run_sync(client.cancel, sidecar_job_id)
        except Exception as exc:  # noqa: BLE001 -- DB state already wins; never 500
            logger.warning("sidecar cancel of %s failed: %s", sidecar_job_id, exc)
        finally:
            client.close()
    if task_id:
        from app.tasks.celery_app import celery_app

        try:
            # No sidecar job to kill => the task is queued or stuck: hard-stop.
            await anyio.to_thread.run_sync(
                lambda: celery_app.control.revoke(task_id, terminate=not killed, signal="SIGTERM")
            )
        except Exception as exc:  # broker blip: the DB state already wins
            logger.warning("revoke of %s failed: %s", task_id, exc)


async def cancel_job(db: AsyncSession, settings: Settings, job_id: uuid.UUID) -> SliceJobOut:
    from app.tasks.slicing import slice_job_sidecar_id

    job = await get_job(db, job_id)
    # Conditional UPDATE: only the caller that actually flips an active row
    # stops the slice; a worker finishing concurrently wins or loses cleanly.
    res = await db.execute(
        update(SliceJob)
        .where(SliceJob.id == job_id, SliceJob.state.in_(ACTIVE_STATES))
        .values(state="cancelled", error="cancelled")
    )
    await db.commit()
    if res.rowcount:
        await stop_slice(db, settings, slice_job_sidecar_id(job.id), job.celery_id)
    await db.refresh(job)
    return await job_out(db, job)
