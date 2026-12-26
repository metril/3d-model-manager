"""The per-blob processing pipeline driver (SPEC "Processing pipeline";
Global Constraints "Pipeline shape" / "Pipeline jobs" / "Failure semantics").

``PIPELINE_STEPS`` is the format-keyed step order (Global Constraints table,
verbatim); ``next_step`` walks it. Each step is a Celery task registered with
``@pipeline_step("<name>")`` into ``STEP_TASKS``, keyed by the bare step name
(matching ``PIPELINE_STEPS`` entries, NOT Celery's dotted task name). Task 2
registers no real steps -- ``extract_metadata``/``convert_to_glb``/
``optimize_glb``/``render_thumb``/``extract_embedded_thumbs`` land in Tasks
3-6, each calling straight into ``run_step`` (this module's shared runner)
from a task body that just resolves its own ``StepFn`` closure.

``enqueue_step_sync``/``start_pipeline_sync`` are deliberately a NO-OP for a
step name that isn't (yet) in ``STEP_TASKS``: Task 2 ships the real
``PIPELINE_STEPS`` table before any of its steps are implemented, so e.g. an
STL upload resolves ``next_step`` to ``"extract_metadata"`` well before Task
3 registers that name -- without this guard, every real upload would crash
dispatching a step nothing has implemented yet (SPEC Task 2 Accept: uploading
any file works end-to-end with the store job followed by "(empty or stubbed)
pipeline dispatch"). Once a task lands, its name simply starts resolving and
the pipeline picks up from wherever it last stopped.

Dispatch failures from ``enqueue_step_sync`` (including, under the test
suite's eager Celery mode, the dispatched step's own body raising) are
best-effort and never propagate to the caller -- mirroring
``services.jobs._publish``'s reasoning: the caller here is always mid-
pipeline (``start_pipeline_sync`` right after a store job just committed
``done``, or ``run_step``'s own tail right after marking the CURRENT step
``done``), so a problem dispatching the NEXT step must never bubble up and
retroactively flip that already-settled, unrelated job back to ``failed``.
Contrast this with ``services.jobs.retry_job``'s pipeline-step branch, where
the caller IS the thing being retried -- there, a dispatch failure is exactly
what the caller (a human clicking retry) needs to see.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import subprocess
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import trimesh
from celery import Task
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.config import Settings, get_settings
from app.models import (
    AssemblyThumb,
    Blob,
    BlobMeta,
    BlobParts,
    Derivative,
    File,
    Job,
    Model,
    Revision,
)
from app.models.enums import (
    BlobFormat,
    BlobKind,
    DerivativeKind,
    DerivativeStatus,
    PartsStatus,
)
from app.pipeline import (
    convert,
    gcode_meta,
    meshload,
    plates3mf,
    render,
    slicedmeta,
    threemf_colour,
    thumbs,
)
from app.pipeline import parts as parts_mod
from app.services import blob_parts, derivatives, jobs
from app.services.redis_pool import get_sync_redis
from app.services.storage_config import resolve_backend_sync
from app.storage.base import StorageBackend
from app.tasks import base
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

# Global Constraints "Pipeline shape": per-blob step order, keyed by format.
PIPELINE_STEPS: dict[BlobFormat, tuple[str, ...]] = {
    BlobFormat.STL: ("extract_metadata", "convert_to_glb", "optimize_glb", "render_thumb"),
    BlobFormat.OBJ: ("extract_metadata", "convert_to_glb", "optimize_glb", "render_thumb"),
    BlobFormat.THREEMF: (
        "extract_metadata",
        "extract_embedded_thumbs",
        "convert_to_glb",
        "optimize_glb",
        "render_thumb",
        "extract_parts",
    ),
    BlobFormat.GCODE_3MF: ("extract_metadata", "extract_embedded_thumbs"),
    BlobFormat.GCODE: ("extract_metadata",),
    BlobFormat.STEP: (
        "convert_to_glb",
        "extract_metadata",
        "optimize_glb",
        "render_thumb",
        "extract_parts",
    ),
    BlobFormat.IGES: ("convert_to_glb", "extract_metadata", "optimize_glb", "render_thumb"),
    BlobFormat.PNG: ("render_thumb",),
    BlobFormat.JPG: ("render_thumb",),
    BlobFormat.WEBP: ("render_thumb",),
    # R13c: doc kinds never enter the GLB/thumb pipeline.
    BlobFormat.PDF: ("render_thumb",),
    BlobFormat.MD: (),
    BlobFormat.TXT: (),
    BlobFormat.DOCX: (),
    BlobFormat.OTHER: (),
}

# Populated by @pipeline_step("<name>"); keyed by bare step name.
STEP_TASKS: dict[str, Task] = {}

# Global Constraints "Failure semantics": I/O retries 3x exponential backoff,
# transient errors only -- NOT StorageKeyNotFound/parse errors, which are
# deterministic and retrying them would just waste time before the same
# failure. Tests monkeypatch the delays to zeros.
TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (OSError, ConnectionError)
TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (1.0, 4.0, 16.0)

# Formats that produce a `glb` derivative (Global Constraints "Pipeline
# shape" table): shared by `extract_metadata`'s CAD-vs-native-mesh branch
# below and `maybe_enqueue_assembly_sync`'s readiness check.
_MESH_FORMATS = (BlobFormat.STL, BlobFormat.OBJ, BlobFormat.THREEMF)
_CAD_FORMATS = (BlobFormat.STEP, BlobFormat.IGES)


class UnsupportedBlobError(Exception):
    """Raised by a step's ``StepFn`` when the blob is a format/shape the
    tool can never handle (Global Constraints "Failure semantics":
    format-can't-ever -> derivative ``status="unsupported"``, job ``done``).
    Derivative bookkeeping stays inside the step function; ``run_step`` only
    maps this to the ``"unsupported"`` outcome and proceeds as if the step
    succeeded.
    """


StepOutcome = Literal["done", "skipped", "unsupported"]
StepFn = Callable[[SyncSession, Settings, StorageBackend, Blob], StepOutcome]


# CPU steps (STEP conversion, renders, extraction) can legitimately run for
# hours on big models; the default 1h task limit would hard-kill them.
PIPELINE_SOFT_TIME_LIMIT_S = 3 * 3600
PIPELINE_TIME_LIMIT_S = PIPELINE_SOFT_TIME_LIMIT_S + 900
PIPELINE_STALE_AFTER_S = PIPELINE_TIME_LIMIT_S + 900
PIPELINE_REAP_INTERVAL_S = 600


def pipeline_step(name: str, **options) -> Callable[[Callable[[str, str], None]], Task]:
    """Decorator registering a Celery task body under
    ``app.tasks.pipeline.<name>`` (Celery's dotted task name) and, keyed by
    the bare ``name``, in ``STEP_TASKS`` (what ``enqueue_step_sync``/
    ``retry_job`` dispatch through). The wrapped function's signature is the
    task body itself: ``(job_id: str, blob_hash: str) -> None`` -- Global
    Constraints "Pipeline jobs" task-args convention -- and is expected to
    call ``run_step`` with its own ``StepFn``.
    """

    def decorator(fn: Callable[[str, str], None]) -> Task:
        task = celery_app.task(
            name=f"app.tasks.pipeline.{name}",
            soft_time_limit=PIPELINE_SOFT_TIME_LIMIT_S,
            time_limit=PIPELINE_TIME_LIMIT_S,
            **options,
        )(fn)
        STEP_TASKS[name] = task
        return task

    return decorator


def next_step(fmt: BlobFormat, after: str | None) -> str | None:
    """The step that should run next for ``fmt``, given the name of the last
    completed step (``after``). ``after=None`` means "give me the first
    step". Returns ``None`` when there's nothing left to run: past the end of
    ``fmt``'s steps, ``fmt`` has no steps at all, or ``after`` isn't one of
    ``fmt``'s step names.
    """
    steps = PIPELINE_STEPS.get(fmt, ())
    if after is None:
        return steps[0] if steps else None
    try:
        index = steps.index(after)
    except ValueError:
        return None
    return steps[index + 1] if index + 1 < len(steps) else None


def _dispatch_best_effort_sync(
    session: SyncSession, job: Job, dispatch: Callable[[], object]
) -> None:
    """Run ``dispatch()`` (an ``apply_async`` call), absorbing any exception
    it raises rather than propagating it. Shared by ``enqueue_step_sync`` and
    ``maybe_enqueue_assembly_sync`` below -- both dispatch from deep inside
    ``run_step``'s tail, right after some OTHER, unrelated job's row was just
    committed to a terminal state, so a dispatch failure for the NEXT thing
    must never bubble up and retroactively flip that back to failed (see the
    module docstring's "Dispatch failures" section).
    """
    try:
        dispatch()
    except Exception as exc:
        session.refresh(job)
        if job.state == jobs.STATE_QUEUED:
            # The task body never got to run at all (a real broker-dispatch
            # failure) -- nothing else will ever mark this row, so it must
            # not strand `queued` forever.
            jobs.mark_failed(session, str(job.id), f"dispatch failed: {exc}")
        else:
            # Eager-mode test run: the task's own body already drove its job
            # to a terminal state (failed, typically) through its own
            # exception handling before re-raising here. That's the correct,
            # final word on ITS row -- nothing to do.
            logger.warning(
                "job %s (type %s) raised during dispatch; its own terminal state stands",
                job.id,
                job.type,
                exc_info=True,
            )


def enqueue_step_sync(session: SyncSession, *, step: str, blob_hash: str, file_id: int) -> None:
    """Create a queued ``jobs`` row for ``step`` and dispatch its Celery
    task -- a no-op if ``step`` has no registered task yet (see module
    docstring). Best-effort dispatch (see ``_dispatch_best_effort_sync``).
    """
    task = STEP_TASKS.get(step)
    if task is None:
        return

    job = jobs.create_job_sync(
        session, id=uuid.uuid4(), type=step, subject_type="file", subject_id=file_id
    )
    _dispatch_best_effort_sync(
        session, job, lambda: task.apply_async(args=[str(job.id), blob_hash], task_id=str(job.id))
    )


def start_pipeline_sync(session: SyncSession, *, blob_hash: str, file_id: int) -> None:
    """Enqueue the first pipeline step for a freshly-stored blob, if its
    format has any steps at all.
    """
    blob = session.get(Blob, blob_hash)
    if blob is None:
        return
    if blob.format == BlobFormat.THREEMF:
        _fill_file_source_meta(session, get_settings(), blob, file_id)
    step = next_step(blob.format, None)
    if step is not None:
        enqueue_step_sync(session, step=step, blob_hash=blob_hash, file_id=file_id)


def requeue_missing_sync(session: SyncSession, settings: Settings, blob_hash: str) -> bool:
    """Rebuild a blob's derivatives whose rows say ``ok`` but whose files are
    gone (e.g. only the database was restored). Resetting those rows is the
    claim: of any number of concurrent callers one queues the pipeline."""
    rows = session.execute(
        select(Derivative.id, Derivative.kind).where(
            Derivative.blob_hash == blob_hash, Derivative.status == DerivativeStatus.OK
        )
    ).all()
    missing = [
        i for i, kind in rows if not derivatives.derivative_path(settings, blob_hash, kind).exists()
    ]
    if not missing:
        return False
    file_id = session.scalar(
        select(File.id)
        .where(File.blob_hash == blob_hash, File.verified_at.is_not(None))
        .order_by(File.id)
        .limit(1)
    )
    if file_id is None:  # nothing to rebuild from
        return False
    claimed = session.execute(
        update(Derivative)
        .where(Derivative.id.in_(missing), Derivative.status == DerivativeStatus.OK)
        .values(status=DerivativeStatus.PENDING, error=None)
        .returning(Derivative.id)
    ).all()
    session.commit()
    if claimed:
        start_pipeline_sync(session, blob_hash=blob_hash, file_id=file_id)
    return bool(claimed)


def requeue_missing_blob(blob_hash: str) -> None:
    """``requeue_missing_sync`` for a request: never fails it."""
    try:
        with base.sync_session() as session:
            requeue_missing_sync(session, get_settings(), blob_hash)
    except Exception:
        logger.warning("could not requeue derivatives of %s", blob_hash, exc_info=True)


def requeue_missing_assembly(revision_id: int) -> None:
    """The same for a revision's assembly thumbnail, whose inputs (the blobs'
    GLBs) may be gone too: rebuilding those re-queues it when they finish."""
    try:
        with base.sync_session() as session:
            claimed = session.execute(
                update(AssemblyThumb)
                .where(
                    AssemblyThumb.revision_id == revision_id,
                    AssemblyThumb.status == DerivativeStatus.OK,
                )
                .values(status=DerivativeStatus.PENDING, error=None)
                .returning(AssemblyThumb.revision_id)
            ).all()
            session.commit()
            if not claimed:
                return
            hashes = session.scalars(
                select(File.blob_hash).where(File.revision_id == revision_id).distinct()
            ).all()
            settings = get_settings()
            healed = [requeue_missing_sync(session, settings, h) for h in hashes]
            if not any(healed):
                maybe_enqueue_assembly_for_revision_sync(session, revision_id)
    except Exception:
        logger.warning("could not requeue the assembly of %s", revision_id, exc_info=True)


# Keys a MakerWorld ``source_meta`` may be missing that the 3MF itself carries.
_SOURCE_META_FILL_KEYS = ("description", "author", "design_title")


def _source_meta_incomplete(current: dict | None) -> bool:
    return current is None or (
        isinstance(current, dict) and any(not current.get(k) for k in _SOURCE_META_FILL_KEYS)
    )


def _apply_source_meta(session: SyncSession, where, sm: dict) -> None:
    """Fill ``source_meta`` of the matching files from the 3MF's own metadata: a
    NULL value is set, a non-NULL one only gains missing keys (never overwritten)."""
    for file in session.execute(select(File).where(where)).scalars():
        cur = file.source_meta
        if cur is None:
            file.source_meta = sm
        elif isinstance(cur, dict):
            add = {k: sm[k] for k in _SOURCE_META_FILL_KEYS if sm.get(k) and not cur.get(k)}
            if add:
                file.source_meta = {**cur, **add}


def _fill_file_source_meta(
    session: SyncSession, settings: Settings, blob: Blob, file_id: int
) -> None:
    """A File that dedups onto an already-analysed blob never reaches
    ``_fill_source_meta`` via the pipeline; fill its ``source_meta`` here.
    Best-effort, inside a SAVEPOINT: the caller's session (e.g. a scanner batch)
    is never committed or rolled back. Not-yet-analysed blobs are left to the
    pipeline."""
    try:
        with session.begin_nested():
            meta = session.get(BlobMeta, blob.hash)
            if meta is None or meta.plates_version is None:
                return
            file = session.get(File, file_id)
            if file is None or not _source_meta_incomplete(file.source_meta):
                return
            with (
                derivatives.open_blob_ranged(session, settings, blob.hash) as fh,
                zipfile.ZipFile(fh) as zf,
            ):
                sm = plates3mf.read_3mf_profile_meta(zf)
            if sm is not None:
                _apply_source_meta(session, File.id == file_id, sm)
    except Exception:
        logger.warning("source_meta fill failed for file %s", file_id, exc_info=True)


# Global Constraints "Pipeline shape": the formats whose glb derivative
# `render_assembly_thumb`'s readiness check waits on -- everything else
# (gcode/gcode_3mf/png/jpg/other) never produces a `glb` at all, so it's
# simply excluded from the "every mesh/cad blob is ok" count rather than
# blocking the assembly render forever.
_ASSEMBLY_RELEVANT_FORMATS = _MESH_FORMATS + _CAD_FORMATS


def _revision_mesh_cad_blob_hashes_stmt(revision_id: int):
    """Distinct mesh/cad-format blob hashes for the files in ``revision_id``
    -- the set ``render_assembly_thumb``'s readiness check requires an ``ok``
    ``glb`` derivative for. Shared statement builder: the sync/async
    readiness checks below only differ in how they execute it.
    """
    return (
        select(File.blob_hash)
        .join(Blob, Blob.hash == File.blob_hash)
        .where(File.revision_id == revision_id, Blob.format.in_(_ASSEMBLY_RELEVANT_FORMATS))
        .distinct()
    )


def _ok_glb_count_stmt(blob_hashes: list[str]):
    return select(func.count(Derivative.id)).where(
        Derivative.blob_hash.in_(blob_hashes),
        Derivative.kind == DerivativeKind.GLB,
        Derivative.status == DerivativeStatus.OK,
    )


def _in_flight_assembly_job_stmt(revision_id: int):
    return select(Job.id).where(
        Job.type == "render_assembly_thumb",
        Job.subject_type == "revision",
        Job.subject_id == revision_id,
        Job.state.in_((jobs.STATE_QUEUED, jobs.STATE_RUNNING)),
    )


def _revision_assembly_ready(session: SyncSession, revision_id: int) -> bool:
    """Whether every mesh/cad-format blob among ``revision_id``'s files has
    an ``ok`` ``glb`` derivative -- vacuously true when the revision has no
    mesh/cad content at all (``render_assembly_thumb`` itself then renders
    zero geometry and settles on ``unsupported``, per the interface -- that's
    still a valid, intentional outcome to trigger, not a reason to withhold
    the job).
    """
    blob_hashes = list(session.execute(_revision_mesh_cad_blob_hashes_stmt(revision_id)).scalars())
    if not blob_hashes:
        return True
    ok_count = session.scalar(_ok_glb_count_stmt(blob_hashes))
    return ok_count == len(blob_hashes)


async def _revision_assembly_ready_async(db: AsyncSession, revision_id: int) -> bool:
    """Async twin of ``_revision_assembly_ready`` for the API-side trigger."""
    blob_hashes = list(
        (await db.execute(_revision_mesh_cad_blob_hashes_stmt(revision_id))).scalars()
    )
    if not blob_hashes:
        return True
    ok_count = await db.scalar(_ok_glb_count_stmt(blob_hashes))
    return ok_count == len(blob_hashes)


def _assembly_job_in_flight(session: SyncSession, revision_id: int) -> bool:
    return session.scalar(_in_flight_assembly_job_stmt(revision_id).limit(1)) is not None


async def _assembly_job_in_flight_async(db: AsyncSession, revision_id: int) -> bool:
    return await db.scalar(_in_flight_assembly_job_stmt(revision_id).limit(1)) is not None


def maybe_enqueue_assembly_sync(session: SyncSession, *, blob_hash: str) -> None:
    """Replaces Task 2's no-op ``pipeline_completed_hook`` (SPEC pipeline row
    6): for every DISTINCT revision containing a file of ``blob_hash``, fire
    off ``render_assembly_thumb`` if the revision is ready (see
    ``_revision_assembly_ready``) and doesn't already have one queued/running
    (``_assembly_job_in_flight``). Called from ``run_step``'s tail once a
    blob finishes its OWN last pipeline step -- a blob shared by more than
    one revision can trigger more than one assembly job here, one per
    revision, which is correct: each revision's assembly composition is
    independent.
    """
    revision_ids = session.execute(
        select(File.revision_id).where(File.blob_hash == blob_hash).distinct()
    ).scalars()
    for revision_id in revision_ids:
        maybe_enqueue_assembly_for_revision_sync(session, revision_id)


def maybe_enqueue_assembly_for_revision_sync(session: SyncSession, revision_id: int) -> None:
    """Queue ``render_assembly_thumb`` for ONE revision if it's ready and
    none is already in flight (best-effort dispatch)."""
    if _revision_assembly_ready(session, revision_id) and not _assembly_job_in_flight(
        session, revision_id
    ):
        job = jobs.create_job_sync(
            session,
            id=uuid.uuid4(),
            type="render_assembly_thumb",
            subject_type="revision",
            subject_id=revision_id,
        )
        _dispatch_best_effort_sync(
            session,
            job,
            lambda job=job, revision_id=revision_id: render_assembly_thumb.apply_async(
                args=[str(job.id), revision_id], task_id=str(job.id)
            ),
        )


async def maybe_enqueue_assembly_async(db: AsyncSession, *, revision_id: int) -> None:
    """Async twin of ``maybe_enqueue_assembly_sync``, for the API-side
    triggers (``services.library.create_revision``/``delete_file``) that
    already know which revision changed rather than which blob finished.
    Dispatch failures are absorbed the same way (best-effort) rather than
    propagated: the caller here is always right after its OWN, unrelated
    change (a new revision, a file deletion) already committed successfully
    -- a problem enqueueing the assembly render must never turn that into a
    500.
    """
    if not await _revision_assembly_ready_async(db, revision_id):
        return
    if await _assembly_job_in_flight_async(db, revision_id):
        return
    job = await jobs.create_job(
        db,
        id=uuid.uuid4(),
        type="render_assembly_thumb",
        subject_type="revision",
        subject_id=revision_id,
    )
    try:
        render_assembly_thumb.apply_async(args=[str(job.id), revision_id], task_id=str(job.id))
    except Exception as exc:
        await db.refresh(job)
        if job.state == jobs.STATE_QUEUED:
            job.state = jobs.STATE_FAILED
            job.error = f"dispatch failed: {exc}"
            await db.commit()
        else:
            logger.warning(
                "render_assembly_thumb dispatch for revision %s (job %s) raised; its own"
                " terminal state stands",
                revision_id,
                job.id,
                exc_info=True,
            )


def run_step(job_id: str, blob_hash: str, step: str, fn: StepFn) -> None:
    """Shared runner for every pipeline step task (used by Tasks 3-6's
    ``@pipeline_step``-decorated bodies): marks the job running, loads the
    blob, calls ``fn`` (retrying transient I/O errors per
    ``TRANSIENT_ERRORS``/``TRANSIENT_RETRY_DELAYS``), marks the job done, and
    either enqueues the next step for this format or -- on the last step --
    calls ``maybe_enqueue_assembly_sync``. Any non-transient exception from
    ``fn`` (after transient retries are exhausted too) marks the job
    ``failed`` and re-raises; ``UnsupportedBlobError`` instead maps to the
    ``"unsupported"`` outcome and proceeds normally.
    """
    with base.sync_session() as session:
        jobs.mark_running(session, job_id)

    settings = get_settings()
    with base.sync_session() as session:
        blob = session.get(Blob, blob_hash)
        if blob is None:
            jobs.mark_failed(session, job_id, f"blob {blob_hash} not found")
            return
        fmt = blob.format
        # Workstream C task C2: no step function actually reads through this
        # anymore -- every step that needs a blob's bytes fetches them via
        # `derivatives.fetch_blob_to_temp(session, settings, ...)`, which
        # resolves the SPECIFIC file/backend it picks internally (a blob can
        # have verified copies on more than one backend). Kept only to avoid
        # churning the `StepFn` signature/every call site for a param that
        # would otherwise still need threading through for free.
        backend = resolve_backend_sync(session, settings)

    try:
        outcome: StepOutcome
        attempt = 0
        while True:
            try:
                with base.sync_session() as session:
                    blob = session.get(Blob, blob_hash)
                    if blob is None:
                        jobs.mark_failed(session, job_id, f"blob {blob_hash} not found")
                        return
                    outcome = fn(session, settings, backend, blob)
                break
            except UnsupportedBlobError:
                outcome = "unsupported"
                break
            except TRANSIENT_ERRORS as exc:
                if attempt >= len(TRANSIENT_RETRY_DELAYS):
                    raise
                logger.warning(
                    "transient error running pipeline step %s for blob %s (attempt %d): %s",
                    step,
                    blob_hash,
                    attempt + 1,
                    exc,
                    exc_info=True,
                )
                time.sleep(TRANSIENT_RETRY_DELAYS[attempt])
                attempt += 1

        logger.debug("pipeline step %s for blob %s finished: %s", step, blob_hash, outcome)

        with base.sync_session() as session:
            jobs.mark_done(session, job_id)
            job = session.get(Job, uuid.UUID(job_id))
            nxt = next_step(fmt, step)
            # The parts step is extra: the revision is complete without it.
            if step != "extract_parts" and nxt in (None, "extract_parts"):
                maybe_enqueue_assembly_sync(session, blob_hash=blob_hash)
            if nxt is not None:
                enqueue_step_sync(session, step=nxt, blob_hash=blob_hash, file_id=job.subject_id)
    except Exception as exc:
        with base.sync_session() as session:
            jobs.mark_failed(session, job_id, str(exc))
        _parts_after_failure(job_id, blob_hash, step, fmt, str(exc))
        raise


def _parts_after_failure(
    job_id: str, blob_hash: str, step: str, fmt: BlobFormat, error: str
) -> None:
    """A failed step stops the chain: run the parts step anyway when the file
    converted, otherwise record why there are no parts."""
    if step == "extract_parts" or not blob_parts.is_multi_part_format(fmt):
        return
    try:
        with base.sync_session() as session:
            glb = _glb_derivative(session, blob_hash)
            job = session.get(Job, uuid.UUID(job_id))
            if glb is not None and glb.status == DerivativeStatus.OK:
                enqueue_step_sync(
                    session, step="extract_parts", blob_hash=blob_hash, file_id=job.subject_id
                )
            else:
                blob_parts.fail_unstarted(session, blob_hash, f"{step} failed: {error}")
                derivatives.cad_raw_path(get_settings(), blob_hash).unlink(missing_ok=True)
    except Exception:  # never hide the step's own error
        logger.warning("parts follow-up failed for %s", blob_hash, exc_info=True)


# ---------------------------------------------------------------------------
# extract_metadata (Task 3; SPEC pipeline row 1; RESEARCH §1/§3): mesh stats
# for stl/obj/3mf, sliced-file/gcode-header fields for gcode_3mf/gcode, and
# mesh stats read back off the already-converted GLB derivative for
# step/iges.
# ---------------------------------------------------------------------------


def _mesh_blob_meta(blob_hash: str, mesh: trimesh.Trimesh, tool: str) -> BlobMeta:
    """Build the ``BlobMeta`` row for a loaded mesh -- shared by the native
    stl/obj/3mf branch and the CAD (GLB-derived) branch below, which compute
    the same stats off differently-sourced ``trimesh.Trimesh`` objects.
    """
    return BlobMeta(
        blob_hash=blob_hash,
        triangle_count=len(mesh.faces),
        dims_mm=[float(x) for x in mesh.extents],
        volume_cm3=(mesh.volume / 1000) if mesh.is_watertight else None,
        surface_area_cm2=mesh.area / 100,
        is_watertight=bool(mesh.is_watertight),
        raw={"tool": tool},
    )


def _gcode_3mf_extra_meta(path: Path) -> gcode_meta.GcodeMeta | None:
    """Parse layer-count/infill/slicer comment metadata (R10-B) out of the
    first resolvable plate's embedded ``.gcode`` member inside a
    ``.gcode.3mf`` -- reusing the same ``model_settings.config`` plate/gcode
    mapping ``parse_gcode_3mf`` already resolves, rather than a second zip
    pass over slice_info. A zip member's stream reports ``seekable()==True``
    but a backward seek re-decompresses it from byte 0, so
    ``gcode_meta._read_head_tail`` reads it forward exactly once instead,
    capturing both head and tail comment blocks in a single pass.
    """
    with zipfile.ZipFile(path) as zf:
        model_settings = slicedmeta.read_zip_member(zf, slicedmeta.MODEL_SETTINGS_PATH)
        plate_files = slicedmeta.parse_model_settings(model_settings)
        gcode_member = next(
            (files["gcode_file"] for files in plate_files.values() if files.get("gcode_file")),
            None,
        )
        if gcode_member is None:
            return None
        try:
            with zf.open(gcode_member) as member_stream:
                return gcode_meta.parse_gcode_meta(member_stream)
        except KeyError:
            return None


def _sliced_blob_meta(
    blob_hash: str, sliced: slicedmeta.SlicedMeta, extra: gcode_meta.GcodeMeta | None
) -> BlobMeta:
    filament_types = list(sliced.filament_types)
    if extra is not None and extra.filament_type and extra.filament_type not in filament_types:
        filament_types.append(extra.filament_type)
    return BlobMeta(
        blob_hash=blob_hash,
        print_time_s=sliced.print_time_s,
        filament_g=sliced.filament_g,
        filament_m=sliced.filament_m,
        filament_types=filament_types,
        layer_height=sliced.layer_height or (extra.layer_height_mm if extra else None),
        nozzle=sliced.nozzle,
        printer_model=sliced.printer_model,
        plate_count=sliced.plate_count,
        layer_count=extra.layer_count if extra else None,
        infill_pct=extra.infill_pct if extra else None,
        slicer=extra.slicer if extra else None,
        raw={"plates": sliced.plates, "tool": "zipfile"},
    )


def _gcode_blob_meta(
    blob_hash: str, header: slicedmeta.GcodeMeta, extra: gcode_meta.GcodeMeta
) -> BlobMeta:
    return BlobMeta(
        blob_hash=blob_hash,
        print_time_s=header.print_time_s or extra.duration_s,
        filament_g=header.filament_g or extra.filament_g,
        filament_m=header.filament_m
        or (extra.filament_mm / 1000 if extra.filament_mm is not None else None),
        filament_types=[extra.filament_type] if extra.filament_type else [],
        layer_height=extra.layer_height_mm,
        layer_count=header.layer_count or extra.layer_count,
        infill_pct=extra.infill_pct,
        slicer=extra.slicer,
        raw={"header": header.raw, "tool": "gcode-header"},
    )


def _cad_blob_meta(session: SyncSession, settings: Settings, blob: Blob) -> BlobMeta:
    """step/iges: read mesh stats off the already-converted GLB derivative
    (Global Constraints "Pipeline shape": ``convert_to_glb`` runs before
    ``extract_metadata`` for CAD formats specifically so OCCT only
    tessellates once) rather than re-tessellating the original CAD file.
    """
    glb = session.execute(
        select(Derivative).where(
            Derivative.blob_hash == blob.hash, Derivative.kind == DerivativeKind.GLB
        )
    ).scalar_one_or_none()
    if glb is None or glb.status != DerivativeStatus.OK:
        raise RuntimeError("glb derivative not ready; pipeline order broken")

    glb_path = derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB)
    # The GLB is Y-up; metadata dims stay in print (Z-up) space.
    mesh = convert.to_z_up(meshload.to_single_mesh(trimesh.load(glb_path)))
    return _mesh_blob_meta(blob.hash, mesh, "glb-derived")


# Mirrors `_run_gltfpack`'s own `stderr_tail`/`[-2000:]` precedent -- a raw
# `str(exc)` from a deep parse-library failure (trimesh/lib3mf) can run long
# enough to be unpleasant to store/display; a few KB of context is plenty.
_DERIVATIVE_ERROR_MAX_LEN = 2000


def _fail_glb_derivative_from_metadata_step(
    session: SyncSession, blob_hash: str, exc: Exception
) -> None:
    """Record ``exc`` on the ``glb`` derivative when ``extract_metadata``'s
    OWN mesh load (below) fails for a mesh-format (stl/obj/3mf) blob.

    ``extract_metadata`` runs BEFORE ``convert_to_glb`` for every mesh format
    (``PIPELINE_STEPS``), and both steps parse the exact same source bytes
    through the exact same loader (``meshload.load_mesh``) -- so a failure
    here is deterministic and would identically doom ``convert_to_glb`` too.
    But a failed step never dispatches its successor (``run_step`` only
    enqueues ``next_step`` from its success path), so ``convert_to_glb`` --
    the step that actually owns the ``glb`` derivative row -- never gets to
    run at all, and never gets the chance to record its own ``failed`` row
    the way ``_convert_to_glb_step`` normally would. Without this, the blob
    is left with a failed ``Job`` but NO ``glb`` derivative row whatsoever
    (Global Constraints "Failure semantics" calls for a `failed` row, not an
    absent one) -- this mirrors ``_convert_to_glb_step``'s own mark-failed
    pattern so that gap can't reopen.
    """
    deriv = derivatives.upsert_derivative(session, blob_hash, DerivativeKind.GLB)
    derivatives.mark_derivative(
        session, deriv, status=DerivativeStatus.FAILED, error=str(exc)[:_DERIVATIVE_ERROR_MAX_LEN]
    )


def _extract_metadata_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    """``extract_metadata``'s ``StepFn``: skip if a ``BlobMeta`` row already
    exists for this blob (Global Constraints "Pipeline jobs": steps are
    idempotent), otherwise branch on ``blob.format`` and upsert one.
    """
    if session.get(BlobMeta, blob.hash) is not None:
        return "skipped"

    fmt = blob.format
    if fmt in _MESH_FORMATS:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            path = derivatives.fetch_blob_to_temp(
                session, settings, blob.hash, Path(tmp), f".{fmt.value}"
            )
            try:
                mesh, tool = meshload.load_mesh(path, fmt)
            except Exception as exc:
                _fail_glb_derivative_from_metadata_step(session, blob.hash, exc)
                raise
        meta = _mesh_blob_meta(blob.hash, mesh, tool)
    elif fmt is BlobFormat.GCODE_3MF:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            path = derivatives.fetch_blob_to_temp(session, settings, blob.hash, Path(tmp), ".3mf")
            meta = _sliced_blob_meta(
                blob.hash, slicedmeta.parse_gcode_3mf(path), _gcode_3mf_extra_meta(path)
            )
    elif fmt is BlobFormat.GCODE:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            path = derivatives.fetch_blob_to_temp(session, settings, blob.hash, Path(tmp), ".gcode")
            with path.open("rb") as fh:
                extra = gcode_meta.parse_gcode_meta(fh)
            meta = _gcode_blob_meta(blob.hash, slicedmeta.parse_gcode_header(path), extra)
    elif fmt in _CAD_FORMATS:
        meta = _cad_blob_meta(session, settings, blob)
    else:
        # png/jpg/other never route extract_metadata here at all (Global
        # Constraints "Pipeline shape" table has no extract_metadata entry
        # for them) -- defensive only.
        raise UnsupportedBlobError(f"extract_metadata: unsupported format {fmt}")

    session.merge(meta)
    session.commit()
    return "done"


@pipeline_step("extract_metadata")
def extract_metadata(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "extract_metadata", _extract_metadata_step)


# ---------------------------------------------------------------------------
# extract_embedded_thumbs (Task 4; SPEC pipeline row 2; RESEARCH §3/§4:
# assimp can't parse Bambu 3MF, so this step -- reading the slicer's own
# embedded preview PNG(s) -- is the only thumbnail source for `3mf`/
# `gcode_3mf` until a mesh render exists; `gcode_3mf` never reaches
# convert_to_glb/render_thumb at all (Global Constraints "Pipeline shape").
# ---------------------------------------------------------------------------

# The one hardcoded guess this step is allowed to make when
# `model_settings.config` doesn't resolve a thumbnail at all (missing,
# unparseable, or every `thumbnail_file` entry points at a member that isn't
# actually in the zip) -- SPEC pipeline row 2: "fallback probe
# Metadata/plate_1.png -- never assume beyond that".
_FALLBACK_THUMBNAIL_MEMBER = "Metadata/plate_1.png"
_PLATE_ONE_INDEX = 1


def _resolve_plate_thumbnails(zf: zipfile.ZipFile) -> list[tuple[int, str]]:
    """Per-plate ``(index, zip member name)`` pairs for every plate whose
    ``model_settings.config`` ``thumbnail_file`` entry resolves to a member
    actually present in the zip, ascending by index (empty if
    `model_settings.config` is missing/unparseable/has no plates at all).
    Falls back to a single ``(1, _FALLBACK_THUMBNAIL_MEMBER)`` entry when
    that resolves nothing but the fixed fallback path exists anyway.
    """
    names = set(zf.namelist())
    model_settings = slicedmeta.read_zip_member(zf, slicedmeta.MODEL_SETTINGS_PATH)
    plate_files = slicedmeta.parse_model_settings(model_settings)

    resolved = sorted(
        (index, thumb)
        for index, info in plate_files.items()
        if (thumb := info.get("thumbnail_file")) and thumb in names
    )
    if resolved:
        return resolved
    if _FALLBACK_THUMBNAIL_MEMBER in names:
        return [(_PLATE_ONE_INDEX, _FALLBACK_THUMBNAIL_MEMBER)]
    return []


def _thumbs_already_ok(session: SyncSession, blob_hash: str) -> bool:
    """Global Constraints "Pipeline jobs": idempotent -- both thumb
    derivatives already ``ok`` means this step has nothing left to do.
    """
    ok_kinds = set(
        session.execute(
            select(Derivative.kind).where(
                Derivative.blob_hash == blob_hash,
                Derivative.kind.in_((DerivativeKind.THUMB_1024, DerivativeKind.THUMB_256)),
                Derivative.status == DerivativeStatus.OK,
            )
        ).scalars()
    )
    return ok_kinds == {DerivativeKind.THUMB_1024, DerivativeKind.THUMB_256}


def _publish_plate_thumb(data: bytes, settings: Settings, blob_hash: str, index: int) -> None:
    """Copy one plate's embedded PNG bytes verbatim to its rowless
    ``plate_thumb_path`` -- no decoding/validation (Bambu's known
    blank-when-headless PNGs are accepted as-is), just an atomic publish.
    """
    derivatives.publish_bytes(data, derivatives.plate_thumb_path(settings, blob_hash, index))


def _publish_image_thumbs(
    session: SyncSession, settings: Settings, blob_hash: str, src: Path | bytes, tool: str
) -> None:
    """Build+publish the thumb_1024/thumb_256 derivatives from any single
    source image that's already a plain, already-framed picture -- an
    embedded 3mf/gcode_3mf preview PNG (``tool="embedded"``), a raw png/jpg
    blob (``tool="pillow"``), or ``render_thumb``'s own 1024 f3d render being
    downscaled to 256 (``tool="f3d"``; Global Constraints: one f3d render
    only, this second call to ``make_thumbs_from_image`` just resizes the
    PNG it already produced). A corrupted/unreadable source is a
    deterministic parse failure (Global Constraints "Failure semantics":
    derivative row ``failed`` with ``error``/``tool``, AND the job itself
    fails) -- ``thumbs.make_thumbs_from_image`` already turns Pillow's own
    ``OSError``-subclass decode failures into a plain ``ValueError`` so
    ``run_step`` never mistakes this for transient I/O.
    """
    deriv_1024 = derivatives.upsert_derivative(session, blob_hash, DerivativeKind.THUMB_1024)
    deriv_256 = derivatives.upsert_derivative(session, blob_hash, DerivativeKind.THUMB_256)
    try:
        p1024, p256 = thumbs.make_thumbs_from_image(src, settings, blob_hash)
    except Exception as exc:
        derivatives.mark_derivative(
            session, deriv_1024, status=DerivativeStatus.FAILED, tool=tool, error=str(exc)
        )
        derivatives.mark_derivative(
            session, deriv_256, status=DerivativeStatus.FAILED, tool=tool, error=str(exc)
        )
        raise
    derivatives.mark_derivative(
        session, deriv_1024, status=DerivativeStatus.OK, local_path=str(p1024), tool=tool
    )
    derivatives.mark_derivative(
        session, deriv_256, status=DerivativeStatus.OK, local_path=str(p256), tool=tool
    )


def _extract_embedded_thumbs_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    """``extract_embedded_thumbs``'s ``StepFn``: resolve embedded preview
    PNG(s) out of the 3mf/gcode_3mf zip via ``model_settings.config`` (or the
    fixed fallback probe), then branch on format -- ``gcode_3mf`` extracts
    every resolved plate to its own rowless ``plate_thumb_path`` and, if
    plate 1 was among them, also builds the thumb derivatives from it;
    plain ``3mf`` project files only ever build the thumb derivatives, from
    the first (lowest-index) resolved plate. No resolvable thumbnail at all
    is not a failure -- ``render_thumb`` (Task 6) will rasterize a mesh
    later, so a sliced blob simply has no thumb until then (SPEC pipeline
    row 2).
    """
    if _thumbs_already_ok(session, blob.hash):
        return "skipped"

    with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
        path = derivatives.fetch_blob_to_temp(session, settings, blob.hash, Path(tmp), ".3mf")
        with zipfile.ZipFile(path) as zf:
            plates = _resolve_plate_thumbnails(zf)
            plate_bytes = {index: zf.read(member) for index, member in plates}

    if blob.format is BlobFormat.GCODE_3MF:
        for index, data in plate_bytes.items():
            _publish_plate_thumb(data, settings, blob.hash, index)
        source_bytes = plate_bytes.get(_PLATE_ONE_INDEX)
    else:
        source_bytes = next(iter(plate_bytes.values()), None)

    if source_bytes is None:
        return "done"

    try:
        _publish_image_thumbs(session, settings, blob.hash, source_bytes, "embedded")
    except ValueError as exc:
        # An unreadable embedded preview must not stop the chain (convert_to_glb
        # and the plate assets come next); the thumb derivatives stay `failed`
        # and render_thumb rasterizes the mesh later.
        logger.warning("skipping unreadable embedded thumbnail for %s: %s", blob.hash, exc)
    return "done"


@pipeline_step("extract_embedded_thumbs")
def extract_embedded_thumbs(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "extract_embedded_thumbs", _extract_embedded_thumbs_step)


# ---------------------------------------------------------------------------
# convert_to_glb (Task 5; SPEC pipeline row 3; RESEARCH §2): per-format
# conversion to the raw, uncompressed `glb` derivative -- the one GLB
# artifact f3d/trimesh/OCCT ever read back (Global Constraints "Two GLB
# artifacts per blob"; ``optimize_glb`` below produces the meshopt-compressed
# browser artifacts separately, never touching this row). The actual
# trimesh/lib3mf/cascadio/OCP conversion work lives in
# ``app.pipeline.convert``/``app.pipeline.cad``; this step is just the
# derivative/job bookkeeping around it, matching ``extract_metadata``'s shape.
# ---------------------------------------------------------------------------


def _glb_derivative(session: SyncSession, blob_hash: str) -> Derivative | None:
    return session.execute(
        select(Derivative).where(
            Derivative.blob_hash == blob_hash, Derivative.kind == DerivativeKind.GLB
        )
    ).scalar_one_or_none()


def _convert_to_glb_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    """``convert_to_glb``'s ``StepFn``: skip if the ``glb`` derivative is
    already ``ok`` (Global Constraints "Pipeline jobs": idempotent), otherwise
    convert into a temp file staged in the derivative's own parent directory
    (so the final ``publish_file`` rename never crosses a filesystem
    boundary -- ``convert.convert_to_glb_file``'s trimesh/cascadio/OCP calls
    write to that path directly, unlike the in-memory-bytes steps that use
    ``derivatives.publish_bytes``) and publishes it.
    """
    existing = _glb_derivative(session, blob.hash)
    if existing is not None and existing.status == DerivativeStatus.OK:
        if blob.format is BlobFormat.THREEMF and _plates_pending(session, blob.hash):
            _plates_for_blob(session, settings, blob)
            return "done"
        return "skipped"

    deriv = derivatives.upsert_derivative(session, blob.hash, DerivativeKind.GLB)
    dest = derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-glb-", suffix=".glb")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            src = derivatives.fetch_blob_to_temp(
                session, settings, blob.hash, Path(tmp), f".{blob.format.value}"
            )
            project = None
            if blob.format is BlobFormat.THREEMF:
                project = _load_project_best_effort(src, only_if_needed=True)
            keep_raw = (
                derivatives.cad_raw_path(settings, blob.hash)
                if blob.format is BlobFormat.STEP
                else None
            )
            tool = convert.convert_to_glb_file(
                src, blob.format, tmp_path, project=project, keep_raw=keep_raw
            )
            if blob.format is BlobFormat.THREEMF:
                _generate_plate_assets(session, settings, blob, src, project=project)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        derivatives.mark_derivative(session, deriv, status=DerivativeStatus.FAILED, error=str(exc))
        raise
    derivatives.publish_file(tmp_path, dest)
    derivatives.mark_derivative(
        session, deriv, status=DerivativeStatus.OK, local_path=str(dest), tool=tool
    )
    deriv.version = convert.GLB_VERSION
    session.commit()
    return "done"


# Bump when ``plates_json`` gains fields so the startup backfill re-analyses old rows.
# v4: colour changes carry ``kind`` and are filtered to live ones; filaments include
#     modifier / painted / tool-change extruders.
PLATES_VERSION = 4


def _plates_pending(session: SyncSession, blob_hash: str) -> bool:
    meta = session.get(BlobMeta, blob_hash)
    return meta is not None and meta.plates_json is None


def _is_transient(exc: BaseException) -> bool:
    """Storage / DB trouble that a later retry can fix (a missing stored copy
    included); everything else is treated as a deterministic failure."""
    return isinstance(exc, OSError | LookupError | DBAPIError)


def _is_parse_error(exc: BaseException) -> bool:
    """Deterministic failure: marked failed so it never reruns on every start."""
    return not _is_transient(exc)


def _load_project_best_effort(src: Path, *, only_if_needed: bool):
    try:
        return plates3mf.load_project(src, only_if_needed=only_if_needed)
    except Exception:  # noqa: BLE001 - colouring/plates are best-effort
        logger.warning("3mf project parse failed for %s", src.name, exc_info=True)
        return None


def _mark_plates_poisoned(meta: BlobMeta) -> None:
    """Analysis failed: never re-pick. Fresh rows -> ``[]``; legacy rows keep
    their plates but get ``bed: null`` so the bed backfill skips them."""
    if meta.plates_json:
        meta.plates_json = [{**p, "bed": p.get("bed")} for p in meta.plates_json]
    else:
        meta.plates_json = []
    meta.plates_version = PLATES_VERSION


def _plates_for_blob(session: SyncSession, settings: Settings, blob: Blob) -> bool:
    meta = session.get(BlobMeta, blob.hash)
    if meta is not None and meta.plates_json and "bed" in meta.plates_json[0]:
        # Up-to-date GLBs: refresh filament/colour data from the small zip
        # members only, unless MMU painting needs the geometry (full path).
        with (
            derivatives.open_blob_ranged(session, settings, blob.hash) as fh,
            zipfile.ZipFile(fh) as zf,
        ):
            deriv = _glb_derivative(session, blob.hash)
            glb_current = deriv is not None and deriv.version >= convert.GLB_VERSION
            # Painted files need their plate GLBs rebuilt; the GLB backfill does
            # that for stale GLBs, so only take the full path when it is current.
            if not (glb_current and threemf_colour.has_paint(zf)):
                _refresh_plate_info(session, blob, meta, zf)
                return True
    with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
        src = derivatives.fetch_blob_to_temp(session, settings, blob.hash, Path(tmp), ".3mf")
        return _generate_plate_assets(session, settings, blob, src)


def _fill_source_meta(session: SyncSession, blob_hash: str, zf: zipfile.ZipFile) -> None:
    """Fill ``files.source_meta`` from the 3MF's own MakerWorld metadata (NULL
    values set, existing ones only gain missing keys), inside a SAVEPOINT."""
    sm = plates3mf.read_3mf_profile_meta(zf)
    if sm is None:
        return
    with session.begin_nested():
        _apply_source_meta(session, File.blob_hash == blob_hash, sm)


def _refresh_plate_info(
    session: SyncSession, blob: Blob, meta: BlobMeta, zf: zipfile.ZipFile
) -> None:
    """Add filament/colour-change data (and ``source_meta``) to existing plates
    without regenerating their GLBs/thumbs. ``plates_json`` is re-read under a
    row lock right before merging so a concurrent writer's plates are not clobbered."""
    info = plates3mf.plate_filament_info(zf, plates3mf.parse_unsliced_plates(zf), scan_paint=False)
    try:
        _fill_source_meta(session, blob.hash, zf)
    except Exception:
        logger.warning("source_meta fill failed for %s", blob.hash, exc_info=True)
    session.refresh(meta, with_for_update=True)
    if meta.plates_json is None:
        session.rollback()
        return
    meta.plates_json = [{**p, **info.get(p.get("index"), {})} for p in meta.plates_json]
    meta.plates_version = PLATES_VERSION
    session.commit()


def _commit(session: SyncSession, commit: bool) -> None:
    """Commit, or just flush so the caller's row lock survives until its own commit."""
    session.commit() if commit else session.flush()


def _generate_plate_assets(
    session: SyncSession,
    settings: Settings,
    blob: Blob,
    src: Path,
    *,
    project: plates3mf.ParsedProject | None = None,
    commit: bool = True,
) -> bool:
    """Unsliced multi-plate project 3MF: per-plate thumbs + recentred GLBs +
    ``BlobMeta.plates_json``. Best-effort -- a failure here never fails the
    main conversion (``plates_json`` stays NULL so the backfill retries).
    A single-plate project gets a one-entry ``plates_json`` (``has_glb`` false,
    filament data only); ``[]`` records "no plates found".
    """
    meta = session.get(BlobMeta, blob.hash)
    if meta is None:
        return True
    try:
        with zipfile.ZipFile(src) as zf:
            plates = plates3mf.parse_unsliced_plates(zf)
            bed = plates3mf.read_bed(zf)
            fil_info = plates3mf.plate_filament_info(zf, plates)
            try:
                _fill_source_meta(session, blob.hash, zf)
            except Exception:
                logger.warning("source_meta fill failed for %s", blob.hash, exc_info=True)
            thumbs_by_index = {
                p["index"]: zf.read(p["thumb_member"]) for p in plates if p["thumb_member"]
            }
        if not plates:
            meta.plates_json = []
            meta.plates_version = PLATES_VERSION
            _commit(session, commit)
            return True
        meshes: dict[int, trimesh.Trimesh] = {}
        if 1 < len(plates) <= plates3mf.MAX_PLATE_GLBS:
            meshes = plates3mf.plate_meshes(src, plates, bed, project=project)
        out: list[dict] = []
        plate_bed = bed or plates3mf.DEFAULT_BED
        n_grid = max(max(p["index"] for p in plates), len(plates))
        for plate in plates:
            idx = plate["index"]
            if idx in thumbs_by_index:
                _publish_plate_thumb(thumbs_by_index[idx], settings, blob.hash, idx)
            mesh = meshes.get(idx)
            has_glb = False
            bbox = None
            fits = None
            if mesh is not None:
                _publish_plate_glb(settings, blob.hash, idx, mesh)
                has_glb = True
                bbox = plates3mf.plate_extents(mesh)
                if bed is not None:
                    from app.services.bed_fit import check_fit

                    fits = check_fit((bbox[0], bbox[1], bbox[2]), bed, allow_rotate=False).fits
            out.append(
                {
                    "index": idx,
                    "name": plate["name"],
                    "object_count": len(plate["object_ids"]),
                    "has_glb": has_glb,
                    "bbox": bbox,
                    "fits": fits,
                    "bed": list(plate_bed),
                    "origin": list(plates3mf.plate_origin(idx, n_grid, plate_bed)),
                    **fil_info.get(idx, {"filaments": [], "colour_changes": [], "pauses": []}),
                }
            )
        meta.plates_json = out
        meta.plates_version = PLATES_VERSION
        meta.plate_count = len(plates)
        _commit(session, commit)
    except Exception as exc:
        session.rollback()
        logger.warning("plate assets failed for %s", blob.hash, exc_info=True)
        if not _is_parse_error(exc):
            return False  # transient: leave ``plates_json`` NULL so a backfill retries
        # Mark analysed-with-nothing so the backfill never re-picks a poisoned blob.
        meta = session.get(BlobMeta, blob.hash)
        if meta is not None:
            _mark_plates_poisoned(meta)
            _commit(session, commit)
        return False
    return True


def _publish_plate_glb(
    settings: Settings, blob_hash: str, index: int, mesh: trimesh.Trimesh
) -> None:
    dest = derivatives.plate_glb_path(settings, blob_hash, index)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-plateglb-", suffix=".glb")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        convert.to_y_up(mesh).export(tmp_path, file_type="glb")
        if len(mesh.faces) > PREVIEW_TRIANGLE_THRESHOLD:
            lod = tmp_path.with_suffix(".lod.glb")
            try:
                _run_gltfpack(settings, ["-i", str(tmp_path), "-o", str(lod), "-si", "0.5", "-cc"])
                os.replace(lod, tmp_path)
            finally:
                lod.unlink(missing_ok=True)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    derivatives.publish_file(tmp_path, dest)


BACKFILL_BATCH = 25


def _plates_missing_bed():
    """Analysed multi-plate rows written before ``bed``/``origin`` existed."""
    first = BlobMeta.plates_json[0]
    return and_(
        func.jsonb_typeof(BlobMeta.plates_json) == "array",
        func.jsonb_array_length(BlobMeta.plates_json) > 0,
        func.not_(func.jsonb_exists(first, "bed")),
    )


def _plates_stale():
    return or_(
        BlobMeta.plates_json.is_(None),
        _plates_missing_bed(),
        BlobMeta.plates_version.is_(None),
        BlobMeta.plates_version < PLATES_VERSION,
    )


@celery_app.task(name="app.tasks.pipeline.backfill_plates")
def backfill_plates(after: str = "") -> int:
    """Self-draining task (run at worker start): analyse existing 3MFs that were never plate-
    analysed (``plates_json IS NULL``) or at an older ``PLATES_VERSION``, ``BACKFILL_BATCH``
    per run, walking blob hashes after ``after`` (a transient failure is skipped, not
    re-picked by the same drain). Each row is claimed with ``FOR UPDATE SKIP LOCKED`` so
    concurrent chains never double-process; only parse errors mark a row as poisoned."""
    settings = get_settings()
    done = 0
    last = after
    with base.sync_session() as session:
        rows = (
            session.execute(
                select(Blob.hash)
                .join(BlobMeta, BlobMeta.blob_hash == Blob.hash)
                .where(Blob.format == BlobFormat.THREEMF, _plates_stale(), Blob.hash > after)
                .order_by(Blob.hash)
                .limit(BACKFILL_BATCH)
            )
            .scalars()
            .all()
        )
        for blob_hash in rows:
            last = blob_hash
            claimed = session.execute(
                select(BlobMeta.blob_hash)
                .where(BlobMeta.blob_hash == blob_hash, _plates_stale())
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if claimed is None:
                session.rollback()  # another worker has it, or it is already fresh
                continue
            blob = session.get(Blob, blob_hash)
            try:
                if _plates_for_blob(session, settings, blob):
                    done += 1
            except Exception as exc:
                session.rollback()
                logger.warning("plate backfill failed for %s", blob_hash, exc_info=True)
                if not _is_parse_error(exc):
                    continue  # transient storage / lookup trouble: retry on a later drain
                meta = session.get(BlobMeta, blob_hash)
                if meta is not None:  # don't retry a poisoned blob forever
                    _mark_plates_poisoned(meta)
                    session.commit()
            else:
                session.commit()
        full_batch = len(rows) >= BACKFILL_BATCH
    if full_batch:  # more may remain: chain instead of waiting
        backfill_plates.apply_async(kwargs={"after": last}, countdown=5)
    return done


SNIFF_DONE_KEY = "tdmm:backfill-done:sniff-gcode-3mf"
SNIFF_DONE_TTL_S = 30 * 24 * 3600


def _blob_has_plate_gcode(session: SyncSession, settings: Settings, blob_hash: str) -> bool | None:
    """Whether the stored 3MF holds plate gcode; ``None`` when no verified copy
    can be read right now (retry on a later drain)."""
    import io

    from app.printers.gcode3mf import _PLATE_RE
    from app.services.derivatives import _RangedReader, _verified_copy

    try:
        file, backend = _verified_copy(session, settings, blob_hash)
        reader = io.BufferedReader(_RangedReader(backend, file.storage_path), buffer_size=1 << 16)
        try:
            with zipfile.ZipFile(reader) as zf:
                return any(_PLATE_RE.match(n) for n in zf.namelist())
        finally:
            reader.close()
    except zipfile.BadZipFile:
        return False
    except Exception:
        logger.warning("sliced sniff could not read %s", blob_hash, exc_info=True)
        return None


@celery_app.task(name="app.tasks.pipeline.backfill_sliced_sniff")
def backfill_sliced_sniff(after: str = "") -> int:
    """Self-draining, idempotent: reclassify ``threemf`` blobs that actually hold
    ``Metadata/plate_N.gcode`` (a sliced export that lost its ``.gcode.3mf``
    suffix) as ``sliced``/``gcode_3mf`` and start the gcode_3mf metadata parse."""
    settings = get_settings()
    redis = None
    try:
        redis = get_sync_redis(settings.redis_url)
        if redis.exists(SNIFF_DONE_KEY):
            return 0
    except Exception:
        redis = None  # no marker: just scan
    done = 0
    unread = False
    last = after
    with base.sync_session() as session:
        rows = (
            session.execute(
                select(Blob.hash)
                .where(
                    Blob.format == BlobFormat.THREEMF,
                    Blob.hash > after,
                    # archive-only / leftover blobs have no readable library copy
                    select(File.id)
                    .where(File.blob_hash == Blob.hash, File.verified_at.is_not(None))
                    .exists(),
                )
                .order_by(Blob.hash)
                .limit(BACKFILL_BATCH * 4)
            )
            .scalars()
            .all()
        )
        for blob_hash in rows:
            last = blob_hash
            sniffed = _blob_has_plate_gcode(session, settings, blob_hash)
            if sniffed is None:
                unread = True  # retry on a later drain: don't mark the backfill done
            if sniffed is not True:
                continue
            blob = session.get(Blob, blob_hash)
            blob.kind = BlobKind.SLICED
            blob.format = BlobFormat.GCODE_3MF
            file_id = session.execute(
                select(File.id).where(File.blob_hash == blob_hash).order_by(File.id).limit(1)
            ).scalar_one_or_none()
            session.commit()
            if file_id is not None:
                start_pipeline_sync(session, blob_hash=blob_hash, file_id=file_id)
            done += 1
        full = len(rows) >= BACKFILL_BATCH * 4
    if full:
        backfill_sliced_sniff.apply_async(kwargs={"after": last}, countdown=2)
    elif redis is not None and not unread:
        with contextlib.suppress(Exception):
            redis.set(SNIFF_DONE_KEY, "1", ex=SNIFF_DONE_TTL_S)
    return done


def _glb_affected_since(zf: zipfile.ZipFile, version: int) -> bool:
    """Whether a 3MF's GLB output differs between GLB ``version`` and now. One
    predicate per version step (each cumulative with the later ones)."""
    return any(pred(zf) for v, pred in _GLB_AFFECTED.items() if v > version)


def _affected_v3(zf: zipfile.ZipFile) -> bool:
    """v3: layer-type fix -- only files whose custom-gcode XML has a pause or a
    multi-filament mode change."""
    data = slicedmeta.read_zip_member(zf, threemf_colour.GCODE_PER_LAYER)
    if data is None:
        return False
    text = data.decode("utf-8", "replace")
    return (
        'type="1"' in text
        or threemf_colour.MODE_MULTI_EXTRUDER in text
        or threemf_colour.MODE_MULTI_AS_SINGLE in text
    )


_NON_DISPLAY_SUBTYPE = re.compile(rb'subtype\s*=\s*"(?!normal_part")')


def _affected_v4(zf: zipfile.ZipFile) -> bool:
    """v4: any layer events (face splitting, per-extruder colour changes),
    non-display parts, or ``paint_color``."""
    data = slicedmeta.read_zip_member(zf, threemf_colour.GCODE_PER_LAYER)
    if data is not None and b"<layer" in data:
        return True
    if _affected_v3(zf):
        return True
    settings = slicedmeta.read_zip_member(zf, threemf_colour.MODEL_SETTINGS)
    if settings is not None and _NON_DISPLAY_SUBTYPE.search(settings):
        return True
    return threemf_colour.has_paint(zf)


_GLB_AFFECTED = {3: _affected_v3, 4: _affected_v4}


def _glb_needs_only_stamp(session: SyncSession, settings: Settings, blob: Blob) -> bool:
    """Already-Y-up GLB whose output no version step since its own can change:
    non-3MF (bulk-stamped up front, so only seen here defensively) or a 3MF the
    per-version predicates leave alone. Only the version stamp is bumped."""
    deriv = _glb_derivative(session, blob.hash)
    if deriv is None or deriv.version < convert.GLB_YUP_VERSION:
        return False
    if blob.format is not BlobFormat.THREEMF:
        return True
    with (
        derivatives.open_blob_ranged(session, settings, blob.hash) as fh,
        zipfile.ZipFile(fh) as zf,
    ):
        return not _glb_affected_since(zf, deriv.version)


def _regenerate_glb(session: SyncSession, settings: Settings, blob: Blob) -> None:
    """Rewrite a stale (pre-Y-up) blob's raw GLB, plate GLBs, glb_web and
    preview LOD from the source file, then stamp ``GLB_VERSION``."""
    deriv = _glb_derivative(session, blob.hash)
    dest = derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-glb-", suffix=".glb")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            src = derivatives.fetch_blob_to_temp(
                session, settings, blob.hash, Path(tmp), f".{blob.format.value}"
            )
            project = None
            if blob.format is BlobFormat.THREEMF:
                project = _load_project_best_effort(src, only_if_needed=True)
            convert.convert_to_glb_file(src, blob.format, tmp_path, project=project)
            if blob.format is BlobFormat.THREEMF:
                _generate_plate_assets(session, settings, blob, src, project=project, commit=False)
        derivatives.publish_file(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    # Drop the stale compressed copies, then rebuild them from the new raw GLB.
    derivatives.glb_web_path(settings, blob.hash).unlink(missing_ok=True)
    derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB_PREVIEW).unlink(
        missing_ok=True
    )
    preview = _glb_preview_derivative(session, blob.hash)
    if preview is not None:
        session.delete(preview)
    deriv.version = convert.GLB_VERSION
    session.commit()
    # Best-effort from here: the raw GLB is already correct (and served as
    # the fallback when glb_web is absent); the pipeline steps can redo these.
    try:
        _optimize_glb_step(session, settings, None, blob)  # type: ignore[arg-type]
    except Exception:
        session.rollback()
        logger.warning("glb_web rebuild failed for %s", blob.hash, exc_info=True)
    # f3d thumbs were rendered from the old orientation; re-render them.
    thumb = session.execute(
        select(Derivative).where(
            Derivative.blob_hash == blob.hash, Derivative.kind == DerivativeKind.THUMB_1024
        )
    ).scalar_one_or_none()
    if thumb is not None and thumb.tool == "f3d":
        try:
            _render_mesh_thumb(session, settings, blob)
        except Exception:
            session.rollback()
            logger.warning("thumb re-render failed for %s", blob.hash, exc_info=True)


def _glb_stale():
    return and_(
        Derivative.kind == DerivativeKind.GLB,
        Derivative.status == DerivativeStatus.OK,
        Derivative.version >= 0,
        Derivative.version < convert.GLB_VERSION,
    )


@celery_app.task(name="app.tasks.pipeline.backfill_glb_orientation")
def backfill_glb_orientation(after: str = "") -> int:
    """Self-draining task (run at worker start): bring GLBs written before ``GLB_VERSION``
    up to date, ``BACKFILL_BATCH`` per run. Already-Y-up non-3MF GLBs are stamped in one
    UPDATE up front; 3MFs are regenerated only when a version step actually changes their
    output. Parse failures are stamped ``version = -1`` so a poisoned blob never loops;
    transient failures are skipped unstamped (the next drain retries). Rows are claimed with
    ``FOR UPDATE SKIP LOCKED`` so concurrent chains never double-process."""
    settings = get_settings()
    done = 0
    last = after
    with base.sync_session() as session:
        if not after:
            stamped = session.execute(
                update(Derivative)
                .where(
                    _glb_stale(),
                    Derivative.version >= convert.GLB_YUP_VERSION,
                    Derivative.blob_hash.in_(
                        select(Blob.hash).where(Blob.format != BlobFormat.THREEMF)
                    ),
                )
                .values(version=convert.GLB_VERSION)
            )
            done += stamped.rowcount or 0
            session.commit()
        rows = (
            session.execute(
                select(Blob.hash)
                .join(Derivative, Derivative.blob_hash == Blob.hash)
                .where(_glb_stale(), Blob.hash > after)
                .order_by(Blob.hash)
                .limit(BACKFILL_BATCH)
            )
            .scalars()
            .all()
        )
        for blob_hash in rows:
            last = blob_hash
            claimed = session.execute(
                select(Derivative.id)
                .where(Derivative.blob_hash == blob_hash, Derivative.kind == DerivativeKind.GLB)
                .where(_glb_stale())
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if claimed is None:
                session.rollback()
                continue
            blob = session.get(Blob, blob_hash)
            try:
                if _glb_needs_only_stamp(session, settings, blob):
                    deriv = _glb_derivative(session, blob_hash)
                    deriv.version = convert.GLB_VERSION
                    session.commit()
                else:
                    _regenerate_glb(session, settings, blob)
                done += 1
            except Exception as exc:
                session.rollback()
                logger.warning("glb backfill failed for %s", blob_hash, exc_info=True)
                if not _is_parse_error(exc):
                    continue
                deriv = _glb_derivative(session, blob_hash)
                if deriv is not None:
                    deriv.version = -1
                    session.commit()
        full_batch = len(rows) >= BACKFILL_BATCH
    if full_batch:
        backfill_glb_orientation.apply_async(kwargs={"after": last}, countdown=5)
    return done


@pipeline_step("convert_to_glb")
def convert_to_glb(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "convert_to_glb", _convert_to_glb_step)


# ---------------------------------------------------------------------------
# optimize_glb (Task 5; SPEC pipeline row 4; RESEARCH §5): gltfpack `-cc`
# meshopt-compresses the ok `glb` derivative into the rowless, browser-only
# `glb_web` file (Global Constraints "Two GLB artifacts per blob" -- the raw
# `glb` derivative this reads is NEVER rewritten), plus a `-si 0.5` decimated
# LOD (`glb_preview` DERIVATIVE row, unlike `glb_web`) once the blob's own
# triangle count clears ``PREVIEW_TRIANGLE_THRESHOLD``.
# ---------------------------------------------------------------------------

# SPEC pipeline row 4 / RESEARCH §5: LOD threshold above which a decimated
# `-si 0.5` preview is also generated. Single reference for this module and
# the Task 8 frontend mirror.
PREVIEW_TRIANGLE_THRESHOLD = 1_500_000


def _run_gltfpack(settings: Settings, args: list[str]) -> None:
    """Invoke gltfpack, turning its two failure modes into clear,
    deterministic exceptions. A missing binary raises ``FileNotFoundError``
    (an ``OSError`` subclass) -- deliberately NOT let through as-is, since
    ``run_step``'s ``TRANSIENT_ERRORS`` retry loop treats any bare
    ``OSError`` as transient, which would waste the whole retry budget
    re-running a binary that will never exist before finally surfacing the
    wrong (generic) error anyway.
    """
    try:
        result = subprocess.run(
            [settings.gltfpack_path, *args], capture_output=True, timeout=300, text=True
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "gltfpack not found -- run scripts/fetch-gltfpack.sh (dev) / check image (docker)"
        ) from exc
    if result.returncode != 0:
        stderr_tail = (result.stderr or "").strip()[-2000:]
        raise RuntimeError(f"gltfpack failed (exit {result.returncode}): {stderr_tail}")


def _generate_preview_lod(
    session: SyncSession, settings: Settings, blob_hash: str, raw_glb: Path
) -> None:
    deriv = derivatives.upsert_derivative(session, blob_hash, DerivativeKind.GLB_PREVIEW)
    dest = derivatives.derivative_path(settings, blob_hash, DerivativeKind.GLB_PREVIEW)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-glbpreview-", suffix=".glb")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        _run_gltfpack(settings, ["-i", str(raw_glb), "-o", str(tmp_path), "-si", "0.5", "-cc"])
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        derivatives.mark_derivative(
            session, deriv, status=DerivativeStatus.FAILED, tool="gltfpack -si 0.5", error=str(exc)
        )
        raise
    derivatives.publish_file(tmp_path, dest)
    derivatives.mark_derivative(
        session, deriv, status=DerivativeStatus.OK, local_path=str(dest), tool="gltfpack -si 0.5"
    )


def _glb_preview_derivative(session: SyncSession, blob_hash: str) -> Derivative | None:
    return session.execute(
        select(Derivative).where(
            Derivative.blob_hash == blob_hash, Derivative.kind == DerivativeKind.GLB_PREVIEW
        )
    ).scalar_one_or_none()


def _preview_lod_needed(session: SyncSession, blob_hash: str) -> bool:
    meta = session.get(BlobMeta, blob_hash)
    return (
        meta is not None
        and bool(meta.triangle_count)
        and meta.triangle_count > PREVIEW_TRIANGLE_THRESHOLD
    )


def _optimize_glb_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    """``optimize_glb``'s ``StepFn``: the ok `glb` derivative is a hard
    prerequisite (a broken pipeline order is a bug, not a retriable
    condition, hence the plain ``RuntimeError`` rather than a derivative
    failure -- there's no derivative row to fail for the rowless `glb_web`
    output anyway).

    Idempotent per-ARTIFACT, not behind a single skip gate (Important #2
    fix): `glb_web` and the `glb_preview` LOD are each checked and
    (re)produced independently. The step used to skip outright once
    `glb_web` existed, which made a failed preview LOD -- gltfpack `-cc`
    can succeed and publish `glb_web` in the same run where the later `-si
    0.5` pass then fails -- permanently unrecoverable via retry: the skip
    check fired before ever looking at the preview branch. Now a retry
    regenerates only what's actually missing/not-ok; an already-published
    `glb_web` is never redundantly recompressed.
    """
    glb_deriv = _glb_derivative(session, blob.hash)
    if glb_deriv is None or glb_deriv.status != DerivativeStatus.OK:
        raise RuntimeError("glb missing")

    web_path = derivatives.glb_web_path(settings, blob.hash)
    raw_glb = derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB)

    preview_needed = _preview_lod_needed(session, blob.hash)
    preview_deriv = _glb_preview_derivative(session, blob.hash)
    preview_satisfied = not preview_needed or (
        preview_deriv is not None and preview_deriv.status == DerivativeStatus.OK
    )

    if web_path.exists() and preview_satisfied:
        return "skipped"

    if not web_path.exists():
        web_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=web_path.parent, prefix=".tdmm-glbweb-", suffix=".glb")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            _run_gltfpack(settings, ["-i", str(raw_glb), "-o", str(tmp_path), "-cc"])
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        derivatives.publish_file(tmp_path, web_path)

    if preview_needed and not preview_satisfied:
        _generate_preview_lod(session, settings, blob.hash, raw_glb)

    return "done"


@pipeline_step("optimize_glb")
def optimize_glb(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "optimize_glb", _optimize_glb_step)


# ---------------------------------------------------------------------------
# render_thumb (Task 6; SPEC pipeline rows 5-6; RESEARCH §4): mesh/cad blobs
# rasterize their already-converted, raw `glb` derivative via f3d at 1024
# then reuse `_publish_image_thumbs` (one f3d render only) to downscale to
# 256; png/jpg blobs go straight to `_publish_image_thumbs` on the original
# bytes.
# ---------------------------------------------------------------------------

_IMAGE_FORMATS = (BlobFormat.PNG, BlobFormat.JPG, BlobFormat.WEBP)


# Towards the viewer from the model (Y-up): an isometric view, fitted to the
# bounds, so flat parts aren't seen edge-on and tall ones aren't cropped.
THUMB_CAMERA = (1.0, 1.0, 1.0)


def _render_mesh_thumb(session: SyncSession, settings: Settings, blob: Blob) -> None:
    """Render the ok `glb` derivative via f3d, then hand the resulting PNG
    to `_publish_image_thumbs` for the 1024/256 derivative bookkeeping.

    Both thumb derivative rows are upserted BEFORE attempting the render
    (mirroring `_extract_embedded_thumbs_step`'s pattern) so a render
    failure -- not just a `make_thumbs_from_image` failure -- still leaves
    Global Constraints "Failure semantics" satisfied: `failed` rows with
    `error`/`tool`, not just a failed job with no row at all.
    """
    deriv_1024 = derivatives.upsert_derivative(session, blob.hash, DerivativeKind.THUMB_1024)
    deriv_256 = derivatives.upsert_derivative(session, blob.hash, DerivativeKind.THUMB_256)
    glb_path = derivatives.derivative_path(settings, blob.hash, DerivativeKind.GLB)
    with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
        rendered_png = Path(tmp) / "render.png"
        try:
            render.render_glb_png(glb_path, rendered_png, size=1024, camera=THUMB_CAMERA)
        except Exception as exc:
            derivatives.mark_derivative(
                session, deriv_1024, status=DerivativeStatus.FAILED, tool="f3d", error=str(exc)
            )
            derivatives.mark_derivative(
                session, deriv_256, status=DerivativeStatus.FAILED, tool="f3d", error=str(exc)
            )
            raise
        _publish_image_thumbs(session, settings, blob.hash, rendered_png, "f3d")


def _render_thumb_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    """``render_thumb``'s ``StepFn``: skip outright once both thumb
    derivatives are already ``ok`` -- covers the `3mf` case where
    `extract_embedded_thumbs` already served a thumbnail from the slicer's
    own embedded preview and there's nothing left for this step to do.
    """
    if _thumbs_already_ok(session, blob.hash):
        return "skipped"

    if blob.format in _IMAGE_FORMATS:
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            path = derivatives.fetch_blob_to_temp(
                session, settings, blob.hash, Path(tmp), f".{blob.format.value}"
            )
            _publish_image_thumbs(session, settings, blob.hash, path, "pillow")
        return "done"

    if blob.format == BlobFormat.PDF:
        # First page via pypdfium2 (already a dependency for label PNGs).
        with tempfile.TemporaryDirectory(prefix="tdmm-pipe-") as tmp:
            path = derivatives.fetch_blob_to_temp(session, settings, blob.hash, Path(tmp), ".pdf")
            page_png = Path(tmp) / "page1.png"
            try:
                thumbs.render_pdf_first_page(path, page_png)
            except ValueError as exc:
                for kind in (DerivativeKind.THUMB_1024, DerivativeKind.THUMB_256):
                    d = derivatives.upsert_derivative(session, blob.hash, kind)
                    derivatives.mark_derivative(
                        session, d, status=DerivativeStatus.FAILED, tool="pdfium", error=str(exc)
                    )
                raise
            _publish_image_thumbs(session, settings, blob.hash, page_png, "pdfium")
        return "done"

    glb_deriv = _glb_derivative(session, blob.hash)
    if glb_deriv is None or glb_deriv.status != DerivativeStatus.OK:
        raise RuntimeError("glb missing")
    _render_mesh_thumb(session, settings, blob)
    return "done"


@pipeline_step("render_thumb")
def render_thumb(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "render_thumb", _render_thumb_step)


# ---------------------------------------------------------------------------
# extract_parts: keep the parts of a multi-part 3MF / STEP file beside the
# merged GLB (``services.blob_parts``). Runs last, in its own job, and touches
# no other output.
# ---------------------------------------------------------------------------


def _publish_parts_glb(settings: Settings, blob_hash: str, scene: trimesh.Scene) -> None:
    raw = derivatives.parts_glb_path(settings, blob_hash)
    web = derivatives.parts_web_glb_path(settings, blob_hash)
    data = scene.export(file_type="glb")
    if len(data) > parts_mod.MAX_GLB_BYTES:
        raise parts_mod.PartsTooLarge("parts GLB over 1 GiB")
    web.unlink(missing_ok=True)
    derivatives.publish_bytes(data, raw)
    del data
    fd, tmp_name = tempfile.mkstemp(dir=web.parent, prefix=".tdmm-partsweb-", suffix=".glb")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        # -kn keeps the named part nodes; -vp 16 keeps a 0.005 mm step.
        _run_gltfpack(settings, ["-i", str(raw), "-o", str(tmp_path), "-cc", "-kn", "-vp", "16"])
    except (RuntimeError, subprocess.TimeoutExpired):
        logger.warning("gltfpack failed on parts of %s; serving raw", blob_hash, exc_info=True)
        tmp_path.unlink(missing_ok=True)
        return
    derivatives.publish_file(tmp_path, web)


def _build_parts(session: SyncSession, settings: Settings, blob: Blob) -> None:
    """Do the work for a claimed row and record the outcome. Transient errors
    give the attempt back; anything else marks the row ``failed``. Re-raises."""
    blob_hash, fmt = blob.hash, blob.format
    cad_raw = derivatives.cad_raw_path(settings, blob_hash)
    try:
        with tempfile.TemporaryDirectory(prefix="tdmm-parts-") as tmp:
            src = derivatives.fetch_blob_to_temp(
                session, settings, blob_hash, Path(tmp), f".{fmt.value}"
            )
            session.commit()  # no open transaction during a long conversion
            result = parts_mod.extract_parts(src, fmt, Path(tmp), cad_raw=cad_raw)
        count = len(result.parts)
        if count < 2:
            blob_parts.finish(session, blob_hash, PartsStatus.SINGLE, part_count=count)
        else:
            _publish_parts_glb(settings, blob_hash, result.scene)
            blob_parts.finish(
                session, blob_hash, PartsStatus.OK, parts=result.parts, part_count=count
            )
    except parts_mod.PartsTooLarge as exc:
        blob_parts.finish(session, blob_hash, PartsStatus.TOO_LARGE, error=str(exc))
    except Exception as exc:
        session.rollback()
        if _is_transient(exc):
            blob_parts.release(session, blob_hash, str(exc))
        else:
            blob_parts.finish(session, blob_hash, PartsStatus.FAILED, error=str(exc))
            cad_raw.unlink(missing_ok=True)
        raise
    cad_raw.unlink(missing_ok=True)


def _extract_parts_step(
    session: SyncSession, settings: Settings, backend: StorageBackend, blob: Blob
) -> StepOutcome:
    if not blob_parts.claim(session, blob.hash):
        derivatives.cad_raw_path(settings, blob.hash).unlink(missing_ok=True)
        if error := blob_parts.failure(session, blob.hash):
            raise RuntimeError(error)  # the job must not read as a success
        return "skipped"
    _build_parts(session, settings, blob)
    return "done"


# reject_on_worker_lost: a killed child redelivers once more; ``claim``'s
# attempt cap ends it.
@pipeline_step("extract_parts", reject_on_worker_lost=True)
def extract_parts(job_id: str, blob_hash: str) -> None:
    run_step(job_id, blob_hash, "extract_parts", _extract_parts_step)


def _next_parts_blob(session: SyncSession, skip: list[str]) -> str | None:
    """One 3MF/STEP blob still needing parts, live files first. Blobs with a
    pipeline job in flight are that job's business."""
    in_flight = (
        select(File.blob_hash)
        .join(Job, and_(Job.subject_type == "file", Job.subject_id == File.id))
        .where(
            Job.type.in_(list(STEP_TASKS)),
            Job.state.in_([jobs.STATE_QUEUED, jobs.STATE_RUNNING]),
        )
    )
    return session.execute(
        select(Blob.hash)
        .join(File, File.blob_hash == Blob.hash)
        .join(Revision, Revision.id == File.revision_id)
        .join(Model, Model.id == Revision.model_id)
        .outerjoin(BlobParts, BlobParts.blob_hash == Blob.hash)
        .where(
            Blob.format.in_([BlobFormat.THREEMF, BlobFormat.STEP]),
            File.verified_at.is_not(None),
            or_(
                BlobParts.blob_hash.is_(None),
                BlobParts.version < blob_parts.PARTS_VERSION,
                BlobParts.status == PartsStatus.PENDING,
            ),
            Blob.hash.not_in(skip),
            Blob.hash.not_in(in_flight),
        )
        .group_by(Blob.hash)
        .order_by(func.bool_and(Model.deleted_at.is_not(None)), Blob.hash)
        .limit(1)
    ).scalar_one_or_none()


# Advisory lock id: one ``backfill_parts`` run at a time across all workers.
PARTS_BACKFILL_LOCK = 0x50415254  # "PART"


@contextlib.contextmanager
def _sole_parts_backfill() -> Iterator[bool]:
    """Yields whether this run holds the lock. Session-level, on its own
    autocommit connection (never idle in transaction); a killed worker's
    connection drops, which frees it."""
    with base.get_sync_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        held = conn.scalar(select(func.pg_try_advisory_lock(PARTS_BACKFILL_LOCK)))
        try:
            yield held
        finally:
            if held:
                try:
                    conn.execute(select(func.pg_advisory_unlock(PARTS_BACKFILL_LOCK)))
                except Exception:  # noqa: BLE001 - dropping the connection frees it too
                    conn.invalidate()


def _backfill_one_parts_blob(skip: list[str]) -> int | None:
    """Parts for the next blob (1 if built). ``None``: nothing left."""
    settings = get_settings()
    done = 0
    with base.sync_session() as session:
        blob_hash = _next_parts_blob(session, skip)
        if blob_hash is None:
            return None
        blob = session.execute(
            select(Blob).where(Blob.hash == blob_hash).with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if blob is None:  # someone else has the row
            skip.append(blob_hash)
            session.rollback()
        elif blob_parts.claim(session, blob_hash):  # commits, releasing the row lock
            try:
                _build_parts(session, settings, session.get(Blob, blob_hash))
                done = 1
            except Exception as exc:
                logger.warning("parts backfill failed for %s", blob_hash, exc_info=True)
                if _is_transient(exc):
                    session.rollback()
                    blob_parts.forget(session, blob_hash)
                    skip.append(blob_hash)
    return done


@celery_app.task(
    name="app.tasks.pipeline.backfill_parts",
    soft_time_limit=PIPELINE_SOFT_TIME_LIMIT_S,
    time_limit=PIPELINE_TIME_LIMIT_S,
    reject_on_worker_lost=True,
)
def backfill_parts(skip: list[str] | None = None) -> int:
    """Self-draining task (run at worker start): one blob per run. ``skip``
    holds blobs this drain could not read; the next start tries them again.
    A second chain ends at once: the one holding the lock drains the rest."""
    skip = list(skip or [])
    countdown = 30
    try:
        with _sole_parts_backfill() as held:
            if not held:
                return 0
            done = _backfill_one_parts_blob(skip)
        if done is None:
            return 0
    except Exception:  # other chains have ended, so this one must not die
        logger.warning("parts backfill run failed", exc_info=True)
        done, countdown = 0, 300
    backfill_parts.apply_async(kwargs={"skip": skip}, countdown=countdown)
    return done


# ---------------------------------------------------------------------------
# render_assembly_thumb (Task 6; SPEC pipeline row 6): NOT a `@pipeline_step`
# -- its subject is a REVISION, not a file/blob, so it manages its own job
# transitions the same way `app.tasks.ingest.store_to_backend` does, rather
# than going through `run_step`. Triggered by `maybe_enqueue_assembly_sync`/
# `maybe_enqueue_assembly_async` above whenever a revision's mesh/cad content
# becomes fully converted; always re-renders (the revision's file
# composition may have changed since the last run) rather than skipping on
# an existing `ok` `assembly_thumbs` row.
# ---------------------------------------------------------------------------


def _revision_glb_paths(session: SyncSession, settings: Settings, revision_id: int) -> list[Path]:
    """Ok `glb` derivative paths for every file in `revision_id`, in
    `rel_path` order -- gcode/image files (no `glb` at all) and any mesh/cad
    file whose conversion hasn't finished or failed are silently excluded,
    not a reason to fail the whole assembly render (a partial assembly is
    still more useful than none; `maybe_enqueue_assembly_sync`'s readiness
    check is what keeps this from firing on an obviously-incomplete
    revision in the first place).
    """
    blob_hashes = session.execute(
        select(File.blob_hash)
        .join(Derivative, Derivative.blob_hash == File.blob_hash)
        .where(
            File.revision_id == revision_id,
            Derivative.kind == DerivativeKind.GLB,
            Derivative.status == DerivativeStatus.OK,
        )
        .order_by(File.rel_path)
    ).scalars()
    return [
        derivatives.derivative_path(settings, blob_hash, DerivativeKind.GLB)
        for blob_hash in blob_hashes
    ]


@celery_app.task(name="app.tasks.pipeline.render_assembly_thumb")
def render_assembly_thumb(job_id: str, revision_id: int) -> None:
    settings = get_settings()
    try:
        with base.sync_session() as session:
            jobs.mark_running(session, job_id)
            derivatives.upsert_assembly_thumb(session, revision_id)
            glb_paths = _revision_glb_paths(session, settings, revision_id)

        if not glb_paths:
            with base.sync_session() as session:
                derivatives.mark_assembly_thumb(
                    session, revision_id, status=DerivativeStatus.UNSUPPORTED
                )
                jobs.mark_done(session, job_id)
            return

        scene = trimesh.Scene()
        for glb_path in glb_paths:
            scene.add_geometry(trimesh.load(glb_path))

        dest = derivatives.assembly_thumb_path(settings, revision_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-assembly-", suffix=".png")
        os.close(fd)
        tmp_png = Path(tmp_name)
        try:
            with tempfile.TemporaryDirectory(prefix="tdmm-assembly-") as tmp:
                merged_glb = Path(tmp) / "merged.glb"
                scene.export(merged_glb, file_type="glb")
                render.render_glb_png(merged_glb, tmp_png, size=1024, camera=THUMB_CAMERA)
        except BaseException:
            tmp_png.unlink(missing_ok=True)
            raise
        derivatives.publish_file(tmp_png, dest)

        with base.sync_session() as session:
            derivatives.mark_assembly_thumb(
                session, revision_id, status=DerivativeStatus.OK, local_path=str(dest)
            )
            jobs.mark_done(session, job_id)
    except Exception as exc:
        with base.sync_session() as session:
            derivatives.mark_assembly_thumb(
                session, revision_id, status=DerivativeStatus.FAILED, error=str(exc)
            )
            jobs.mark_failed(session, job_id, str(exc))
        raise


@celery_app.task(name="app.tasks.pipeline.reap_stuck_jobs")
def reap_stuck_jobs() -> int:
    """Fail pipeline-step jobs left ``running`` past the hard time limit (+
    grace): a hard-killed step never reaches its own failure handler, so
    without this the row (and the UI) shows it running forever."""
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=PIPELINE_STALE_AFTER_S)
    with base.sync_session() as session:
        stuck = session.execute(
            select(Job.id, Job.type, File.blob_hash, Blob.format)
            .outerjoin(File, and_(Job.subject_type == "file", File.id == Job.subject_id))
            .outerjoin(Blob, Blob.hash == File.blob_hash)
            .where(
                Job.type.in_([*STEP_TASKS, "render_assembly_thumb"]),
                Job.state == jobs.STATE_RUNNING,
                Job.updated_at < cutoff,
            )
        ).all()
        for jid, *_ in stuck:
            jobs.mark_failed(session, str(jid), "step exceeded its time limit (worker killed)")
        interrupted = blob_parts.fail_stale(session, PIPELINE_STALE_AFTER_S)
    if interrupted:  # their jobs are failed now, so the backfill may take them
        backfill_parts.apply_async()
    for jid, step, blob_hash, fmt in stuck:
        if blob_hash is not None:
            _parts_after_failure(str(jid), blob_hash, step, fmt, "worker killed")
    return len(stuck)
