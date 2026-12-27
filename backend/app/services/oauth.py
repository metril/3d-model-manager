"""OAuth 2.1 authorization server for ``/mcp``: when sign-in is offered, the
pending requests, codes and tokens, and how an access token becomes the same
``KeyAuth`` an API key does.

Only SHA-256 hashes of codes and tokens are stored, and none is ever logged."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import re
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import HTTPException, status
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.crypto import derive_subkey
from app.models import AuditLog, OAuthGrant, OAuthToken, Session, User
from app.services import api_key_limit, api_tokens, key_auth
from app.services.mcp_guard import deny_over_mcp
from app.services.oauth_clients import LOOPBACK_HOSTS
from app.services.permissions import load_grants
from app.services.redis_pool import get_async_redis
from app.services.server_config import ServerConfig

if TYPE_CHECKING:
    from starlette.requests import Request

MCP_PATH = "/mcp"
ACCESS_PREFIX = "tdmm_at_"
REFRESH_PREFIX = "tdmm_rt_"
CODE_TTL = timedelta(seconds=60)
ACCESS_TTL = timedelta(hours=1)
# Unused for this long, a connection ends.
IDLE_TTL = timedelta(days=90)
# For this long a used refresh token gets the same successor again.
REUSE_GRACE = timedelta(seconds=30)
REQUEST_TTL_S = 15 * 60
RATE_PER_MIN = 120
# Token calls per connection; per address only failed ones are counted.
TOKEN_PER_GRANT_PER_MIN = 60
LAST_USED_THROTTLE = timedelta(seconds=60)

_LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _now() -> datetime:
    return datetime.now(UTC)


def sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def mac(settings: Settings, purpose: str, *parts: object) -> str:
    key = derive_subkey(settings, b"tdmm-oauth-v1")
    return _b64(hmac.new(key, json.dumps([purpose, *parts]).encode(), hashlib.sha256).digest())


# -- where sign-in is offered ------------------------------------------------


@dataclass(frozen=True)
class Offer:
    issuer: str

    @property
    def resource(self) -> str:
        return self.issuer + MCP_PATH


def origin_of(url: str) -> str | None:
    """``scheme://host[:port]`` in one spelling, or ``None``."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if parts.scheme not in _DEFAULT_PORTS or not host or "@" in parts.netloc:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}"


def offer_status(cfg: ServerConfig) -> str:
    if not cfg.mcp_oauth_enabled:
        return "off"
    if not cfg.public_url:
        return "local_only"
    parts = urlsplit(cfg.public_url)
    if parts.scheme != "https" or origin_of(cfg.public_url) is None:
        return "needs_https_public_url"
    return "public_url_has_path" if parts.path.strip("/") else "ready"


def oauth_offer(cfg: ServerConfig, request: Request) -> Offer | None:
    """The issuer for this request, or ``None``. The ``Host`` header only ever
    confirms the Public URL; without one it must name loopback."""
    state = offer_status(cfg)
    hosts = request.headers.getlist("host")
    if state not in ("ready", "local_only") or len(hosts) != 1:
        return None
    host = hosts[0]
    if state == "local_only":
        if not _LOOPBACK_HOST.fullmatch(host):
            return None
        issuer = origin_of(f"http://{host}")
        return Offer(issuer) if issuer else None
    issuer = origin_of(cfg.public_url)
    if set(host) & set("/?#@") or origin_of(f"https://{host}") != issuer:
        return None
    return Offer(issuer)


def resource_current(cfg: ServerConfig, resource: str) -> bool:
    """Whether tokens for ``resource`` still belong to this server."""
    state = offer_status(cfg)
    if state == "ready":
        return resource == origin_of(cfg.public_url) + MCP_PATH
    if state == "local_only":
        parts = urlsplit(resource)
        return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS
    return False


def normalise_resource(value: str) -> str | None:
    origin = origin_of(value)
    if origin is None:
        return None
    parts = urlsplit(value)
    if parts.query or parts.fragment or "?" in value or "#" in value:
        return None
    return origin + parts.path


def offered_scopes() -> list[str]:
    return ["library", *(a for a in api_tokens.AREA_ORDER if a in api_tokens.MCP_AREAS)]


def challenge(offer: Offer, *, token_sent: bool) -> str:
    parts = ['error="invalid_token"'] if token_sent else []
    parts.append(
        f'resource_metadata="{offer.issuer}/.well-known/oauth-protected-resource{MCP_PATH}"'
    )
    parts.append(f'scope="{" ".join(offered_scopes())}"')
    return "Bearer " + ", ".join(parts)


def may_grant(scope: str, perms: frozenset[str]) -> bool:
    """What creating an API key with ``scope`` takes."""
    needs = api_tokens.SCOPE_PERMS[scope] | api_tokens.SCOPE_NEEDS.get(scope, frozenset())
    return needs <= perms


# -- audit --------------------------------------------------------------------


def add_audit(db: AsyncSession, action: str, grant: OAuthGrant, **extra) -> None:
    db.add(
        AuditLog(
            user_id=grant.user_id,
            created_by_user_id=grant.user_id,
            action=f"oauth:{action}",
            payload={"connection_id": grant.id, "client_host": grant.label, **extra},
        )
    )


# -- pending authorization requests (Redis) ----------------------------------


@contextlib.asynccontextmanager
async def _redis(settings: Settings) -> AsyncIterator:
    r = get_async_redis(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
    try:
        yield r
    except (RedisError, OSError):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "sign-in is temporarily unavailable"
        ) from None
    finally:
        await r.aclose()


def _request_key(request_id: str) -> str:
    return f"tdmm:oauth:req:{request_id}"


async def save_request(settings: Settings, data: dict) -> str:
    request_id = secrets.token_urlsafe(24)
    expires = _now() + timedelta(seconds=REQUEST_TTL_S)
    record = {**data, "expires_at": expires.isoformat()}
    async with _redis(settings) as r:
        await r.set(_request_key(request_id), json.dumps(record), ex=REQUEST_TTL_S)
    return request_id


async def update_request(settings: Settings, request_id: str, record: dict) -> None:
    async with _redis(settings) as r:
        await r.set(_request_key(request_id), json.dumps(record), xx=True, keepttl=True)


async def load_request(settings: Settings, request_id: str) -> tuple[dict | None, bool]:
    """``(record, already decided)``."""
    # Anything else could name another key.
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", request_id):
        return None, False
    async with _redis(settings) as r:
        raw = await r.get(_request_key(request_id))
        done = bool(await r.exists(_request_key(request_id) + ":done"))
    return (json.loads(raw) if raw else None), done


async def claim_request(settings: Settings, request_id: str) -> bool:
    """True for exactly one decision."""
    async with _redis(settings) as r:
        return bool(await r.set(_request_key(request_id) + ":done", 1, nx=True, ex=REQUEST_TTL_S))


# -- codes and tokens ---------------------------------------------------------


class TokenError(Exception):
    def __init__(
        self, error: str, description: str, *, status_code: int = 400, retry: int | None = None
    ) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status_code = status_code
        self.retry = retry


def _invalid_grant() -> TokenError:
    return TokenError("invalid_grant", "the grant is invalid, expired or revoked")


def _token(grant_id: int, kind: str, value: str, ttl: timedelta, **payload) -> OAuthToken:
    return OAuthToken(
        grant_id=grant_id,
        kind=kind,
        token_hash=sha256(value),
        expires_at=_now() + ttl,
        payload=payload,
    )


async def lock_user(db: AsyncSession, user_id: int) -> User | None:
    """The user's row, locked and read afresh. Approving or exchanging takes it,
    and so does everything that ends a user's connections, before removing them.
    ``NO KEY UPDATE``: rows that merely refer to the user are not held up."""
    return await db.get(User, user_id, with_for_update={"key_share": True}, populate_existing=True)


async def _signed_in(db: AsyncSession, user: User | None, session_id: str) -> bool:
    """Whether the sign-in that approved is still good."""
    if user is None or not user.is_active:
        return False
    found = await db.scalar(
        select(Session.id).where(
            Session.id == uuid.UUID(session_id),
            Session.user_id == user.id,
            Session.expires_at > _now(),
        )
    )
    return found is not None


async def create_grant(
    db: AsyncSession,
    *,
    user_id: int,
    session_id: str,
    client_id: str,
    client_name: str,
    redirect_uri: str,
    resource: str,
    scopes: list[str],
    code_challenge: str,
) -> str:
    """Record the approval and return its authorization code. 401 if the
    sign-in ended while it was being made."""
    if not await _signed_in(db, await lock_user(db, user_id), session_id):
        raise _unauthorized()
    grant = OAuthGrant(
        user_id=user_id,
        client_id=client_id,
        client_name=client_name,
        redirect_host=urlsplit(redirect_uri).hostname,
        resource=resource,
        scopes=scopes,
        expires_at=_now() + CODE_TTL,
    )
    db.add(grant)
    await db.flush()
    code = secrets.token_urlsafe(32)
    db.add(
        _token(
            grant.id,
            "code",
            code,
            CODE_TTL,
            code_challenge=code_challenge,
            redirect_uri=redirect_uri,
            session_id=session_id,
        )
    )
    add_audit(db, "connect", grant, scopes=scopes)
    await db.commit()
    return code


async def _locked(
    db: AsyncSession, settings: Settings, value: str, kind: str
) -> tuple[OAuthGrant, OAuthToken]:
    """The token and its grant, the grant row locked first: everything done
    with one connection's tokens happens in turn. A code locks the user before
    that (the order in which connections are removed)."""
    where = (OAuthToken.token_hash == sha256(value), OAuthToken.kind == kind)
    grant_id = await db.scalar(select(OAuthToken.grant_id).where(*where))
    if grant_id is None:
        raise _invalid_grant()
    allowed, _, retry = await api_key_limit.hit(
        settings.redis_url, grant_id, TOKEN_PER_GRANT_PER_MIN, namespace="oauth-grant"
    )
    if not allowed:
        raise TokenError(
            "temporarily_unavailable", "too many requests", status_code=429, retry=retry
        )
    if kind == "code":
        user_id = await db.scalar(select(OAuthGrant.user_id).where(OAuthGrant.id == grant_id))
        if user_id is None:
            raise _invalid_grant()
        await lock_user(db, user_id)
    grant = await db.get(OAuthGrant, grant_id, with_for_update=True, populate_existing=True)
    row = await db.scalar(
        select(OAuthToken).where(*where).with_for_update().execution_options(populate_existing=True)
    )
    if grant is None or row is None:
        raise _invalid_grant()
    return grant, row


async def _remove(db: AsyncSession, grant: OAuthGrant, action: str, **extra) -> None:
    deny_over_mcp()
    add_audit(db, action, grant, **extra)
    await db.delete(grant)
    await db.commit()


async def _check_live(
    db: AsyncSession, cfg: ServerConfig, offer: Offer, grant: OAuthGrant, resource: str | None
) -> None:
    owner = await db.get(User, grant.user_id, populate_existing=True)
    if owner is None or not owner.is_active:
        raise _invalid_grant()
    if resource is not None and normalise_resource(resource) != grant.resource:
        raise TokenError("invalid_target", "this server issues tokens for its own /mcp only")
    if grant.resource != offer.resource or not resource_current(cfg, grant.resource):
        raise _invalid_grant()


def _response(grant: OAuthGrant, access: str, refresh: str) -> dict:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": refresh,
        "scope": " ".join(grant.scopes),
    }


def _verifier_matches(verifier: str, expected: str) -> bool:
    return hmac.compare_digest(_b64(hashlib.sha256(verifier.encode()).digest()), expected)


async def exchange_code(
    db: AsyncSession,
    settings: Settings,
    cfg: ServerConfig,
    offer: Offer,
    form: dict[str, str],
) -> dict:
    deny_over_mcp()
    # A malformed request leaves the code unused.
    verifier = form.get("code_verifier", "")
    if not (form.get("code") and form.get("client_id") and _VERIFIER.fullmatch(verifier)):
        raise TokenError("invalid_request", "code, client_id and code_verifier are required")
    grant, row = await _locked(db, settings, form["code"], "code")
    if row.used_at is not None:
        await _remove(db, grant, "reuse_detected", token="code")
        raise _invalid_grant()
    ok = (
        row.expires_at > _now()
        and form["client_id"] == grant.client_id
        # May be left out: PKCE already ties the code to whoever asked for it.
        and form.get("redirect_uri") in (None, row.payload["redirect_uri"])
        and _verifier_matches(verifier, row.payload["code_challenge"])
        and await _signed_in(
            db, await db.get(User, grant.user_id), row.payload.get("session_id", "")
        )
    )
    if not ok:  # one try per code
        await db.delete(grant)
        await db.commit()
        raise _invalid_grant()
    await _check_live(db, cfg, offer, grant, form.get("resource"))
    now = _now()
    row.used_at = now
    grant.activated_at = grant.last_used_at = now
    grant.expires_at = now + IDLE_TTL
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
    db.add(_token(grant.id, "access", access, ACCESS_TTL))
    db.add(_token(grant.id, "refresh", refresh, IDLE_TTL))
    await db.commit()
    return _response(grant, access, refresh)


async def refresh_tokens(
    db: AsyncSession,
    settings: Settings,
    cfg: ServerConfig,
    offer: Offer,
    form: dict[str, str],
) -> dict:
    old = form.get("refresh_token", "")
    grant, row = await _locked(db, settings, old, "refresh")
    now = _now()
    if row.used_at is not None and now - row.used_at > REUSE_GRACE:
        await _remove(db, grant, "reuse_detected", token="refresh")
        raise _invalid_grant()
    if form.get("client_id") != grant.client_id:
        raise _invalid_grant()
    if row.used_at is None and (row.expires_at <= now or grant.expires_at <= now):
        raise _invalid_grant()
    asked = set(form.get("scope", "").split()) & set(api_tokens.SCOPES)
    if asked - set(grant.scopes):
        raise TokenError("invalid_scope", "a refresh cannot add scopes: sign in again")
    await _check_live(db, cfg, offer, grant, form.get("resource"))
    # Derived from the old token, so a repeat gets the same one and it is never stored.
    successor = REFRESH_PREFIX + mac(settings, "refresh", old)
    if row.used_at is None:
        row.used_at = now
        db.add(_token(grant.id, "refresh", successor, IDLE_TTL))
        grant.expires_at = now + IDLE_TTL
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    db.add(_token(grant.id, "access", access, ACCESS_TTL))
    grant.last_used_at = now
    await db.commit()
    return _response(grant, access, successor)


async def revoke(db: AsyncSession, value: str, client_id: str | None) -> None:
    """Revoking any token of a connection ends it. Unknown tokens are ignored."""
    grant_id = await db.scalar(
        select(OAuthToken.grant_id).where(OAuthToken.token_hash == sha256(value))
    )
    if grant_id is None:
        return
    grant = await db.get(OAuthGrant, grant_id, with_for_update=True)
    if grant is not None and client_id in (None, grant.client_id):
        await _remove(db, grant, "disconnect", by="client")


async def remove_user_grants(db: AsyncSession, user_id: int) -> None:
    """End every connection of a user; the caller commits."""
    deny_over_mcp()
    await db.execute(delete(OAuthGrant).where(OAuthGrant.user_id == user_id))


# -- an access token or ticket on a request -----------------------------------


def _unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Not authenticated", {"WWW-Authenticate": "Bearer"}
    )


async def grant_auth(
    db: AsyncSession, settings: Settings, offer: Offer, grant: OAuthGrant
) -> key_auth.KeyAuth:
    """A live connection as a ``KeyAuth``: its scopes and the user's rights
    now. 401 if it has ended, 429 over the limit."""
    now = _now()
    if grant.activated_at is None or grant.expires_at <= now or grant.resource != offer.resource:
        raise _unauthorized()
    owner = await db.get(User, grant.user_id, populate_existing=True)
    if owner is None or not owner.is_active:
        raise _unauthorized()
    allowed, _, retry = await api_key_limit.hit(
        settings.redis_url, grant.id, RATE_PER_MIN, namespace="oauth"
    )
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate limit exceeded",
            {"Retry-After": str(retry)},
        )
    if grant.last_used_at is None or now - grant.last_used_at > LAST_USED_THROTTLE:
        grant.last_used_at = now
        await db.commit()
    groups, perms, acl = await load_grants(db, owner)
    return key_auth.build_auth("connection", grant, owner, groups, perms, acl)


async def authenticate(
    db: AsyncSession, settings: Settings, offer: Offer | None, token: str
) -> key_auth.KeyAuth | None:
    """The connection behind an access token; ``None`` if it is not one."""
    row = await db.scalar(
        select(OAuthToken).where(
            OAuthToken.token_hash == sha256(token), OAuthToken.kind == "access"
        )
    )
    if row is None:
        return None
    grant = await db.get(OAuthGrant, row.grant_id)
    if offer is None or grant is None or row.expires_at <= _now():
        raise _unauthorized()
    return await grant_auth(db, settings, offer, grant)
