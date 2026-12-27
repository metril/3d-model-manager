"""FastAPI dependencies enforcing the single-session auth model (SPEC
requirement 1). ``require_session`` is composed at *router* level in
``app.api`` -- see that module's docstring -- rather than added to every
protected endpoint individually.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_db
from app.models import ApiToken, Group, PrintJob, Session, User
from app.services import api_tokens, two_factor
from app.services.app_config import get_app_config
from app.services.permissions import PERMS, Perm, PrinterAcl, load_grants
from app.services.session_tokens import hash_session_token
from app.storage.base import StorageBackend

SESSION_COOKIE_NAME = "tdmm_session"
SESSION_MAX_AGE = timedelta(days=30)

# How stale ``last_seen_at`` must be before a request bothers writing a
# fresh value -- avoids a DB write on every single authenticated request.
LAST_SEEN_THROTTLE = timedelta(seconds=60)


@dataclass(slots=True)
class AuthContext:
    """The authenticated user, their session and resolved grants."""

    user: User
    session: Session | None
    perms: frozenset[str]
    printer_acl: dict[int, PrinterAcl]
    groups: list[Group]

    @property
    def is_admin(self) -> bool:
        return "admin" in self.perms

    def can(self, perm: str) -> bool:
        return perm in self.perms

    def require_printer(self, printer_id: int, kind: Literal["print", "control"]) -> None:
        """403 unless the global ``printers:<kind>`` perm AND the per-printer
        ACL flag both hold (admins always pass)."""
        if self.is_admin:
            return
        acl = self.printer_acl.get(printer_id)
        flag = acl is not None and (acl.can_print if kind == "print" else acl.can_control)
        if f"printers:{kind}" not in self.perms or not flag:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "printer access denied")


def require_owner_or_admin(
    ctx: AuthContext, created_by_user_id: int | None, action: str = "delete"
) -> None:
    """403 unless ``ctx`` is an admin or the row's creator. Rows with a NULL
    creator (pre-existing / backfilled / task-created) are admin-only."""
    if ctx.is_admin or (created_by_user_id is not None and created_by_user_id == ctx.user.id):
        return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN, f"only the creator or an admin can {action} this"
    )


def _unauthenticated() -> HTTPException:
    """401 for any missing/invalid/expired session.

    Deviation from the plan: the plan text says 403 here. 401 is the
    semantically correct code for "not authenticated at all" (403 is for
    "authenticated but not allowed"), and it's what the frontend task's
    unauthenticated -> /login redirect is built around. See task-3 report.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Cookie"},
    )


def _enrollment_exempt(request: Request | None) -> bool:
    """Routes a user who still must enroll a second factor may call. Direct
    (non-DI) callers pass no request and are never exempt."""
    if request is None:
        return False
    path = request.url.path
    return path.startswith("/api/auth/") or (
        path == "/api/settings/security" and request.method == "GET"
    )


async def require_session(
    request: Request = None,  # type: ignore[assignment]  # None for direct callers
    tdmm_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> AuthContext:
    """Resolve the ``tdmm_session`` cookie to a live session + user, or 401.

    Also throttles ``last_seen_at`` bumps to at most once per
    ``LAST_SEEN_THROTTLE`` so authenticated traffic doesn't cost a write per
    request.
    """
    if tdmm_session is None:
        raise _unauthenticated()
    if not tdmm_session or len(tdmm_session) > 256:
        raise _unauthenticated()
    token_hash = hash_session_token(tdmm_session)

    row = (
        await db.execute(
            select(Session, User)
            .join(User, User.id == Session.user_id)
            .where(Session.token_hash == token_hash)
        )
    ).one_or_none()
    if row is None:
        raise _unauthenticated()
    session, user = row
    if not user.is_active:
        raise _unauthenticated()

    now = datetime.now(UTC)
    if session.expires_at <= now:
        raise _unauthenticated()

    if now - session.last_seen_at > LAST_SEEN_THROTTLE:
        session.last_seen_at = now
        await db.commit()

    if not _enrollment_exempt(request) and await two_factor.must_enroll(db, user):
        raise two_factor.err(
            status.HTTP_403_FORBIDDEN,
            "2fa_enrollment_required",
            "two-factor authentication must be enabled before using the app",
        )

    groups, perms, acl = await load_grants(db, user)
    return AuthContext(user=user, session=session, perms=perms, printer_acl=acl, groups=groups)


def _check_perms(ctx: AuthContext, perms: tuple[str, ...]) -> None:
    for p in perms:
        if not ctx.can(p):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing permission: {p}")


def _validate_names(perms: tuple[str, ...]) -> None:
    for p in perms:
        if p not in PERMS:
            raise ValueError(f"unknown permission: {p}")


def require_perm(*perms: Perm) -> Callable[..., Awaitable[AuthContext]]:
    """Dependency factory: every listed permission is required, else 403."""
    _validate_names(perms)

    async def dep(ctx: AuthContext = Depends(require_session)) -> AuthContext:
        _check_perms(ctx, perms)
        return ctx

    return dep


def require_perm_on_write(*perms: Perm) -> Callable[..., Awaitable[AuthContext]]:
    """Like ``require_perm`` but skipped for GET/HEAD/OPTIONS."""
    _validate_names(perms)

    async def dep(request: Request, ctx: AuthContext = Depends(require_session)) -> AuthContext:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            _check_perms(ctx, perms)
        return ctx

    return dep


async def require_vocabulary_admin(ctx: AuthContext = Depends(require_session)) -> None:
    """403 unless admin: renaming, merging, recolouring or deleting a shared
    tag or category changes it for every user."""
    if not ctx.is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "only an admin can change shared tags and categories"
        )


def require_printer_access(
    kind: Literal["print", "control"],
) -> Callable[..., Awaitable[AuthContext]]:
    """Dependency factory reading the ``printer_id`` path param."""

    async def dep(printer_id: int, ctx: AuthContext = Depends(require_session)) -> AuthContext:
        ctx.require_printer(printer_id, kind)
        return ctx

    return dep


def visible_printer_ids(ctx: AuthContext) -> set[int] | None:
    """``None`` = all printers (admin); else ids with any ACL row."""
    if ctx.is_admin:
        return None
    return set(ctx.printer_acl)


def visible_jobs(ctx: AuthContext) -> ColumnElement[bool] | None:
    """SQL filter for the print jobs ``ctx`` may see (``None`` = all): those on a
    printer in their ACL, plus their own on a printer since deleted."""
    if ctx.is_admin:
        return None
    return or_(
        PrintJob.printer_id.in_(set(ctx.printer_acl)),
        and_(PrintJob.printer_id.is_(None), PrintJob.created_by_user_id == ctx.user.id),
    )


def can_see_job(ctx: AuthContext, job: PrintJob) -> bool:
    """``visible_jobs`` for a row already loaded."""
    if ctx.is_admin:
        return True
    if job.printer_id is None:
        return job.created_by_user_id == ctx.user.id
    return job.printer_id in ctx.printer_acl


def _unauthenticated_bearer() -> HTTPException:
    """401 for a missing/malformed/unknown/revoked ``Authorization: Bearer``
    token -- the ``/ext`` router's counterpart to ``_unauthenticated()``
    above. Never include the token in ``detail``; never log it.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def extract_credential(authorization: str | None, x_api_key: str | None) -> str:
    """``X-API-Key: <key>`` or ``Authorization: Bearer <key>``; 401 otherwise."""
    if x_api_key:
        return x_api_key.strip()
    if authorization is None:
        raise _unauthenticated_bearer()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthenticated_bearer()
    return token


async def require_api_token(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> ApiToken:
    """Resolve an ``Authorization: Bearer <token>`` header to a live
    ``ApiToken`` row, or 401. This is the separate, narrowly-scoped auth
    plane the ``/ext`` router (browser extension) uses instead of
    ``require_session`` -- a browser extension can't present the httponly
    session cookie cross-site, and a leaked extension token must not carry
    the full session-cookie API's privileges.
    """
    if authorization is None:
        raise _unauthenticated_bearer()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthenticated_bearer()

    row = await api_tokens.verify(db, token)
    if row is None:
        raise _unauthenticated_bearer()
    if row.scopes is not None:  # scoped API keys live on /ext/v2 only
        raise HTTPException(status.HTTP_403_FORBIDDEN, "scoped API keys are only valid on /ext/v2")
    owner = await db.get(User, row.user_id)
    if owner is None or not owner.is_active:
        raise _unauthenticated_bearer()
    return row


# The most a token can ever do, whatever its owner's grants.
TOKEN_PERM_CAP = frozenset({"library:write", "printers:print"})


async def require_token_context(
    token: ApiToken = Depends(require_api_token), db: AsyncSession = Depends(get_db)
) -> AuthContext:
    """Token plane acts as its owner, with permissions capped to
    ``TOKEN_PERM_CAP``. No session."""
    owner = await db.get(User, token.user_id)
    if owner is None or not owner.is_active:
        raise _unauthenticated_bearer()
    groups, perms, acl = await load_grants(db, owner)
    return AuthContext(
        user=owner, session=None, perms=perms & TOKEN_PERM_CAP, printer_acl=acl, groups=groups
    )


def require_token_perm(*perms: Perm) -> Callable[..., Awaitable[AuthContext]]:
    """Like ``require_perm`` for the bearer-token plane (capped perms)."""
    _validate_names(perms)

    async def dep(ctx: AuthContext = Depends(require_token_context)) -> AuthContext:
        _check_perms(ctx, perms)
        return ctx

    return dep


async def require_printer_enabled(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> None:
    """503 when the printer flag is off (Global Constraints). Routes stay
    mounted so the frontend can tell 'disabled' from a genuine 404; the app
    is fully functional with the flag off.

    Round 10 T3: reads the DB-backed ``AppConfig`` live, on every request,
    instead of the env-only ``Settings.printer_enabled`` snapshot -- flipping
    the flag via ``PUT /settings/app`` takes effect on the very next request,
    no restart. Existing router-level ``Depends(require_printer_enabled)``
    call sites are unchanged; FastAPI awaits async dependencies the same way.
    """
    config = await get_app_config(db, settings)
    if not config.printer_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "printer integration is disabled")


async def get_storage_backend(
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StorageBackend:
    """Shared FastAPI dependency wrapping ``storage_config.resolve_backend``
    (Task 7 backlog fold): three routers (``models``/``files``/``revisions``)
    each carried an identical private ``_backend()`` copy of this one-liner;
    consolidated here so a future storage-backend change has one call site to
    update instead of three.

    DB-aware since M3 Task 1 (Global Constraints "Backend selection is
    DB-driven"): resolves the active backend + its config from the
    ``settings`` table, defaulting to local when unset. FastAPI awaits async
    dependencies, so every existing ``Depends(get_storage_backend)`` call
    site is unchanged.
    """
    from app.services.storage_config import resolve_backend

    return await resolve_backend(db, settings)
