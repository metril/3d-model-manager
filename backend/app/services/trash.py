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
from app.models.storage import FileLocation
from app.schemas.trash import TrashItemOut, TrashListOut
from app.services import assembly_views, layout, library, pending_deletes
from app.services.app_config import get_app_config
from app.services.storage_backends import (
    backend_for_id_sync,
    resolve_backend_for_file_sync,
    resolve_default_backend_sync,
)
from app.storage.base import StorageBackend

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
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"model(s) not found: {sorted(bad)}")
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
    models = await _load(db, ids, trashed=False)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id)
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
    models = await _load(db, ids, trashed=True)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id)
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
    models = await _load(db, ids, trashed=True)
    for m in models:
        require_owner_or_admin(ctx, m.created_by_user_id)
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
    stmt = select(Model.id).where(Model.deleted_at.is_not(None))
    if not ctx.is_admin:
        stmt = stmt.where(Model.created_by_user_id == ctx.user.id)
    ids = list((await db.execute(stmt)).scalars())
    return await purge(db, backend, settings, ctx, ids) if ids else 0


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
    return TrashListOut(items=items, retention_days=days)


# -- worker side -------------------------------------------------------------


def purge_model_sync(session: SyncSession, settings: Settings, model: Model) -> bool:
    """Physically delete one trashed model: every file's object on its
    primary backend and each replica, the sidecar, then the row. Returns
    False (nothing touched) while any file still has a ``store_to_backend``
    job in flight -- same guard as ``library.bulk_hard_delete_models``; the
    next auto-purge run retries."""
    files = list(
        session.execute(
            select(File)
            .join(Revision, File.revision_id == Revision.id)
            .where(Revision.model_id == model.id)
        ).scalars()
    )
    if any(library.file_store_pending_sync(session, f) for f in files):
        return False
    paths = {f.id: f.storage_path for f in files}
    primary = {f.id: resolve_backend_for_file_sync(session, settings, f) for f in files}
    locs = (
        list(
            session.execute(
                select(FileLocation).where(FileLocation.file_id.in_(list(paths)))
            ).scalars()
        )
        if paths
        else []
    )
    loc_backends: dict[int, StorageBackend] = {}
    for loc in locs:
        if loc.backend_id not in loc_backends:
            loc_backends[loc.backend_id] = backend_for_id_sync(session, settings, loc.backend_id)
    default_backend, _ = resolve_default_backend_sync(session, settings)
    fbid = {f.id: f.backend_id for f in files}
    targets = [(primary[f.id], fbid[f.id], paths[f.id]) for f in files]
    targets += [(loc_backends[loc.backend_id], loc.backend_id, paths[loc.file_id]) for loc in locs]
    targets.append((default_backend, None, layout.sidecar_key(model.slug)))
    revisions = list(session.scalars(select(Revision.id).where(Revision.model_id == model.id)))
    # Commit the DB delete first; storage cleanup is best-effort afterwards.
    session.execute(sa_delete(Model).where(Model.id == model.id))
    session.commit()
    assembly_views.remove_images(settings, revisions)
    pending_deletes.record_sync(session, pending_deletes.delete_collecting(targets))
    return True


def auto_purge_sync(session: SyncSession, settings: Settings) -> int:
    """Purge trashed models older than the retention window (0 = keep forever)."""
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
    for m in models:
        mid, slug = m.id, m.slug
        try:
            if purge_model_sync(session, settings, m):
                purged.append(mid)
            else:
                log.info("trash auto-purge deferred for model %s (%s): files processing", mid, slug)
        except Exception:
            session.rollback()
            log.exception("trash auto-purge failed for model %s (%s)", mid, slug)
    if purged:
        session.add(AuditLog(action="model.auto_purge", payload={"model_ids": purged}))
        session.commit()
    return len(purged)
