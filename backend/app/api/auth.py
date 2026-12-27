"""Login/logout/me/password (SPEC requirement 1, "API surface" auth rows).

Split into two routers: ``public_router`` (just ``/auth/login``, which must
stay reachable without a session) and ``protected_router`` (``/auth/me``,
``/auth/password``, ``/auth/logout``), mirroring the split enforced at
``app.api`` level.
"""

from datetime import UTC, datetime

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SESSION_COOKIE_NAME, SESSION_MAX_AGE, AuthContext, require_session
from app.db import get_db
from app.models import ApiToken, AuthEphemeralToken, User
from app.models import Session as SessionModel
from app.security import DUMMY_HASH, hash_password, verify_password
from app.services import login_throttle, oauth, two_factor
from app.services.server_config import cookie_secure, get_server_config
from app.services.session_tokens import hash_session_token, new_session_token

public_router = APIRouter(prefix="/auth", tags=["auth"])
protected_router = APIRouter(prefix="/auth", tags=["auth"])

# ``me``/``logout`` below also declare `Depends(require_session)` themselves
# even though the *enforcement* already happens once via the router-level
# dependency composed in ``app.api`` -- that's what's needed to get the
# resolved ``AuthContext`` value into the handler. FastAPI caches a
# dependency's result per request by callable identity, so this doesn't run
# ``require_session`` (and its DB query) twice.


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginTwoFactorOut(BaseModel):
    requires_2fa: bool = True
    pre_auth_token: str
    methods: list[str]


def _invalid_credentials() -> HTTPException:
    """One message for both "no such user" and "wrong password" so a login
    attempt can never be used to enumerate valid usernames.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid username or password",
    )


@public_router.post(
    "/login",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    responses={200: {"model": LoginTwoFactorOut, "description": "Second factor required"}},
)
async def login(
    payload: LoginRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response | None:
    """Verify credentials, then either open a session (204 + cookie) or, when
    the account has a second factor, return 200 with a pre-auth token and NO
    session (finish with ``POST /auth/2fa/verify``)."""
    ip = request.client.host if request.client else "unknown"
    await login_throttle.guard(payload.username)
    user = (
        await db.execute(select(User).where(User.username == payload.username))
    ).scalar_one_or_none()

    if user is None or user.password_hash is None or not user.is_active:
        # Still pay the cost of a real argon2 verification so these branches
        # take roughly as long as the wrong-password branch below (see
        # app.security.DUMMY_HASH).
        await anyio.to_thread.run_sync(verify_password, payload.password, DUMMY_HASH)
        await login_throttle.note_failure(payload.username, ip)
        raise _invalid_credentials()

    if not await anyio.to_thread.run_sync(verify_password, payload.password, user.password_hash):
        await login_throttle.note_failure(payload.username, ip)
        raise _invalid_credentials()
    await login_throttle.clear(payload.username)

    st = await two_factor.status_for(db, user)
    if st.enabled:
        await two_factor.guard(user.id)
        token = await two_factor.issue_token(
            db, two_factor.PRE_AUTH, user.id, two_factor.PRE_AUTH_TTL
        )
        await db.commit()
        return JSONResponse(
            LoginTwoFactorOut(pre_auth_token=token, methods=st.methods).model_dump()
        )

    await start_session(db, response, user, request)
    return None


async def start_session(
    db: AsyncSession, response: Response, user: User, request: Request | None = None
) -> SessionModel:
    """Create a session row, stamp ``last_login_at``, set the cookie on the
    given ``response`` (any Response, e.g. a RedirectResponse) and commit.
    """
    token = new_session_token()
    session = SessionModel(
        user_id=user.id,
        token_hash=hash_session_token(token),
        expires_at=datetime.now(UTC) + SESSION_MAX_AGE,
    )
    db.add(session)
    user.last_login_at = datetime.now(UTC)
    await db.commit()

    secure = cookie_secure(await get_server_config(db), request)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=int(SESSION_MAX_AGE.total_seconds()),
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    return session


class MeGroup(BaseModel):
    id: int
    name: str


class PrinterFlags(BaseModel):
    print: bool
    control: bool
    # P7 review/billing plan Task 6: whether this user may review/approve
    # queue items targeting this printer -- the global `queue:review` perm
    # AND their own per-printer `can_print` ACL (mirrors
    # `app.services.review.can_review`'s own check for a non-admin).
    review: bool
    # I2: whether a print THIS user sends to this printer needs review
    # before it dispatches (the printer_access row's own `requires_review`
    # flag) -- mirrors `app.services.review.needs_review`'s per-printer
    # check. Always `false` for an admin (never surfaced here -- admins get
    # `printer_access=None`, see below).
    requires_review: bool


class MeOut(BaseModel):
    id: int
    username: str
    display_name: str | None
    email: str | None
    role: str
    permissions: list[str]
    groups: list[MeGroup]
    has_password: bool
    printer_access: dict[str, PrinterFlags] | None
    two_factor_enabled: bool = False
    must_enroll_2fa: bool = False


@protected_router.get("/me", response_model=MeOut)
async def me(
    ctx: AuthContext = Depends(require_session), db: AsyncSession = Depends(get_db)
) -> MeOut:
    """The authenticated user with resolved grants. ``printer_access`` is
    ``None`` for admins (all printers)."""
    return await build_me(db, ctx)


async def build_me(db: AsyncSession, ctx: AuthContext) -> MeOut:
    user = ctx.user
    enabled = (await two_factor.status_for(db, user)).enabled
    return MeOut(
        two_factor_enabled=enabled,
        must_enroll_2fa=(not enabled) and await two_factor.require_2fa_enabled(db),
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role.value,
        permissions=sorted(ctx.perms),
        groups=[MeGroup(id=g.id, name=g.name) for g in ctx.groups],
        has_password=user.password_hash is not None,
        printer_access=None
        if ctx.is_admin
        else {
            str(pid): PrinterFlags(
                print=a.can_print,
                control=a.can_control,
                review=("queue:review" in ctx.perms) and a.can_print,
                requires_review=a.requires_review,
            )
            for pid, a in ctx.printer_acl.items()
        },
    )


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


class ChangePasswordOut(BaseModel):
    api_keys_removed: int


@protected_router.post("/password", response_model=ChangePasswordOut)
async def change_password(
    payload: ChangePasswordRequest,
    ctx: AuthContext = Depends(require_session),
    db: AsyncSession = Depends(get_db),
) -> ChangePasswordOut:
    """Change the authenticated user's password.

    ``current_password`` is checked against the stored hash with the same
    ``verify_password`` login uses; a mismatch is a 403 (authenticated, but
    this particular action is denied), not a 401 -- the session itself is
    still valid.

    On success, every OTHER session for this user is deleted so a stolen or
    shared session cookie doesn't survive the password change. The CURRENT
    session (``ctx.session``, backing the cookie this request came in on) is
    deliberately kept so the caller isn't logged out by their own password
    change.
    """
    if ctx.user.password_hash is None or not await anyio.to_thread.run_sync(
        verify_password, payload.current_password, ctx.user.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Current password is incorrect",
        )

    password_hash = await anyio.to_thread.run_sync(hash_password, payload.new_password)
    # Before anything is removed: an approval in progress must not outlive it.
    await oauth.lock_user(db, ctx.user.id)
    ctx.user.password_hash = password_hash
    await db.execute(
        delete(SessionModel).where(
            SessionModel.user_id == ctx.user.id,
            SessionModel.id != ctx.session.id,
        )
    )
    # A credential change also kills bearer keys and pending pre-auth tokens.
    keys = await db.execute(delete(ApiToken).where(ApiToken.user_id == ctx.user.id))
    await db.execute(delete(AuthEphemeralToken).where(AuthEphemeralToken.user_id == ctx.user.id))
    await oauth.remove_user_grants(db, ctx.user.id)
    await db.commit()
    return ChangePasswordOut(api_keys_removed=keys.rowcount)


@protected_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    request: Request,
    ctx: AuthContext = Depends(require_session),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Invalidate the current session and clear the cookie."""
    await db.delete(ctx.session)
    await db.commit()

    secure = cookie_secure(await get_server_config(db), request)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )
