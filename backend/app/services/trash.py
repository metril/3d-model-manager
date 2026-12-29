"""Library trash / recycle bin: soft-delete models, restore, purge, and the
retention auto-purge. A trashed ``Model`` keeps its row, revisions and files
(blobs stay in storage) until purged; every library query excludes rows with
``deleted_at`` set. Purging reuses ``library.bulk_hard_delete_models`` (async,
API side) / ``purge_model_sync`` (worker side), which physically remove the
files from every storage backend.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from billiard.exceptions import SoftTimeLimitExceeded
from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy import delete as sa_delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.api.deps import AuthContext, require_owner_or_admin
from app.config import Settings
from app.models import AuditLog, User
from app.models.enums import TRASH_HOLD, QueueState
from app.models.library import Blob, File, Model, PrintQueueEntry, Revision
from app.schemas.trash import TrashItemOut, TrashListOut, TrashRevisionOut
from app.services import (
    assembly_views,
    jobs,
    layout,
    library,
    pending_deletes,
    revision_delete,
    spool,
)
from app.services.app_config import get_app_config
from app.services.mcp_guard import deny_over_mcp
from app.storage.base import StorageBackend
from app.text import noun

log = logging.getLogger(__name__)


def _audit(db, ctx: AuthContext | None, action: str, payload: dict) -> None:
    uid = ctx.user.id if ctx else None
    db.add(AuditLog(user_id=uid, created_by_user_id=uid, action=action, payload=payload))


async def _load(db: AsyncSession, ids: list[int], *, trashed: bool) -> list[Model]:
    unique = list(dict.fromkeys(ids))
    rows = {
        m.id: m for m in (await db.execute(select(Model).where(Model.id.in_(unique)))).scalars()
    }
    bad = [i for i in unique if i not in rows or (rows[i].deleted_at is not None) != trashed]
    if bad:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"{noun(len(bad), 'model')} not found: {sorted(bad)}"
        )
    return [rows[i] for i in unique]


MODEL_IN_TRASH = "model in trash"
_LIVE_QUEUE_STATES = (QueueState.WAITING, QueueState.SLICING, QueueState.READY)


async def _hold_queue_entries(db: AsyncSession, model_ids: list[int]) -> None:
    """Park non-terminal queue entries of trashed models so nothing prints
    them; ``_release_queue_entries`` undoes it on restore."""
    await db.execute(
        update(PrintQueueEntry)
        .where(
            PrintQueueEntry.model_id.in_(model_ids), PrintQueueEntry.state.in_(_LIVE_QUEUE_STATES)
        )
        .values(state=QueueState.HELD, last_error=MODEL_IN_TRASH)
    )


async def _release_queue_entries(db: AsyncSession, model_ids: list[int]) -> None:
    rows = (
        await db.execute(
            select(PrintQueueEntry).where(
                PrintQueueEntry.model_id.in_(model_ids),
                PrintQueueEntry.state.in_((QueueState.HELD, *_LIVE_QUEUE_STATES)),
                PrintQueueEntry.last_error == MODEL_IN_TRASH,
            )
        )
    ).scalars()
    for e in rows:
        from app.services.dispatcher import needs_slice

        resolice = e.file_id is None or (needs_slice(e) and e.sliced_file_id is None)
        e.state = QueueState.WAITING if resolice else QueueState.READY
        e.last_error = None
        if e.hold_reason in (TRASH_HOLD, MODEL_IN_TRASH):
            e.hold_reason = None
        e.print_job_id = None
        e.assigned_printer_id = None
        e.attempts = 0


async def move_to_trash(db: AsyncSession, ctx: AuthContext, ids: list[int]) -> int:
    deny_over_mcp()
    models = await _load(db, ids, trashed=False)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id, "delete", "model")
    now = datetime.now(UTC)
    for m in models:
        m.deleted_at = now
        m.deleted_by_user_id = ctx.user.id
    if models:
        await _hold_queue_entries(db, [m.id for m in models])
        _audit(
            db,
            ctx,
            "model.trash",
            {"model_ids": [m.id for m in models], "slugs": [m.slug for m in models]},
        )
    await db.commit()
    return len(models)


async def restore(db: AsyncSession, ctx: AuthContext, ids: list[int]) -> int:
    deny_over_mcp()
    models = await _load(db, ids, trashed=True)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id, "restore", "model")
    for m in models:
        m.deleted_at = None
        m.deleted_by_user_id = None
    if models:
        await _release_queue_entries(db, [m.id for m in models])
        _audit(db, ctx, "model.restore", {"model_ids": [m.id for m in models]})
    await db.commit()
    return len(models)


async def purge(
    db: AsyncSession,
    backend: StorageBackend,
    settings: Settings,
    ctx: AuthContext,
    ids: list[int],
) -> int:
    deny_over_mcp()
    models = await _load(db, ids, trashed=True)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id, "delete", "model")
    info = {"model_ids": [m.id for m in models], "slugs": [m.slug for m in models]}
    revisions = list(
        await db.scalars(select(Revision.id).where(Revision.model_id.in_(info["model_ids"])))
    )
    try:
        n = await library.bulk_hard_delete_models(db, backend, settings, ids=info["model_ids"])
    except BaseException:
        await db.rollback()
        raise
    finally:
        # a failure part way may already have purged some of the models
        kept = set(await db.scalars(select(Revision.id).where(Revision.id.in_(revisions))))
        assembly_views.remove_images(settings, set(revisions) - kept)
    if n:
        _audit(db, ctx, "model.purge", info)
        await db.commit()
    return n


async def purge_all(
    db: AsyncSession, backend: StorageBackend, settings: Settings, ctx: AuthContext
) -> int:
    """Empty the trash. Admins purge everything; others only their own."""
    deny_over_mcp()
    stmt = select(Model.id).where(Model.deleted_at.is_not(None))
    if not ctx.is_admin:
        stmt = stmt.where(Model.created_by_user_id == ctx.user.id)
    ids = list((await db.execute(stmt)).scalars())
    versions = (
        select(Revision.id)
        .join(Model, Model.id == Revision.model_id)
        .where(Revision.deleted_at.is_not(None), Model.deleted_at.is_(None))
    )
    if not ctx.is_admin:
        versions = versions.where(Model.created_by_user_id == ctx.user.id)
    revision_ids = list(await db.scalars(versions))
    n = await revision_delete.purge(db, settings, ctx, revision_ids) if revision_ids else 0
    return n + (await purge(db, backend, settings, ctx, ids) if ids else 0)


async def list_trash(
    db: AsyncSession, settings: Settings, ctx: AuthContext | None = None
) -> TrashListOut:
    """Admins see the whole trash; others only items they created or trashed."""
    cfg = await get_app_config(db, settings)
    days = cfg.trash_retention_days
    size_sq = (
        select(
            Revision.model_id.label("mid"),
            func.count(File.id).label("n"),
            func.coalesce(func.sum(Blob.size), 0).label("sz"),
        )
        .select_from(Revision)
        .join(Model, Model.id == Revision.model_id)
        .join(File, and_(File.revision_id == Revision.id, library.user_file()))
        .outerjoin(Blob, Blob.hash == File.blob_hash)
        .where(Model.deleted_at.is_not(None))  # only size the trashed models
        .group_by(Revision.model_id)
        .subquery()
    )
    stmt = (
        select(Model, User.username, size_sq.c.n, size_sq.c.sz)
        .outerjoin(User, User.id == Model.deleted_by_user_id)
        .outerjoin(size_sq, size_sq.c.mid == Model.id)
        .where(Model.deleted_at.is_not(None))
        .order_by(Model.deleted_at.desc(), Model.id.desc())
    )
    if ctx is not None and not ctx.is_admin:
        stmt = stmt.where(
            or_(
                Model.created_by_user_id == ctx.user.id,
                Model.deleted_by_user_id == ctx.user.id,
            )
        )
    rows = (await db.execute(stmt)).all()
    items = [
        TrashItemOut(
            id=m.id,
            slug=m.slug,
            name=m.name,
            created_by_user_id=m.created_by_user_id,
            deleted_at=m.deleted_at,
            deleted_by=uname,
            purge_at=(m.deleted_at + timedelta(days=days)) if days > 0 else None,
            file_count=n or 0,
            size_bytes=int(sz or 0),
        )
        for m, uname, n, sz in rows
    ]
    revisions = await _list_revisions(db, days, ctx)
    return TrashListOut(items=items, retention_days=days, revisions=revisions)


# -- worker side -------------------------------------------------------------


async def _list_revisions(
    db: AsyncSession, days: int, ctx: AuthContext | None
) -> list[TrashRevisionOut]:
    """Versions in the trash on their own: those of a trashed model are not listed."""
    stmt = (
        select(Revision, Model, User.username, func.coalesce(func.sum(Blob.size), 0))
        .join(Model, Model.id == Revision.model_id)
        .outerjoin(User, User.id == Revision.deleted_by_user_id)
        .outerjoin(File, and_(File.revision_id == Revision.id, library.user_file()))
        .outerjoin(Blob, Blob.hash == File.blob_hash)
        .where(Revision.deleted_at.is_not(None), Model.deleted_at.is_(None))
        .group_by(Revision.id, Model.id, User.username)
        .order_by(Revision.deleted_at.desc(), Revision.id.desc())
    )
    if ctx is not None and not ctx.is_admin:
        stmt = stmt.where(
            or_(
                Model.created_by_user_id == ctx.user.id,
                Revision.deleted_by_user_id == ctx.user.id,
            )
        )
    return [
        TrashRevisionOut(
            id=r.id,
            model_id=m.id,
            model_slug=m.slug,
            model_name=m.name,
            created_by_user_id=m.created_by_user_id,
            number=r.number,
            name=r.name,
            deleted_at=r.deleted_at,
            deleted_by=username,
            purge_at=r.deleted_at + timedelta(days=days) if days > 0 else None,
            size_bytes=size,
        )
        for r, m, username, size in await db.execute(stmt)
    ]


def purge_model_sync(
    session: SyncSession, settings: Settings, model: Model, down: set[int] | None = None
) -> bool:
    """Physically delete one trashed model: every file's object on its
    primary backend and each replica, the sidecar, then the row. Returns
    False (nothing touched) while any file still has a ``store_to_backend``
    job in flight -- same guard as ``library.bulk_hard_delete_models``; the
    next auto-purge run retries."""
    deny_over_mcp()
    files = list(
        session.execute(
            select(File)
            .join(Revision, File.revision_id == Revision.id)
            .where(Revision.model_id == model.id)
        ).scalars()
    )
    dropped = jobs.drop_waiting_sync(session, [f.id for f in files])
    if any(library.file_store_pending_sync(session, f) for f in files):
        session.rollback()
        return False
    targets = [t for f in files for t in pending_deletes.targets_sync(session, f)]
    targets.append((None, layout.sidecar_key(model.slug)))
    revisions = list(session.scalars(select(Revision.id).where(Revision.model_id == model.id)))
    # Commit the DB delete first; storage cleanup is best-effort afterwards.
    queued = pending_deletes.queue_sync(session, targets)
    session.execute(sa_delete(Model).where(Model.id == model.id))
    session.commit()
    spool.discard(settings, dropped)
    assembly_views.remove_images(settings, revisions)
    pending_deletes.purge(settings, queued, down)
    return True


def auto_purge_sync(session: SyncSession, settings: Settings) -> int:
    """Purge trashed models and versions older than the retention window
    (0 = keep forever)."""
    deny_over_mcp()
    from app.services import schedules  # local: avoids an import cycle

    # The strict read, right before deleting: invalid settings raise, no default.
    days = schedules.require(session, settings, "trash_purge").extra["days"]
    if days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=days)
    models = list(
        session.execute(
            select(Model).where(Model.deleted_at.is_not(None), Model.deleted_at < cutoff)
        ).scalars()
    )
    purged: list[int] = []
    down: set[int] = set()  # unreachable backends, tried once per run
    for m in models:
        mid, slug = m.id, m.slug
        try:
            if purge_model_sync(session, settings, m, down):
                purged.append(mid)
            else:
                log.info("trash auto-purge deferred for model %s (%s): files processing", mid, slug)
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            session.rollback()
            log.exception("trash auto-purge failed for model %s (%s)", mid, slug)
    if purged:
        session.add(AuditLog(action="model.auto_purge", payload={"model_ids": purged}))
        session.commit()
    return len(purged) + revision_delete.auto_purge_sync(session, settings, cutoff)
