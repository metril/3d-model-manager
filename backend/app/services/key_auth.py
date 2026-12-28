"""Scoped API-key authentication, rate limit and audit, shared by ``/ext/v2``
and (later) the MCP endpoint.

``app.api.deps`` is imported inside functions: ``app.api``'s package init
imports the routers, which import this module.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC
from typing import TYPE_CHECKING, Literal

from fastapi import Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_db
from app.models import ApiToken, AuditLog, OAuthGrant, Printer, User
from app.services import api_key_limit, api_tokens, key_expiry
from app.services.permissions import FULL_ACL, load_grants

if TYPE_CHECKING:
    from app.api.deps import AuthContext


@dataclass(slots=True)
class KeyAuth:
    """An API key, or a signed-in MCP connection, as its owner."""

    key: ApiToken | OAuthGrant
    ctx: AuthContext
    owner_admin: bool
    owner_perms: frozenset[str]
    kind: Literal["key", "connection"] = "key"

    def may_write(self, scope: str) -> bool:
        """The owner still holds what writing under ``scope`` takes."""
        needs = api_tokens.SCOPE_PERMS[scope] | api_tokens.SCOPE_NEEDS.get(scope, frozenset())
        return needs <= self.owner_perms

    def has_scope(self, scope: str) -> bool:
        """The key carries ``scope`` and its tools are open to the owner. The
        ``library`` tools stay for reading; ``may_write`` closes its writes."""
        return scope in (self.key.scopes or []) and (scope == "library" or self.may_write(scope))

    def for_mcp(self) -> KeyAuth:
        """The same caller with only what ``library`` and the areas give. A
        key's other scopes print, queue and control: those are for REST only."""
        mcp = [s for s in self.key.scopes or [] if s == "library" or s in api_tokens.AREA_SCOPES]
        perms = self.ctx.perms & api_tokens.scope_perms(mcp)
        return replace(self, ctx=replace(self.ctx, perms=perms))

    def recipe_ctx(self) -> AuthContext:
        """``ctx`` for naming a printer in a recipe, which sends nothing to it:
        with the owner's ``printers:print``, that nothing over MCP is given. The
        owner's and the key's printer limits stay. Use it for nothing else."""
        return replace(self.ctx, perms=self.ctx.perms | (self.owner_perms & {"printers:print"}))

    def allowed_printer(self, printer_id: int) -> bool:
        return not self.key.printer_ids or printer_id in self.key.printer_ids


async def authenticate(
    db: AsyncSession, settings: Settings, token: str, response: Response | None = None
) -> KeyAuth:
    """Verify ``token`` and count one rate-limit hit. 401 unknown key or
    inactive owner, 403 legacy token, 429 over the limit."""
    from app.api.deps import _unauthenticated_bearer

    key = await api_tokens.verify(db, token)
    if key is None:
        raise await _expired(db, token) or _unauthenticated_bearer()
    return await admit(db, settings, key, response)


async def admit(
    db: AsyncSession, settings: Settings, key: ApiToken, response: Response | None = None
) -> KeyAuth:
    """A key that is known to be live, as its owner: what ``authenticate``
    checks after the secret, with the rate-limit hit."""
    from app.api.deps import _unauthenticated_bearer

    if key.scopes is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "legacy extension tokens are not API keys")
    owner = await db.get(User, key.user_id, populate_existing=True)
    if owner is None or not owner.is_active:
        raise _unauthenticated_bearer()

    limit = key.rate_limit_per_min or api_tokens.DEFAULT_RATE_LIMIT
    allowed, remaining, retry = await api_key_limit.hit(settings.redis_url, key.id, limit)
    if response is not None:
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate limit exceeded",
            headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit)},
        )

    return build_auth("key", key, owner, *await owner_grants(db, owner))


async def _expired(db: AsyncSession, token: str) -> HTTPException | None:
    """The 401 that says so, for the holder of a key that has expired."""
    key = await api_tokens.expired_key(db, token)
    if key is None:
        return None
    owner = await db.get(User, key.user_id)
    if owner is None or not owner.is_active:
        return None
    on = key_expiry.human_date(key.expires_at, await key_expiry.app_zone(db))
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        f"This API key expired on {on}",
        headers={
            "WWW-Authenticate": "Bearer",
            "X-API-Key-Expired": key.expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    )


async def owner_grants(db: AsyncSession, owner: User):
    """``load_grants``, with every printer for an admin, who has no
    ``PrinterAccess`` rows."""
    groups, perms, acl = await load_grants(db, owner)
    if "admin" in perms:
        ids = (await db.execute(select(Printer.id))).scalars().all()
        acl = dict.fromkeys(ids, FULL_ACL)
    return groups, perms, acl


def build_auth(kind, key, owner, groups, owner_perms, acl) -> KeyAuth:
    """What ``key`` may do: its scopes within the owner's rights."""
    from app.api.deps import AuthContext

    owner_admin = "admin" in owner_perms
    if key.printer_ids:
        acl = {pid: a for pid, a in acl.items() if pid in key.printer_ids}
    perms = (owner_perms & api_tokens.scope_perms(key.scopes)) - {"admin"}
    ctx = AuthContext(user=owner, session=None, perms=perms, printer_acl=acl, groups=groups)

    return KeyAuth(key, ctx, owner_admin, owner_perms, kind)


async def require_key(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> KeyAuth:
    from app.api.deps import extract_credential

    token = extract_credential(authorization, x_api_key)
    return await authenticate(db, settings, token, response)


require_key.x_scope = "any"  # read by services.ext_openapi


async def record_audit(
    db: AsyncSession,
    *,
    user_id: int,
    key_id: int,
    key_label: str,
    action: str,
    path: str,
    printer_id: int | None = None,
    kind: str = "key",
    **extra,
) -> None:
    """A connection is logged as ``oauth:*`` with its client host."""
    ids = {"key_id": key_id, "key_label": key_label}
    if kind == "connection":
        action = "oauth:" + action.removeprefix("api_key:")
        ids = {"connection_id": key_id, "client_host": key_label}
    db.add(
        AuditLog(
            user_id=user_id,
            created_by_user_id=user_id,
            printer_id=printer_id,
            action=action,
            payload={**ids, "path": path, **extra},
        )
    )
    await db.commit()


async def audit(db: AsyncSession, request: Request, auth: KeyAuth, action: str, **extra) -> None:
    """Audit a non-read call. Written AFTER the scope/permission check so a
    rejected call is never recorded as an accepted one."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    raw = request.path_params.get("printer_id")
    pid = int(raw) if raw is not None and str(raw).isdigit() else None
    await record_audit(
        db,
        user_id=auth.ctx.user.id,
        key_id=auth.key.id,
        key_label=auth.key.label,
        action=action,
        path=request.url.path,
        kind=auth.kind,
        printer_id=pid if pid in auth.ctx.printer_acl else None,
        **extra,
    )
