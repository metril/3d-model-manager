"""State of a blob's parts (``blob_parts``): read by the API, driven by the
``extract_parts`` pipeline step and its backfill.

A row is ``pending`` while a job or backfill task works on it, and stays so if
that run is cut off: another run claims it again, up to ``MAX_ATTEMPTS``.
``failed`` with ``attempts == 0`` means the work never really ran (an earlier
step failed, or storage was unavailable), so a later pipeline run may try.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from pydantic import BaseModel
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models import Blob, BlobParts
from app.models.enums import BlobFormat, PartsStatus

PARTS_VERSION = 1
MAX_ATTEMPTS = 2
_MAX_ERROR = 500
_GAVE_UP = f"gave up after {MAX_ATTEMPTS} attempts that did not finish"
_MULTI_PART = (BlobFormat.THREEMF, BlobFormat.STEP)
_WHOLE_FILE = (BlobFormat.STL, BlobFormat.OBJ, BlobFormat.IGES, BlobFormat.GCODE_3MF)


class Part(BaseModel):
    key: str
    name: str
    path: list[str]
    node: str
    bbox: list[list[float]]
    triangles: int
    transform: list[float]
    color: str
    fingerprint: str


@dataclass
class PartsInfo:
    status: str  # a ``PartsStatus`` value, or "none" for a file with no geometry
    error: str | None
    parts: list[Part]


def is_multi_part_format(fmt: BlobFormat | None) -> bool:
    return fmt in _MULTI_PART


async def get_parts(db: AsyncSession, blob_hash: str) -> PartsInfo:
    fmt = await db.scalar(select(Blob.format).where(Blob.hash == blob_hash))
    if not is_multi_part_format(fmt):
        return PartsInfo("single" if fmt in _WHOLE_FILE else "none", None, [])
    row = await db.get(BlobParts, blob_hash, populate_existing=True)
    if row is None or row.version < PARTS_VERSION:
        return PartsInfo(PartsStatus.PENDING.value, None, [])
    return PartsInfo(row.status.value, row.error, [Part(**p) for p in row.parts or []])


def _set(session: Session, blob_hash: str, **values) -> None:
    session.execute(
        update(BlobParts)
        .where(BlobParts.blob_hash == blob_hash)
        .values(updated_at=func.now(), **values)
    )
    session.commit()


def _ensure_row(session: Session, blob_hash: str) -> BlobParts:
    """The row, created if absent, locked until the next commit."""
    session.execute(
        insert(BlobParts)
        .values(blob_hash=blob_hash, version=PARTS_VERSION, status=PartsStatus.FAILED, attempts=0)
        .on_conflict_do_nothing()
    )
    return session.execute(
        select(BlobParts)
        .where(BlobParts.blob_hash == blob_hash)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def claim(session: Session, blob_hash: str) -> bool:
    """Count an attempt and mark the row ``pending`` before any work, so a
    worker killed mid-way cannot loop. ``False``: nothing to do."""
    row = _ensure_row(session, blob_hash)
    if row.version < PARTS_VERSION:
        row.version, row.attempts, row.status = PARTS_VERSION, 0, PartsStatus.PENDING
    elif row.status in (PartsStatus.OK, PartsStatus.SINGLE, PartsStatus.TOO_LARGE) or (
        row.status == PartsStatus.FAILED and row.attempts > 0
    ):
        session.commit()
        return False
    if row.attempts >= MAX_ATTEMPTS:
        row.status = PartsStatus.FAILED
        row.error = _GAVE_UP
        row.updated_at = func.now()
        session.commit()
        return False
    row.attempts += 1
    row.status, row.error, row.updated_at = PartsStatus.PENDING, None, func.now()
    session.commit()
    return True


def finish(
    session: Session,
    blob_hash: str,
    status: PartsStatus,
    *,
    parts: list[dict] | None = None,
    part_count: int | None = None,
    error: str | None = None,
) -> None:
    _set(
        session,
        blob_hash,
        status=status,
        parts=parts,
        part_count=part_count,
        error=error[:_MAX_ERROR] if error else None,
    )


def release(session: Session, blob_hash: str, error: str) -> None:
    """A transient failure: give the attempt back so it can run again."""
    _set(
        session,
        blob_hash,
        status=PartsStatus.FAILED,
        attempts=func.greatest(BlobParts.attempts - 1, 0),
        error=error[:_MAX_ERROR],
    )


def forget(session: Session, blob_hash: str) -> None:
    session.execute(delete(BlobParts).where(BlobParts.blob_hash == blob_hash))
    session.commit()


def fail_unstarted(session: Session, blob_hash: str, error: str) -> None:
    """The pipeline stopped before the parts step could run."""
    row = _ensure_row(session, blob_hash)
    if row.status in (PartsStatus.PENDING, PartsStatus.FAILED) and row.attempts == 0:
        row.status, row.error, row.updated_at = PartsStatus.FAILED, error[:_MAX_ERROR], func.now()
    session.commit()


def fail_stale(session: Session, older_than_s: int) -> bool:
    """``pending`` rows whose worker is long gone: fail those out of attempts.
    ``True``: others are left, to be run again."""
    stale = (
        BlobParts.status == PartsStatus.PENDING,
        BlobParts.updated_at < func.now() - timedelta(seconds=older_than_s),
    )
    session.execute(
        update(BlobParts)
        .where(*stale, BlobParts.attempts >= MAX_ATTEMPTS)
        .values(status=PartsStatus.FAILED, error=_GAVE_UP, updated_at=func.now())
    )
    session.commit()
    return session.scalar(select(exists().where(*stale)))


def failure(session: Session, blob_hash: str) -> str | None:
    """Why the parts failed; ``None`` if they did not."""
    row = session.get(BlobParts, blob_hash, populate_existing=True)
    if row is None or row.status != PartsStatus.FAILED:
        return None
    return row.error or "parts failed"


async def reset_for_retry(db: AsyncSession, blob_hash: str) -> None:
    """A manual job retry runs the parts step again from zero."""
    await db.execute(
        update(BlobParts)
        .where(BlobParts.blob_hash == blob_hash, BlobParts.status != PartsStatus.OK)
        .values(status=PartsStatus.FAILED, attempts=0, error="retry queued", updated_at=func.now())
    )
