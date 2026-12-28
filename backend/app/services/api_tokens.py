"""Browser-extension bearer tokens (M10 Workstream A). A leaked extension
token must only ever be able to create imports and set the MakerWorld
cookie (``app.api.ext``) -- narrowly scoped, unlike the cookie session which
grants the full session-gated API.

Hashing choice: the token itself is ``TOKEN_BYTES`` of ``secrets``-module
randomness (256 bits of entropy from ``token_urlsafe``), not a human-chosen
secret. A fast one-way hash (SHA-256) is the correct primitive here -- it
lets ``verify`` cost one cheap digest per request instead of paying argon2's
deliberately-slow KDF (``app.security``, used for the human password) on
every single API call, and argon2's brute-force resistance buys nothing
against a secret with this much entropy: there is no dictionary to attack.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiToken
from app.services import key_expiry

TOKEN_BYTES = 32

# Mirrors app.api.deps.LAST_SEEN_THROTTLE -- avoids a DB write on every
# single token-authenticated request.
LAST_USED_THROTTLE = timedelta(seconds=60)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def mint(db: AsyncSession, *, user_id: int, label: str) -> tuple[str, ApiToken]:
    """Generate a new token, store only its hash, and return the plaintext
    ONCE -- the caller (``POST /settings/api-tokens``) is the only place the
    plaintext is ever visible; it is never stored or logged."""
    token = secrets.token_urlsafe(TOKEN_BYTES)
    row = ApiToken(token_hash=_hash(token), user_id=user_id, label=label)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return token, row


# Scoped API keys (v4). scope -> the owner permissions it exercises. A key's
# effective perms are owner-perms & the union of its scopes' perms, so a key
# can never exceed its creator, and never carries ``admin``/``settings:write``.
KEY_PREFIX = "tdmm_"
SCOPE_PERMS: dict[str, frozenset[str]] = {
    "read": frozenset(),
    "control": frozenset({"printers:control"}),
    "queue": frozenset({"printers:print"}),
    "upload": frozenset({"library:write"}),
    "library": frozenset({"library:write"}),
    "profiles": frozenset({"inventory:write"}),
    "inventory": frozenset({"inventory:write"}),
    "slice": frozenset(),
    "files": frozenset({"library:write"}),
}
# What a scope's owner must hold although the key is never given it.
SCOPE_NEEDS: dict[str, frozenset[str]] = {"slice": frozenset({"printers:print"})}
# MCP areas: each adds tools to a ``library`` key and needs that scope with it.
AREA_SCOPES = frozenset({"profiles", "inventory", "slice", "files"})
SCOPES = tuple(SCOPE_PERMS)
AREA_ORDER = ("profiles", "inventory", "slice", "files")
# The areas that have MCP tools. Sign-in offers no others.
MCP_AREAS: frozenset[str] = frozenset({"profiles", "inventory", "slice", "files"})
DEFAULT_RATE_LIMIT = 120  # requests / minute / key
MAX_RATE_LIMIT = 6000


def scope_perms(scopes: list[str] | None) -> frozenset[str]:
    out: set[str] = set()
    for sc in scopes or []:
        out |= SCOPE_PERMS.get(sc, frozenset())
    return frozenset(out)


def scope_mix_error(scopes: list[str]) -> str | None:
    """``library`` may only be combined with ``read`` and the MCP areas, so a
    library key can never print, queue or control. The areas need ``library``."""
    if "library" in scopes and set(scopes) - {"library", "read"} - AREA_SCOPES:
        return "the 'library' scope can only be combined with 'read' and the MCP areas"
    if "library" not in scopes and set(scopes) & AREA_SCOPES:
        return "these scopes need 'library': " + ", ".join(sorted(set(scopes) & AREA_SCOPES))
    return None


def _new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


async def mint_key(
    db: AsyncSession,
    *,
    user_id: int,
    label: str,
    scopes: list[str],
    printer_ids: list[int] | None = None,
    expires_at: datetime | None = None,
    rate_limit_per_min: int | None = None,
) -> tuple[str, ApiToken]:
    """Mint a scoped API key. Plaintext is returned once; only the hash and a
    short display prefix are stored."""
    if error := scope_mix_error(scopes):
        raise ValueError(error)
    key = _new_key()
    row = ApiToken(
        token_hash=_hash(key),
        user_id=user_id,
        label=label,
        scopes=sorted(set(scopes)),
        printer_ids=sorted(set(printer_ids)) if printer_ids else None,
        expires_at=expires_at,
        rate_limit_per_min=rate_limit_per_min,
        key_prefix=key[:10],
        # A key shorter than a warning window never gets that warning.
        expiry_notified=key_expiry.stage_at(expires_at, datetime.now(UTC)),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await key_expiry.changed()
    return key, row


class KeyExpiredError(Exception):
    """Raised by ``rotate_key`` / ``extend_key`` for a key past its ``expires_at``."""


class KeyNeverExpiresError(Exception):
    """Raised by ``extend_key`` for a key with no expiry."""


class NotLaterError(Exception):
    """Raised by ``extend_key`` when the new expiry would not be later."""


async def _owned_key_for_update(db: AsyncSession, key_id: int, user_id: int) -> ApiToken | None:
    stmt = (
        select(ApiToken)
        .where(
            ApiToken.id == key_id,
            ApiToken.user_id == user_id,
            ApiToken.scopes.is_not(None),
        )
        .with_for_update()
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def rotate_key(db: AsyncSession, key_id: int, *, user_id: int) -> tuple[str, ApiToken] | None:
    """Issue a new secret for the owner's scoped key in place: the old secret
    stops verifying at once (lookup is by hash). Returns ``None`` for an
    unknown / not-owned / legacy-token id; raises ``KeyExpiredError`` if the
    key has expired."""
    row = await _owned_key_for_update(db, key_id, user_id)
    if row is None:
        return None
    if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
        await db.rollback()
        raise KeyExpiredError
    key = _new_key()
    row.token_hash = _hash(key)
    row.key_prefix = key[:10]
    row.last_used_at = None
    await db.commit()
    await db.refresh(row)
    await key_expiry.changed()
    return key, row


async def extend_key(db: AsyncSession, key_id: int, *, user_id: int, days: int) -> ApiToken | None:
    """Move the expiry of the owner's scoped key to ``days`` from now, keeping
    its secret. Returns ``None`` like ``rotate_key``."""
    row = await _owned_key_for_update(db, key_id, user_id)
    if row is None:
        return None
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=days)
    error: type[Exception] | None = None
    if row.expires_at is None:
        error = KeyNeverExpiresError
    elif row.expires_at <= now:
        error = KeyExpiredError
    elif expires_at <= row.expires_at:
        error = NotLaterError
    if error:
        await db.rollback()
        raise error
    row.expires_at = expires_at
    row.expiry_notified = key_expiry.stage_at(expires_at, now)
    await db.commit()
    await db.refresh(row)
    await key_expiry.changed()
    return row


async def expired_key(db: AsyncSession, token: str) -> ApiToken | None:
    """The scoped key ``token`` belongs to, if it is past its expiry."""
    row = (
        await db.execute(select(ApiToken).where(ApiToken.token_hash == _hash(token)))
    ).scalar_one_or_none()
    if row is None or row.scopes is None or row.expires_at is None:
        return None
    return row if row.expires_at <= datetime.now(UTC) else None


async def verify(db: AsyncSession, token: str) -> ApiToken | None:
    """Look up the row for ``token`` by hash, throttled-bump ``last_used_at``
    on a hit, and return the row (or ``None`` for an unknown/revoked/expired
    token)."""
    row = (
        await db.execute(select(ApiToken).where(ApiToken.token_hash == _hash(token)))
    ).scalar_one_or_none()
    if row is None:
        return None

    now = datetime.now(UTC)
    if row.expires_at is not None and row.expires_at <= now:
        return None
    await touch(db, row)
    return row


async def touch(db: AsyncSession, row: ApiToken) -> None:
    """Note that the key was used, at most once a minute."""
    now = datetime.now(UTC)
    if row.last_used_at is None or now - row.last_used_at > LAST_USED_THROTTLE:
        row.last_used_at = now
        await db.commit()


async def list_tokens(
    db: AsyncSession, *, user_id: int | None = None, keys: bool | None = None
) -> list[ApiToken]:
    """``user_id=None`` lists every user's tokens (admin view). ``keys``:
    ``True`` = scoped API keys only, ``False`` = legacy extension tokens only."""
    stmt = select(ApiToken).order_by(ApiToken.created_at.desc())
    if user_id is not None:
        stmt = stmt.where(ApiToken.user_id == user_id)
    if keys is True:
        stmt = stmt.where(ApiToken.scopes.is_not(None))
    elif keys is False:
        stmt = stmt.where(ApiToken.scopes.is_(None))
    return list((await db.execute(stmt)).scalars().all())


async def revoke(
    db: AsyncSession, token_id: int, *, user_id: int | None = None, keys: bool | None = None
) -> bool:
    """Delete the token row by id (scoped to ``user_id`` unless ``None``).
    Returns whether a row was actually deleted (``False`` for an unknown or
    not-owned id, so the caller can 404)."""
    stmt = delete(ApiToken).where(ApiToken.id == token_id)
    if user_id is not None:
        stmt = stmt.where(ApiToken.user_id == user_id)
    if keys is True:
        stmt = stmt.where(ApiToken.scopes.is_not(None))
    elif keys is False:
        stmt = stmt.where(ApiToken.scopes.is_(None))
    result = await db.execute(stmt)
    await db.commit()
    if result.rowcount > 0:
        await key_expiry.changed()
    return result.rowcount > 0
