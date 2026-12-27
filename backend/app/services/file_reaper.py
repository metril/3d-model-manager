"""Reaper for ingest-orphaned ``File`` rows:

* ``verified_at IS NULL`` whose latest ``store_to_backend`` job failed/died
  more than an hour ago, when its bytes are wrong or its spool file is gone;
* ``verified_at IS NULL`` with no ``store_to_backend`` job at all, older than
  an hour: verified if its object exists and matches, else the row (never an
  object) is dropped;
* ``*.replaced-<hex>`` tombstones left by an upload-replace that crashed
  between enqueue and deleting the old row, once the replacing file's job has
  finished and is an hour old (or restored to its original name when the
  replacing file no longer exists).

Each is deleted like ``library._hard_delete_file_row`` (object only when
``pending_deletes`` finds nothing else using it, model ``updated_at`` bump, assembly
re-check) plus its leftover spool file. Files with a queued/running job are
never touched.
"""

from __future__ import annotations

import errno
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select
from sqlalchemy.orm import Session as SyncSession

from app.config import Settings
from app.models import Job
from app.models.library import File, Model, Revision
from app.models.storage import FileLocation
from app.services import jobs as jobs_service
from app.services import layout, pending_deletes, spool
from app.services.storage_backends import (
    get_default_backend_row_sync,
    resolve_backend_for_file_sync,
    resolve_default_backend_sync,
)
from app.tasks.celery_app import LONG_TIME_LIMIT_S

log = logging.getLogger(__name__)

REAP_AFTER = timedelta(minutes=60)
# Longer than any task runs.
_STAGING_MAX_AGE = REAP_AFTER + timedelta(seconds=LONG_TIME_LIMIT_S)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Exactly what an upload-replace appends; a user's own name may contain less.
_TOMBSTONE = r"\.replaced-[0-9a-f]{32}$"


def _latest_jobs_subq(cutoff: datetime):
    """Latest ``store_to_backend`` job per file (DISTINCT ON), older than cutoff."""
    return (
        select(Job.subject_id, Job.state, Job.id, Job.created_at, Job.error)
        .where(Job.subject_type == "file", Job.type == "store_to_backend")
        .distinct(Job.subject_id)
        .order_by(Job.subject_id, Job.created_at.desc(), Job.id.desc())
        .subquery()
    )


def _verify_if_stored(session: SyncSession, settings: Settings, file: File) -> bool:
    """Mark ``file`` verified when its bytes are on storage and match."""
    backend = resolve_backend_for_file_sync(session, settings, file)
    # A backend that does not answer is not an absent object: let that raise.
    try:
        if not backend.exists(file.storage_path):
            return False
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:
            raise
        return False
    if not layout.object_matches(backend, file.storage_path, file.blob_hash):
        return False
    now = datetime.now(UTC)
    file.verified_at = now
    for loc in session.execute(
        select(FileLocation).where(
            FileLocation.file_id == file.id, FileLocation.verified_at.is_(None)
        )
    ).scalars():
        loc.verified_at = now
    session.commit()
    return True


def _delete(
    session: SyncSession,
    settings: Settings,
    file: File,
    job_id: object | None,
    *,
    keep_object: bool = False,
    down: set[int] | None = None,
) -> None:
    revision_id, blob_hash = file.revision_id, file.blob_hash
    targets = [] if keep_object else pending_deletes.targets_sync(session, file)
    model = session.scalar(
        select(Model)
        .join(Revision, Revision.model_id == Model.id)
        .where(Revision.id == revision_id)
    )
    queued = pending_deletes.queue_sync(session, targets)
    session.delete(file)
    if model is not None:
        model.updated_at = func.now()
    # Commit the row delete first; storage cleanup is best-effort afterwards.
    session.commit()
    pending_deletes.purge(settings, queued, down)
    if job_id is not None:
        spool.spool_path(settings, job_id).unlink(missing_ok=True)
    from app.tasks.pipeline import maybe_enqueue_assembly_sync

    maybe_enqueue_assembly_sync(session, blob_hash=blob_hash)


def _requeue_waiting(session: SyncSession, settings: Settings) -> None:
    """Run again the store jobs that waited for storage, if it answers now; end
    those whose file is gone."""
    rows = session.execute(
        jobs_service.waiting_store_jobs(Job.id, File.id, File.storage_path).outerjoin(
            File, File.id == Job.subject_id
        )
    ).all()
    waiting = []
    for job_id, file_id, storage_path in rows:
        if file_id is not None:
            waiting.append((job_id, file_id, storage_path))
            continue
        jobs_service.mark_failed(session, str(job_id), "file no longer exists")
        spool.discard(settings, [job_id])
    if not waiting:
        return
    from app.tasks.ingest import store_to_backend

    try:
        backend, _ = resolve_default_backend_sync(session, settings)
        backend.exists(waiting[0][2])
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        log.warning("%d store jobs still wait for storage", len(waiting), exc_info=True)
        return
    for job_id, file_id, _path in waiting:
        path = spool.spool_path(settings, job_id)
        # Claim it: a delete may have ended the job since it was read. A new age,
        # so a failure for another reason gets the usual hour.
        claimed = session.execute(
            jobs_service.waiting_store_jobs(Job).where(Job.id == job_id).with_for_update()
        ).scalar_one_or_none()
        if claimed is None:
            session.commit()
            continue
        if not path.is_file():
            jobs_service.mark_failed(session, str(job_id), "spool file no longer exists")
            continue
        claimed.created_at = func.now()
        claimed.error = None
        session.commit()
        args = [str(job_id), file_id, str(path)]
        try:
            store_to_backend.apply_async(args=args, task_id=str(job_id))
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            session.rollback()
            log.exception("could not queue store job %s again", job_id)
            jobs_service.mark_waiting(session, str(job_id), "could not queue the store")


def _sweep_spool(session: SyncSession, settings: Settings, now: datetime) -> None:
    """Remove the spool files nothing needs any more: one rule, whichever way
    their row went."""
    root = spool.spool_dir(settings)
    if not root.is_dir():
        return
    entries = [p for p in root.iterdir() if p.is_file()]
    ids = [uuid.UUID(p.name) for p in entries if _UUID.fullmatch(p.name)]
    known = {str(i) for i in session.scalars(select(Job.id).where(Job.id.in_(ids)))}
    needed = {str(i) for i in session.scalars(jobs_service.unstored_jobs().where(Job.id.in_(ids)))}
    for path in entries:
        # Without a job it may belong to a task still staging its files.
        age = REAP_AFTER if path.name in known else _STAGING_MAX_AGE
        try:
            idle = now.timestamp() - path.stat().st_mtime
            if path.name not in needed and idle > age.total_seconds():
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("could not remove spool file %s", path, exc_info=True)


def reap_unverified_files_sync(
    session: SyncSession, settings: Settings, now: datetime | None = None
) -> int:
    down: set[int] = set()  # backends that did not answer in this run
    _requeue_waiting(session, settings)
    _sweep_spool(session, settings, now or datetime.now(UTC))
    pending_deletes.retry_sync(session, settings, down)
    default = get_default_backend_row_sync(session)
    default_id = default.id if default else None
    cutoff = (now or datetime.now(UTC)) - REAP_AFTER
    latest = _latest_jobs_subq(cutoff)
    reaped = 0

    # 1. Unverified files whose store job is dead.
    targets: list[tuple[File, object | None]] = [
        (f, jid)
        for f, jid, error in session.execute(
            select(File, latest.c.id, latest.c.error)
            .join(latest, latest.c.subject_id == File.id)
            .where(
                File.verified_at.is_(None),
                latest.c.created_at < cutoff,
                latest.c.state.in_((jobs_service.STATE_FAILED, jobs_service.STATE_DEAD)),
            )
        ).all()
        # An accepted upload that can still be stored is the person's to delete.
        if (error or "").startswith("hash mismatch")
        or not spool.spool_path(settings, jid).is_file()
    ]

    # 1b. Unverified files that never got a store job at all.
    has_job = select(Job.id).where(
        Job.subject_type == "file", Job.type == "store_to_backend", Job.subject_id == File.id
    )
    # Such a row may still have its bytes (version copies were once left
    # unverified): verify it then, and never delete an object for this case.
    jobless: set[int] = set()
    for f in (
        session.execute(
            select(File).where(
                File.verified_at.is_(None),
                File.created_at < cutoff,
                ~has_job.exists(),
            )
        )
        .scalars()
        .all()
    ):
        fid, backend_id = f.id, f.backend_id or default_id
        if backend_id in down:
            continue
        try:
            if _verify_if_stored(session, settings, f):
                continue
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            if pending_deletes.unreachable(exc) and backend_id is not None:
                pending_deletes.mark_down(down, backend_id, exc)
            session.rollback()
            log.exception("could not check unverified file %s", fid)
            continue
        jobless.add(fid)
        targets.append((f, None))

    # 2. Tombstones whose replacing file's job finished long ago.
    for t in session.execute(select(File).where(File.rel_path.regexp_match(_TOMBSTONE))).scalars():
        base_path = re.sub(_TOMBSTONE, "", t.rel_path)
        new_id = session.scalar(
            select(File.id).where(File.revision_id == t.revision_id, File.rel_path == base_path)
        )
        if new_id is None:
            # The replacing file is gone (reaped/deleted) and nothing took its
            # place: the old file would be stranded under its tombstone name.
            # Put it back where the user left it.
            t.rel_path = base_path
            try:
                session.commit()
                reaped += 1
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                session.rollback()
                log.exception("tombstone restore failed for file %s", t.id)
            continue
        state = session.scalar(
            select(latest.c.state).where(
                latest.c.subject_id == new_id, latest.c.created_at < cutoff
            )
        )
        if state == jobs_service.STATE_DONE:
            targets.append((t, None))

    for file, jid in targets:
        fid = file.id
        try:
            _delete(session, settings, file, jid, keep_object=fid in jobless, down=down)
            reaped += 1
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            session.rollback()
            log.exception("file reap failed for file %s", fid)
    return reaped
