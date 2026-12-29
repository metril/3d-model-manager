"""Old versions of a model: to the trash, back, and gone (the web app only).

The current version never goes. A version in the trash keeps its files, notes,
assembly, guide and progress and is hidden from every read; storage-side code
still sees its files. Purging sends stored objects through ``pending_deletes``
and leaves ``Blob`` rows to the blob sweep. Print history stays: whatever
pointed at a purged file is moved to a file with the same content, where there
is one.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from billiard.exceptions import SoftTimeLimitExceeded
from fastapi import HTTPException, status
from sqlalchemy import case, func, or_, select, true
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner_or_admin
from app.config import Settings
from app.models import (
    AuditLog,
    File,
    FilePart,
    Model,
    PrintBatch,
    PrintJob,
    PrintQueueEntry,
    Project,
    ProjectItem,
    Revision,
    SliceJob,
)
from app.models.enums import PrintJobState, QueueState
from app.models.storage import FileLocation
from app.services import assembly_views, derivatives, library, pending_deletes, spool
from app.services import jobs as jobs_service
from app.services.mcp_guard import deny_over_mcp
from app.services.slice_jobs import ACTIVE_STATES

log = logging.getLogger(__name__)

_QUEUED = (
    QueueState.WAITING,
    QueueState.SLICING,
    QueueState.READY,
    QueueState.DISPATCHED,
    QueueState.HELD,
)
_PRINTING = (
    PrintJobState.QUEUED,
    PrintJobState.UPLOADING,
    PrintJobState.STARTING,
    PrintJobState.PRINTING,
    PrintJobState.PAUSED,
)
# What keeps its meaning on another file of the same content.
_FILE_REFS = (
    PrintJob.file_id,
    PrintQueueEntry.file_id,
    PrintQueueEntry.sliced_file_id,
    SliceJob.file_id,
    SliceJob.sliced_file_id,
    PrintBatch.file_id,
    ProjectItem.file_id,
    FilePart.part_file_id,
)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail)


def _missing(revision_id: int) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"revision {revision_id} not found")


def _audit(db, ctx: AuthContext | None, action: str, model_id: int, ids: list[int]) -> None:
    uid = ctx.user.id if ctx else None
    payload = {"model_id": model_id, "revision_ids": ids}
    db.add(AuditLog(user_id=uid, created_by_user_id=uid, action=action, payload=payload))


async def _locked_model(db: AsyncSession, ctx: AuthContext, model_id: int, verb: str) -> Model:
    model = await library.get_model_by_id(db, model_id)
    await library.lock_model_row(db, model)
    require_owner_or_admin(ctx, model.created_by_user_id, verb, "model")
    return model


# -- to the trash ----------------------------------------------------------


async def trash_revision(db: AsyncSession, ctx: AuthContext, revision_id: int) -> None:
    deny_over_mcp()
    revision = await db.get(Revision, revision_id) if 0 < revision_id < 2**63 else None
    if revision is None:
        raise _missing(revision_id)
    model = await _locked_model(db, ctx, revision.model_id, "delete a revision of")
    if model.current_revision_id == revision_id:
        raise _conflict("this is the current revision, which cannot be deleted")
    # Another request may have trashed it while this one waited for the lock.
    await db.refresh(revision)
    if revision.deleted_at:
        raise _missing(revision_id)
    await _trash(db, ctx, model, [revision_id])


async def trash_older(db: AsyncSession, ctx: AuthContext, model_id: int) -> int:
    """Every version but the current one, all or nothing."""
    deny_over_mcp()
    model = await _locked_model(db, ctx, model_id, "delete a revision of")
    if model.current_revision_id is None:
        raise _conflict("this model has no current revision")
    ids = list(
        await db.scalars(
            select(Revision.id).where(
                Revision.model_id == model.id,
                Revision.id != model.current_revision_id,
                Revision.deleted_at.is_(None),
            )
        )
    )
    if ids:
        await _trash(db, ctx, model, ids)
    return len(ids)


async def _trash(db: AsyncSession, ctx: AuthContext, model: Model, ids: list[int]) -> None:
    files = list(
        await db.scalars(
            select(File).where(File.revision_id.in_(ids)).order_by(File.id).with_for_update()
        )
    )
    await db.run_sync(_refuse_in_use, ctx, model.id, ids, files)
    await db.run_sync(_repoint_live, model.id, ids, files)
    await db.execute(
        sa_update(Revision)
        .where(Revision.id.in_(ids))
        .values(deleted_at=datetime.now(UTC), deleted_by_user_id=ctx.user.id)
    )
    await db.execute(sa_update(Model).where(Model.id == model.id).values(updated_at=func.now()))
    _audit(db, ctx, "revision.trash", model.id, ids)
    await db.commit()


# -- out of the trash ------------------------------------------------------


async def _trashed(db: AsyncSession, ids: list[int]) -> dict[int, list[int]]:
    """``{model id: revision ids}``; 404 unless all are in the trash, their models not."""
    unique = list(dict.fromkeys(ids))
    rows = (
        await db.execute(
            select(Revision.id, Revision.model_id)
            .join(Model, Model.id == Revision.model_id)
            .where(
                Revision.id.in_([i for i in unique if 0 < i < 2**63]),
                Revision.deleted_at.is_not(None),
                Model.deleted_at.is_(None),
            )
        )
    ).all()
    if bad := sorted(set(unique) - {r for r, _ in rows}):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"revisions not found: {bad}")
    out: dict[int, list[int]] = {}
    for revision_id, model_id in sorted(rows, key=lambda r: (r[1], r[0])):
        out.setdefault(model_id, []).append(revision_id)
    return out


async def restore(db: AsyncSession, ctx: AuthContext, ids: list[int]) -> int:
    deny_over_mcp()
    count = 0
    for model_id, revision_ids in (await _trashed(db, ids)).items():
        await _locked_model(db, ctx, model_id, "restore a revision of")
        done = await db.execute(
            sa_update(Revision)
            .where(Revision.id.in_(revision_ids), Revision.deleted_at.is_not(None))
            .values(deleted_at=None, deleted_by_user_id=None)
        )
        count += done.rowcount
        _audit(db, ctx, "revision.restore", model_id, revision_ids)
    await db.commit()
    return count


async def purge(db: AsyncSession, settings: Settings, ctx: AuthContext, ids: list[int]) -> int:
    deny_over_mcp()
    grouped = await _trashed(db, ids)
    # Ownership of every one before anything goes.
    for model_id in grouped:
        model = await library.get_model_by_id(db, model_id)
        require_owner_or_admin(ctx, model.created_by_user_id, "delete a revision of", "model")
    # All locked and checked first: each model commits on its own below.
    for model_id, revision_ids in grouped.items():
        await db.run_sync(_check_purge, ctx, model_id, revision_ids)
    count = 0
    down: set[int] = set()
    for model_id, revision_ids in grouped.items():
        await _locked_model(db, ctx, model_id, "delete a revision of")
        done = await db.run_sync(_purge_rows, ctx, model_id, revision_ids)
        _audit(db, ctx, "revision.purge", model_id, done.revision_ids)
        await db.commit()
        _discard_local(settings, done)
        await pending_deletes.purge_async(settings, done.queued, down)
        count += len(done.revision_ids)
    return count


def _check_purge(
    session: Session, ctx: AuthContext, model_id: int, revision_ids: Sequence[int]
) -> None:
    files = list(session.scalars(select(File).where(File.revision_id.in_(revision_ids))))
    _refuse_in_use(session, ctx, model_id, revision_ids, files)


def auto_purge_sync(session: Session, settings: Settings, cutoff: datetime) -> int:
    """Purge versions trashed before ``cutoff``; those of a trashed model wait for it."""
    deny_over_mcp()
    rows = session.execute(
        select(Revision.model_id, Revision.id)
        .join(Model, Model.id == Revision.model_id)
        .where(Revision.deleted_at < cutoff, Model.deleted_at.is_(None))
        .order_by(Revision.id)
    ).all()
    count = 0
    down: set[int] = set()
    for model_id, revision_id in rows:
        try:
            library.lock_model_row_sync(session, model_id)
            done = _purge_rows(session, None, model_id, [revision_id])
            _audit(session, None, "revision.auto_purge", model_id, done.revision_ids)
            session.commit()
            _discard_local(settings, done)
            pending_deletes.purge(settings, done.queued, down)
            count += len(done.revision_ids)
        except SoftTimeLimitExceeded:
            raise
        except HTTPException as exc:
            session.rollback()
            log.info("trash auto-purge skipped revision %s: %s", revision_id, exc.detail)
        except Exception:
            session.rollback()
            log.exception("trash auto-purge failed for revision %s", revision_id)
    return count


@dataclass
class _Purged:
    revision_ids: list[int]
    queued: list[int]
    spooled: list[uuid.UUID]


def _discard_local(settings: Settings, done: _Purged) -> None:
    spool.discard(settings, done.spooled)
    assembly_views.remove_images(settings, done.revision_ids)
    for revision_id in done.revision_ids:
        derivatives.assembly_thumb_path(settings, revision_id).unlink(missing_ok=True)


def _purge_rows(
    session: Session, ctx: AuthContext | None, model_id: int, revision_ids: Sequence[int]
) -> _Purged:
    """Drop the rows and queue the stored objects, in the caller's transaction,
    which holds the model lock. A version restored meanwhile is left alone."""
    ids = list(
        session.scalars(
            select(Revision.id).where(
                Revision.id.in_(revision_ids), Revision.deleted_at.is_not(None)
            )
        )
    )
    files = list(
        session.scalars(
            select(File)
            .where(File.revision_id.in_(ids))
            .order_by(File.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    file_ids = [f.id for f in files]
    _refuse_in_use(session, ctx, model_id, ids, files)
    dropped = jobs_service.drop_waiting_sync(session, file_ids)
    if any(library.file_store_pending_sync(session, f) for f in files):
        raise _conflict("a file is still processing; retry once stored")
    _move_references(session, model_id, ids, files)

    # A row never stored may share its key with a file that is not ours.
    stored = {f.id: f for f in files if f.verified_at is not None}
    targets = [(f.backend_id, f.storage_path) for f in stored.values()]
    targets += [
        (loc.backend_id, stored[loc.file_id].storage_path)
        for loc in session.scalars(
            select(FileLocation).where(FileLocation.file_id.in_(list(stored)))
        )
    ]
    queued = pending_deletes.queue_sync(session, targets)
    # The database takes files, notes, assembly, guide and design sources along.
    session.execute(sa_delete(Revision).where(Revision.id.in_(ids)))
    return _Purged(ids, queued, dropped)


def _refuse_in_use(
    session: Session,
    ctx: AuthContext | None,
    model_id: int,
    revision_ids: Sequence[int],
    doomed: list[File],
) -> None:
    """409 while something that may still print uses a file of these versions."""
    file_ids = [f.id for f in doomed]
    checks = (
        (
            select(PrintQueueEntry.id).where(
                PrintQueueEntry.state.in_(_QUEUED),
                or_(
                    PrintQueueEntry.file_id.in_(file_ids),
                    PrintQueueEntry.sliced_file_id.in_(file_ids),
                ),
            ),
            "a file of this revision is in the print queue; remove it from the queue first",
        ),
        (
            select(SliceJob.id).where(
                SliceJob.state.in_(ACTIVE_STATES),
                or_(SliceJob.file_id.in_(file_ids), SliceJob.sliced_file_id.in_(file_ids)),
            ),
            "a file of this revision is being sliced; wait for it or cancel it",
        ),
        (
            select(PrintJob.id).where(
                PrintJob.state.in_(_PRINTING), PrintJob.file_id.in_(file_ids)
            ),
            "a file of this revision is being printed; wait for the print to end",
        ),
    )
    for stmt, reason in checks:
        if session.scalar(stmt.limit(1)) is not None:
            raise _conflict(reason)
    _refuse_lost(session, ctx, model_id, revision_ids, doomed)


def _refuse_lost(
    session: Session,
    ctx: AuthContext | None,
    model_id: int,
    revision_ids: Sequence[int],
    doomed: list[File],
) -> None:
    """What can't move to an identical live file and would be left naming the
    whole model, which prints its newest file instead."""
    kept = set(
        session.scalars(
            select(File.blob_hash)
            .join(Revision, Revision.id == File.revision_id)
            .where(
                Revision.model_id == model_id,
                Revision.id.not_in(revision_ids),
                Revision.deleted_at.is_(None),
                File.verified_at.is_not(None),
                File.blob_hash.in_({f.blob_hash for f in doomed}),
            )
        )
    )
    lost = [f.id for f in doomed if f.blob_hash not in kept]
    if not lost:
        return
    # Batches are private to their creator and reviewers: name only one the
    # caller may see. Every signed-in user sees every project.
    owners = session.execute(
        select(PrintBatch.name, PrintBatch.created_by_user_id)
        .where(PrintBatch.file_id.in_(lost), PrintBatch.status.in_(("draft", "dispatching")))
        .order_by(PrintBatch.id)
    ).all()
    if owners:
        sees_all = ctx is None or ctx.is_admin or ctx.can("queue:review")
        seen = next((n for n, by in owners if sees_all or by == ctx.user.id), None)
        which = "a batch" if seen is None else f"batch {seen!r}"
        then = "" if seen is None else "; delete the batch first"
        raise _conflict(f"{which} uses a file of this revision{then}")
    project = session.scalar(
        select(Project.name)
        .join(ProjectItem, ProjectItem.project_id == Project.id)
        .where(ProjectItem.file_id.in_(lost))
        .limit(1)
    )
    if project is not None:
        raise _conflict(f"project {project!r} lists a file of this revision; change it first")
    entry = session.scalar(
        select(PrintQueueEntry.id)
        .where(
            PrintQueueEntry.state.in_((QueueState.FAILED, QueueState.SKIPPED)),
            or_(PrintQueueEntry.file_id.in_(lost), PrintQueueEntry.sliced_file_id.in_(lost)),
        )
        .limit(1)
    )
    if entry is not None:
        raise _conflict(
            f"failed or skipped print #{entry} in the queue uses a file of this revision; "
            "remove it first"
        )


def _identical(
    session: Session, model_id: int, revision_ids: Sequence[int], doomed: list[File]
) -> tuple[dict[int, int], set[int]]:
    """``({doomed file: identical file elsewhere in the model}, those of them
    whose identical file is itself in the trash)``; a live one is preferred."""
    current = session.scalar(select(Model.current_revision_id).where(Model.id == model_id))
    survivors = session.execute(
        select(File, Revision.deleted_at)
        .join(Revision, Revision.id == File.revision_id)
        .where(
            Revision.model_id == model_id,
            Revision.id.not_in(revision_ids),
            File.blob_hash.in_({f.blob_hash for f in doomed}),
            File.verified_at.is_not(None),
        )
    ).all()
    same: dict[str, list[File]] = {}
    trashed: set[int] = set()
    for file, deleted_at in survivors:
        same.setdefault(file.blob_hash, []).append(file)
        if deleted_at:
            trashed.add(file.id)
    moved = {
        old.id: max(
            same[old.blob_hash],
            key=lambda f: (
                f.id not in trashed,
                f.rel_path == old.rel_path,
                f.revision_id == current,
                f.id,
            ),
        ).id
        for old in doomed
        if old.blob_hash in same
    }
    return moved, {old for old, new in moved.items() if new in trashed}


def _repoint_live(
    session: Session, model_id: int, revision_ids: Sequence[int], doomed: list[File]
) -> None:
    """Going to the trash: what may still be dispatched or retried takes the
    identical live file now, as a trashed one can't be. A restore leaves it there."""
    moved, unseen = _identical(session, model_id, revision_ids, doomed)
    moved = {old: new for old, new in moved.items() if old not in unseen}
    if not moved:
        return
    stuck = PrintQueueEntry.state.in_((QueueState.FAILED, QueueState.SKIPPED))
    for column, only in (
        (PrintBatch.file_id, PrintBatch.status.in_(("draft", "dispatching"))),
        (ProjectItem.file_id, true()),
        (PrintQueueEntry.file_id, stuck),
        (PrintQueueEntry.sliced_file_id, stuck),
    ):
        _repoint(session, column, moved, only)


def _repoint(session: Session, column, moved: dict[int, int], *only) -> None:
    session.execute(
        sa_update(column.class_)
        .where(column.in_(list(moved)), *only)
        .values({column.key: case(moved, value=column)})
        .execution_options(synchronize_session=False)
    )


def _move_references(
    session: Session, model_id: int, revision_ids: Sequence[int], doomed: list[File]
) -> None:
    moved, _ = _identical(session, model_id, revision_ids, doomed)
    # A batch's finished prints are its record: they stay, without the file.
    session.execute(
        sa_update(PrintQueueEntry)
        .where(
            PrintQueueEntry.file_id.in_([f.id for f in doomed if f.id not in moved]),
            PrintQueueEntry.state == QueueState.DONE,
            PrintQueueEntry.batch_id.is_not(None),
        )
        .values(file_id=None)
        .execution_options(synchronize_session=False)
    )
    if not moved:
        return
    for column in _FILE_REFS:
        _repoint(session, column, moved)
