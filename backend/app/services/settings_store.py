"""One home for the ``settings`` key/value row helpers every config module used
to re-implement: read a JSON row (async / sync), replace or merge it, plus the
write-only secret conventions (the ``"***"`` keep-sentinel and the Fernet
decrypt-with-raw-fallback for values stored before encryption existed)."""

from __future__ import annotations

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings
from app.crypto import decrypt_secret
from app.models import Setting

KEEP = "***"  # write-only secret sentinel: omitted / None / "***" keeps, "" clears


def is_keep(value: object) -> bool:
    """True when a secret patch value means "leave the stored secret alone"."""
    return value is None or value == KEEP


def decrypt_or_raw(settings: Settings, token: str) -> str:
    """Decrypt ``token``; a value that was never encrypted (pre-encryption
    rows, or a rotated key) is returned as stored rather than raising."""
    try:
        return decrypt_secret(settings, token)
    except InvalidToken:
        return token


def _fresh(key: str, *, lock: bool = False):
    """A SELECT that always reloads the row (never the identity-map copy), and
    optionally takes the row lock."""
    stmt = select(Setting).where(Setting.key == key).execution_options(populate_existing=True)
    return stmt.with_for_update() if lock else stmt


async def get_value(db: AsyncSession, key: str) -> dict | None:
    row = await db.scalar(_fresh(key))
    return row.value if row else None


def get_value_sync(session: Session, key: str) -> dict | None:
    row = session.scalar(_fresh(key))
    return row.value if row else None


async def lock_row(db: AsyncSession, key: str) -> Setting | None:
    """``SELECT ... FOR UPDATE`` with a fresh load; ``None`` when absent."""
    return await db.scalar(_fresh(key, lock=True))


def lock_row_sync(session: Session, key: str) -> Setting | None:
    return session.scalar(_fresh(key, lock=True))


def _create(key: str):
    """Insert an empty row unless it exists. A concurrent insert of the same key
    waits for the other transaction instead of failing on the primary key."""
    return insert(Setting).values(key=key, value={}).on_conflict_do_nothing()


async def lock_or_create(db: AsyncSession, key: str) -> Setting:
    """The locked row, created empty when absent."""
    row = await lock_row(db, key)
    if row is None:
        await db.execute(_create(key))
        row = (await db.scalars(_fresh(key, lock=True))).one()
    return row


def lock_or_create_sync(session: Session, key: str) -> Setting:
    row = lock_row_sync(session, key)
    if row is None:
        session.execute(_create(key))
        row = session.scalars(_fresh(key, lock=True)).one()
    return row


async def patch_value(db: AsyncSession, key: str, patch: dict) -> dict:
    """Locked read-modify-write: only the keys in ``patch`` change, every other
    raw value stays exactly as stored (caller commits)."""
    row = await lock_or_create(db, key)
    row.value = {**(row.value or {}), **patch}
    return row.value


def patch_value_sync(session: Session, key: str, patch: dict) -> dict:
    row = lock_or_create_sync(session, key)
    row.value = {**(row.value or {}), **patch}
    return row.value


async def put_value(db: AsyncSession, key: str, value: dict) -> None:
    """Replace the row (caller commits)."""
    row = await db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def put_value_sync(session: Session, key: str, value: dict) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value


async def merge_value(db: AsyncSession, key: str, patch: dict) -> dict:
    """Shallow-merge ``patch`` into the row (caller commits); returns the result."""
    value = {**(await get_value(db, key) or {}), **patch}
    await put_value(db, key, value)
    return value
