"""Sweep leftover ``blobs`` rows: replacing or deleting a library file removes
its bytes and ``File`` row but not the content-addressed ``Blob`` row.

A row goes only when NOTHING references it (files, model covers, every archive
blob column, archive photos -- see ``archive_blobs.referenced_hashes``) and it
is older than the grace period. Several of those FKs are ON DELETE SET NULL, so
each batch locks its rows (``FOR UPDATE SKIP LOCKED``) and re-checks references
under the lock. Writers that dedupe onto an existing blob take ``FOR KEY SHARE``
on it (``archive_blobs.lock_existing_blob``), which both makes the sweep skip that row and
keeps it alive until their commit. Library storage and the archive store are
never touched; a leftover that still has archive-store bytes is skipped.
Sync (Celery task + admin endpoint)."""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import File, HardwareFile, HardwareItem, HardwareSource, Model, PrintArchive
from app.models.library import Blob
from app.pipeline import hardware_cad
from app.services import schedules
from app.services import settings_store as store
from app.services.archive import archive_path
from app.services.archive_blobs import blob_ext, referenced_hashes
from app.services.derivatives import _derivative_dir
from app.services.mcp_guard import deny_over_mcp
from app.services.redis_pool import get_sync_redis

log = logging.getLogger(__name__)

GRACE = timedelta(hours=24)  # fallback only; the configured keep time wins
BATCH = 500
LOCK_KEY = "tdmm:blob-sweep:lock"
LOCK_TTL_S = 3600
STATS_KEY = "blob_sweep"


@dataclass
class SweepResult:
    deleted: int = 0
    bytes: int = 0
    skipped_archive: int = 0  # still has archive-store bytes: left alone
    skipped_locked: int = 0  # a writer holds the row right now
    skipped_referenced: int = 0  # picked up a reference between select and lock


def _unreferenced():
    """Cheap anti-join form of ``referenced_hashes`` (all ages)."""
    conds = [~select(File.id).where(File.blob_hash == Blob.hash).exists()]
    conds.append(~select(Model.id).where(Model.cover_blob_hash == Blob.hash).exists())
    conds.append(~select(HardwareFile.id).where(HardwareFile.blob_hash == Blob.hash).exists())
    # the file whose mesh is drawn, kept while its replacement converts
    for of in (HardwareItem, HardwareSource):
        conds.append(~select(of.id).where(of.cad_pose["blob"].astext == Blob.hash).exists())
    for col in (
        PrintArchive.archive_blob,
        PrintArchive.thumbnail_blob,
        PrintArchive.snapshot_blob,
        PrintArchive.timelapse_blob,
        PrintArchive.source_blob,
        PrintArchive.f3d_blob,
    ):
        conds.append(~select(PrintArchive.id).where(col == Blob.hash).exists())
    conds.append(
        ~select(PrintArchive.id)
        .where(
            PrintArchive.photos.contains(
                func.jsonb_build_array(func.jsonb_build_object("blob", Blob.hash))
            )
        )
        .exists()
    )
    return conds


def count_leftovers(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(Blob).where(*_unreferenced())) or 0)


def count_split(session: Session, keep: timedelta) -> tuple[int, int]:
    """``(ready, recent)``: leftovers older than ``keep`` (a cleanup removes
    these) and the ones still inside the keep window."""
    cutoff = datetime.now(UTC) - keep
    ready = int(
        session.scalar(
            select(func.count())
            .select_from(Blob)
            .where(Blob.first_seen_at < cutoff, *_unreferenced())
        )
        or 0
    )
    return ready, count_leftovers(session) - ready


def _derivative_files(settings: Settings, blob_hash: str) -> list[Path]:
    d = _derivative_dir(settings, blob_hash)
    found = list(d.glob(f"{blob_hash}.*")) if d.is_dir() else []
    return found + hardware_cad.files(settings, blob_hash)


def sweep(
    session: Session, settings: Settings, *, grace: timedelta = GRACE, batch: int = BATCH
) -> SweepResult:
    res = SweepResult()
    cutoff = datetime.now(UTC) - grace
    last = ""
    while True:
        hashes = list(
            session.scalars(
                select(Blob.hash)
                .where(Blob.hash > last, Blob.first_seen_at < cutoff, *_unreferenced())
                .order_by(Blob.hash)
                .limit(batch)
            )
        )
        if not hashes:
            break
        last = hashes[-1]
        locked = {
            b.hash: b
            for b in session.scalars(
                select(Blob).where(Blob.hash.in_(hashes)).with_for_update(skip_locked=True)
            )
        }
        res.skipped_locked += len(hashes) - len(locked)
        live = referenced_hashes(session, list(locked))
        res.skipped_referenced += len(live)
        doomed: list[Blob] = []
        for h, b in locked.items():
            if h in live:
                continue
            if archive_path(settings, h, blob_ext(b.format)).exists():
                res.skipped_archive += 1
                continue
            doomed.append(b)
        gone: list[Blob] = []
        if doomed:
            try:
                with session.begin_nested():
                    session.execute(delete(Blob).where(Blob.hash.in_([b.hash for b in doomed])))
                gone = doomed
            except IntegrityError:  # a reference slipped in: retry row by row
                for b in doomed:
                    try:
                        with session.begin_nested():
                            session.execute(delete(Blob).where(Blob.hash == b.hash))
                        gone.append(b)
                    except IntegrityError:
                        res.skipped_referenced += 1
        paths = [p for b in gone for p in _derivative_files(settings, b.hash)]
        res.deleted += len(gone)
        res.bytes += sum(b.size for b in gone)
        session.commit()  # releases the row locks
        for p in paths:
            p.unlink(missing_ok=True)
    return res


def get_stats(session: Session) -> dict:
    return store.get_value_sync(session, STATS_KEY) or {}


def run_locked(
    session: Session, settings: Settings, *, keep: timedelta | None = None
) -> SweepResult | None:
    """One sweep under a Redis lock; ``None`` when another is running (or Redis
    is unreachable: fail closed). Keeps records younger than ``keep`` (default:
    the configured keep time). Logs one summary line and records the stats."""
    deny_over_mcp()
    if keep is None:
        keep = timedelta(hours=schedules.keep_hours(session, settings))
    try:
        lock = get_sync_redis(settings.redis_url).lock(LOCK_KEY, timeout=LOCK_TTL_S)
        if not lock.acquire(blocking=False):
            return None
    except Exception:
        log.warning("blob sweep skipped: lock unavailable", exc_info=True)
        return None
    try:
        res = sweep(session, settings, grace=keep)
        store.put_value_sync(
            session,
            STATS_KEY,
            {
                "last_run_at": datetime.now(UTC).isoformat(),
                "last_deleted": res.deleted,
                "last_bytes": res.bytes,
            },
        )
        session.commit()
        log.info(
            "blob sweep: deleted %d (%d bytes), skipped %d with archive bytes, "
            "%d locked, %d referenced",
            res.deleted,
            res.bytes,
            res.skipped_archive,
            res.skipped_locked,
            res.skipped_referenced,
        )
        return res
    finally:
        with contextlib.suppress(Exception):  # expired / redis gone: nothing to release
            lock.release()
