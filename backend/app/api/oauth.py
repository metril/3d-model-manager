"""OAuth sign-in for ``/mcp``.

``public_router`` is the authorization server, at the root: discovery,
``/oauth/authorize``, ``/oauth/token`` and ``/oauth/revoke``.
``consent_router`` is what the consent page calls, with the session cookie.
``connections_router`` lists and removes a user's connections. The rules are in
``app.services.oauth``."""

from __future__ import annotations

import hmac
import re
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SESSION_COOKIE_NAME, AuthContext, require_session
from app.config import Settings, get_settings
from app.db import get_db
from app.models import AuditLog, OAuthGrant, User
from app.services import api_key_limit, api_tokens, oauth, oauth_clients
from app.services.mcp_guard import deny_over_mcp
from app.services.server_config import get_server_config

MAX_BYTES = 8 * 1024
AUTHORIZE_PER_MIN = 60
TOKEN_FAILURES_PER_MIN = 300
FETCH_PER_MIN = 10
_UNREADABLE = "This app's description could not be read, so it cannot be connected."
_NO_STORE = {"Cache-Control": "no-store"}

DB = Annotated[AsyncSession, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]

public_router = APIRouter(include_in_schema=False)
consent_router = APIRouter(prefix="/oauth/requests", tags=["oauth"])
connections_router = APIRouter(prefix="/settings/connections", tags=["oauth"])


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _offer(db: AsyncSession, settings: Settings, request: Request) -> oauth.Offer:
    offer = oauth.oauth_offer(await get_server_config(db, settings), request)
    if offer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return offer


def _params(raw: bytes, *, repeatable: str = "") -> dict[str, str]:
    """Form or query parameters. None may be repeated (RFC 6749 3.1), except
    ``repeatable`` when every copy is the same."""
    out: dict[str, str] = {}
    for name, value in parse_qsl(raw.decode("ascii"), keep_blank_values=True, errors="strict"):
        if name in out and not (name == repeatable and out[name] == value):
            raise ValueError("a parameter is repeated")
        out[name] = value
    return out


# -- discovery ----------------------------------------------------------------


@public_router.get("/.well-known/oauth-protected-resource")
@public_router.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource(request: Request, db: DB, settings: Config):
    offer = await _offer(db, settings, request)
    metadata = ProtectedResourceMetadata(
        resource=offer.resource,
        authorization_servers=[offer.issuer],
        scopes_supported=oauth.offered_scopes(),
        resource_name="3D Model Manager",
    )
    return JSONResponse(metadata.model_dump(mode="json", exclude_none=True))


@public_router.get("/.well-known/oauth-authorization-server")
async def authorization_server(request: Request, db: DB, settings: Config):
    offer = await _offer(db, settings, request)
    metadata = OAuthMetadata(
        issuer=offer.issuer,
        authorization_endpoint=f"{offer.issuer}/oauth/authorize",
        token_endpoint=f"{offer.issuer}/oauth/token",
        revocation_endpoint=f"{offer.issuer}/oauth/revoke",
        scopes_supported=oauth.offered_scopes(),
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        token_endpoint_auth_methods_supported=["none"],
        revocation_endpoint_auth_methods_supported=["none"],
        code_challenge_methods_supported=["S256"],
        client_id_metadata_document_supported=True,
        authorization_response_iss_parameter_supported=True,
    )
    return JSONResponse(metadata.model_dump(mode="json", exclude_none=True))


# -- authorize ----------------------------------------------------------------


def _error_page(message: str, code: int = 400) -> HTMLResponse:
    """Shown instead of redirecting: until the client's document is read, no
    redirect URI can be trusted. ``message`` is never taken from the request."""
    page = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<title>Cannot connect</title><h1>Cannot connect</h1>"
        f"<p>{message}</p><p>Start again from the app you were connecting.</p></html>"
    )
    return HTMLResponse(page, code, _NO_STORE)


def _pending(query: dict[str, str], offer: oauth.Offer) -> dict | str:
    """The request to keep, or what is wrong with it."""
    try:
        oauth_clients.check_client_id(query.get("client_id", ""))
        oauth_clients.check_redirect_uri(query.get("redirect_uri", ""))
    except oauth_clients.ClientError:
        return "The app sent an invalid identity or return address (invalid_request)."
    if query.get("response_type") != "code":
        return "Only the authorization code flow is supported (unsupported_response_type)."
    challenge = query.get("code_challenge", "")
    if query.get("code_challenge_method") != "S256" or not re.fullmatch(
        r"[A-Za-z0-9_-]{43}", challenge
    ):
        return "The app did not send a PKCE S256 challenge (invalid_request)."
    resource = query.get("resource")
    if resource is not None and oauth.normalise_resource(resource) != offer.resource:
        return "The app asked for access to a different server (invalid_target)."
    asked = query.get("scope", "").split() or ["library"]
    if "library" not in asked:
        return "The app did not ask for library access (invalid_scope)."
    return {
        "client_id": query["client_id"],
        "redirect_uri": query["redirect_uri"],
        "state": query.get("state"),
        "scopes": [s for s in asked if s in api_tokens.SCOPE_PERMS],
        "resource": offer.resource,
        "code_challenge": challenge,
    }


@public_router.get("/oauth/authorize")
async def authorize(request: Request, db: DB, settings: Config):
    """Checks shape and size only and makes no outbound request: the client's
    document is read once someone has signed in."""
    offer = await _offer(db, settings, request)
    allowed, _, _ = await api_key_limit.hit(
        settings.redis_url, _ip(request), AUTHORIZE_PER_MIN, namespace="oauth-authorize"
    )
    if not allowed:
        return _error_page("Too many attempts. Wait a minute.", 429)
    raw = request.scope["query_string"]
    if len(raw) > MAX_BYTES:
        return _error_page("The request is too large (invalid_request).")
    try:
        query = _params(raw, repeatable="resource")
    except ValueError:
        return _error_page("The request could not be read (invalid_request).")
    pending = _pending(query, offer)
    if isinstance(pending, str):
        return _error_page(pending)
    try:
        request_id = await oauth.save_request(settings, pending)
    except HTTPException as exc:
        return _error_page("Sign-in is temporarily unavailable.", exc.status_code)
    return RedirectResponse(
        f"{offer.issuer}/oauth/consent?request={request_id}", status.HTTP_302_FOUND, _NO_STORE
    )


# -- token and revoke ---------------------------------------------------------


def _token_error(error: str, description: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, code, _NO_STORE)


async def _form(request: Request) -> dict[str, str] | JSONResponse:
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != "application/x-www-form-urlencoded":
        return _token_error("invalid_request", "expected a form body")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BYTES:
            return _token_error("invalid_request", "request too large", 413)
    try:
        return _params(bytes(body), repeatable="resource")
    except ValueError:
        return _token_error("invalid_request", "the form could not be read")


async def _failed(settings: Settings, request: Request, response: JSONResponse) -> JSONResponse:
    """Count a failed token call against its address. Only failures count: behind
    a proxy that is not trusted every caller shares one address, and nobody's
    junk may stop another's valid code or token."""
    allowed, _, retry = await api_key_limit.hit(
        settings.redis_url, _ip(request), TOKEN_FAILURES_PER_MIN, namespace="oauth-token"
    )
    if allowed:
        return response
    limited = _token_error("temporarily_unavailable", "too many requests", 429)
    limited.headers["Retry-After"] = str(retry)
    return limited


@public_router.post("/oauth/token")
async def token(request: Request, db: DB, settings: Config):
    cfg = await get_server_config(db, settings)
    offer = oauth.oauth_offer(cfg, request)
    if offer is None:
        # Not ``invalid_grant``: a client keeps its tokens while sign-in is off.
        return _token_error("temporarily_unavailable", "sign-in is not available here", 503)
    form = await _form(request)
    if isinstance(form, JSONResponse):
        return await _failed(settings, request, form)
    try:
        match form.get("grant_type"):
            case "authorization_code":
                out = await oauth.exchange_code(db, settings, cfg, offer, form)
            case "refresh_token":
                out = await oauth.refresh_tokens(db, settings, cfg, offer, form)
            case _:
                response = _token_error("unsupported_grant_type", "unsupported grant type")
                return await _failed(settings, request, response)
    except oauth.TokenError as exc:
        response = _token_error(exc.error, exc.description, exc.status_code)
        if exc.retry is not None:  # the connection's own limit
            response.headers["Retry-After"] = str(exc.retry)
            return response
        return await _failed(settings, request, response)
    return JSONResponse(out, headers=_NO_STORE)


@public_router.post("/oauth/revoke")
async def revoke(request: Request, db: DB):
    """Works even while sign-in is off."""
    form = await _form(request)
    if isinstance(form, JSONResponse):
        return form
    if not form.get("token"):
        return _token_error("invalid_request", "token is required")
    await oauth.revoke(db, form["token"], form.get("client_id"))
    return JSONResponse({}, headers=_NO_STORE)


# -- consent ------------------------------------------------------------------


async def consent_session(request: Request, db: DB) -> AuthContext:
    """``require_session``, with the 2FA refusal the consent page expects."""
    try:
        return await require_session(request, request.cookies.get(SESSION_COOKIE_NAME), db)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("code") == "2fa_enrollment_required":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "enroll_2fa") from None
        raise


Consenter = Annotated[AuthContext, Depends(consent_session)]


class AreaOut(BaseModel):
    scope: str
    requested: bool
    allowed: bool
    required: bool


class UserOut(BaseModel):
    username: str


class ConsentOut(BaseModel):
    id: str
    client_host: str
    client_name: str
    redirect_host: str
    loopback: bool
    expires_at: datetime
    user: UserOut
    nonce: str
    areas: list[AreaOut]


class DecisionIn(BaseModel):
    allow: bool
    nonce: str = Field(max_length=200)
    scopes: list[str] = Field(default_factory=list, max_length=20)


class DecisionOut(BaseModel):
    redirect_to: str


async def _load(settings: Settings, request_id: str) -> dict:
    record, done = await oauth.load_request(settings, request_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this request has expired")
    if done:
        raise HTTPException(status.HTTP_409_CONFLICT, "already decided")
    return record


def _areas(record: dict) -> list[str]:
    """``library`` and the offered areas the client asked for: nothing it did
    not ask for is shown or granted."""
    return [s for s in oauth.offered_scopes() if s in record["scopes"]]


def _nonce(settings: Settings, request_id: str, ctx: AuthContext) -> str:
    return oauth.mac(settings, "consent", request_id, str(ctx.session.id))


async def _client(settings: Settings, request_id: str, record: dict, user_id: int) -> dict:
    """``record`` with the client's validated document kept in it, so that the
    page and the decision use the same one."""
    if "client_name" in record:
        return record
    allowed, _, retry = await api_key_limit.hit(
        settings.redis_url, user_id, FETCH_PER_MIN, namespace="oauth-fetch"
    )
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many requests", {"Retry-After": str(retry)}
        )
    try:
        client = await oauth_clients.fetch_client(record["client_id"], settings.redis_url)
        if not oauth_clients.redirect_allowed(record["redirect_uri"], client.redirect_uris):
            raise oauth_clients.ClientError("redirect_uri is not registered")
    except oauth_clients.ClientError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, _UNREADABLE) from None
    record = {**record, "client_name": client.name}
    await oauth.update_request(settings, request_id, record)
    return record


@consent_router.get("/{request_id}", response_model=ConsentOut)
async def get_request(
    request_id: str, request: Request, ctx: Consenter, db: DB, settings: Config
) -> ConsentOut:
    await _offer(db, settings, request)
    record = await _load(settings, request_id)
    record = await _client(settings, request_id, record, ctx.user.id)
    host = oauth_clients.check_redirect_uri(record["redirect_uri"])
    return ConsentOut(
        id=request_id,
        client_host=oauth_clients.check_client_id(record["client_id"]),
        client_name=record["client_name"],
        redirect_host=host,
        loopback=host in oauth_clients.LOOPBACK_HOSTS,
        expires_at=record["expires_at"],
        user=UserOut(username=ctx.user.username),
        nonce=_nonce(settings, request_id, ctx),
        areas=[
            AreaOut(
                scope=scope,
                requested=True,
                allowed=oauth.may_grant(scope, ctx.perms),
                required=scope == "library",
            )
            for scope in _areas(record)
        ],
    )


def _with_params(uri: str, params: dict[str, str | None]) -> str:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    return f"{uri}{'&' if '?' in uri else '?'}{query}"


@consent_router.post("/{request_id}/decision", response_model=DecisionOut)
async def decide(
    request_id: str,
    payload: DecisionIn,
    request: Request,
    ctx: Consenter,
    db: DB,
    settings: Config,
) -> DecisionOut:
    offer = await _offer(db, settings, request)
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != "application/json":
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "expected JSON")
    if oauth.origin_of(request.headers.get("origin", "")) != offer.issuer:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "wrong origin")
    record = await _load(settings, request_id)
    nonce = _nonce(settings, request_id, ctx)
    if not hmac.compare_digest(payload.nonce.encode(), nonce.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "wrong nonce")
    if "client_name" not in record or record["resource"] != offer.resource:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this request has expired")
    scopes = [s for s in _areas(record) if s in payload.scopes and oauth.may_grant(s, ctx.perms)]
    if payload.allow and "library" not in scopes:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "library access is required")
    if not await oauth.claim_request(settings, request_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "already decided")
    answer: dict[str, str | None] = {"state": record["state"], "iss": offer.issuer}
    if payload.allow:
        answer["code"] = await oauth.create_grant(
            db,
            user_id=ctx.user.id,
            session_id=str(ctx.session.id),
            client_id=record["client_id"],
            client_name=record["client_name"],
            redirect_uri=record["redirect_uri"],
            resource=record["resource"],
            scopes=scopes,
            code_challenge=record["code_challenge"],
        )
    else:
        answer["error"] = "access_denied"
        db.add(
            AuditLog(
                user_id=ctx.user.id,
                created_by_user_id=ctx.user.id,
                action="oauth:deny",
                payload={"client_host": oauth_clients.check_client_id(record["client_id"])},
            )
        )
        await db.commit()
    return DecisionOut(redirect_to=_with_params(record["redirect_uri"], answer))


# -- connections --------------------------------------------------------------


class ConnectionOut(BaseModel):
    id: int
    client_host: str
    client_name: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    username: str | None
    mine: bool


@connections_router.get("", response_model=list[ConnectionOut])
async def list_connections(db: DB, ctx: AuthContext = Depends(require_session)):
    stmt = (
        select(OAuthGrant, User.username)
        .join(User, User.id == OAuthGrant.user_id)
        .where(OAuthGrant.activated_at.is_not(None), OAuthGrant.expires_at > datetime.now(UTC))
        .order_by(OAuthGrant.created_at.desc(), OAuthGrant.id.desc())
    )
    if not ctx.is_admin:
        stmt = stmt.where(OAuthGrant.user_id == ctx.user.id)
    return [
        ConnectionOut(
            id=g.id,
            client_host=g.label,
            client_name=g.client_name,
            scopes=g.scopes,
            created_at=g.created_at,
            last_used_at=g.last_used_at,
            expires_at=g.expires_at,
            username=username if ctx.is_admin else None,
            mine=g.user_id == ctx.user.id,
        )
        for g, username in await db.execute(stmt)
    ]


@connections_router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_connection(
    connection_id: int, db: DB, ctx: AuthContext = Depends(require_session)
) -> None:
    deny_over_mcp()
    stmt = select(OAuthGrant).where(OAuthGrant.id == connection_id).with_for_update()
    if not ctx.is_admin:
        stmt = stmt.where(OAuthGrant.user_id == ctx.user.id)
    grant = await db.scalar(stmt) if 0 < connection_id < 2**63 else None
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    oauth.add_audit(db, "disconnect", grant, by_user_id=ctx.user.id)
    await db.delete(grant)
    await db.commit()
