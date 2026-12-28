"""Server-Sent Events endpoint (SPEC "API surface"; Global Constraints: SSE
at ``GET /api/events``, Redis pub/sub channel ``tdmm:events``).
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import anyio
from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import ext_v2
from app.api.deps import (
    SESSION_COOKIE_NAME,
    extract_credential,
    require_session,
    visible_printer_ids,
)
from app.config import Settings, get_settings
from app.db import get_db, get_sessionmaker
from app.models import User
from app.models.printing import Printer
from app.printers.bambu import ECHO_HOLD_S
from app.printers.base import state_key, status_doc_key
from app.schemas.printers import PrinterStatusOut
from app.services import api_tokens
from app.services.events import CHANNEL
from app.services.permissions import load_grants
from app.services.printer_events import STATE_CHANGED
from app.services.redis_pool import get_async_redis
from app.services.server_config import get_server_config

router = APIRouter(tags=["events"])


PING_MAX_S = 15.0
RECHECK_S = 300.0  # key re-verification cadence


async def _snapshot(client, ids: list[int]) -> list[dict]:
    """Initial ``printer.status`` per printer, straight from the status docs
    printerd's publisher stored (no DB read, no build here)."""
    docs = await client.mget([status_doc_key(p) for p in ids])
    states = await client.mget([state_key(p) for p in ids])
    events: list[dict] = []
    for pid, raw_doc, raw_state in zip(ids, docs, states, strict=True):
        try:
            state = json.loads(raw_state) if raw_state else None
            doc = json.loads(raw_doc) if raw_doc else None
        except (TypeError, ValueError):
            state = doc = None
        if doc is None:
            # Never built (printerd has not published yet): bare offline status.
            doc = PrinterStatusOut(online=False).model_dump(mode="json")
        elif state is None:
            doc["online"] = False  # printerd gone / lease lapsed; keep the rest as-is
        else:
            doc["last_report_at"] = state.get("last_report_at", doc.get("last_report_at"))
        events.append(
            {"type": "printer.status", "printer_id": pid, "status": doc, "echo_hold_s": ECHO_HOLD_S}
        )
    return events


async def _event_stream(
    redis_url: str,
    heartbeat_interval: float,
    *,
    printer_ids: list[int] | None = None,
    key_stream: bool = False,
    recheck: Callable[[], Awaitable[set[int] | None]] | None = None,
    visible_ids: set[int] | None = None,
    user_id: int | None = None,
) -> AsyncIterator[bytes]:
    """``printer_ids`` (already ACL-intersected) enables ``printer.*`` events;
    ``key_stream`` restricts the stream to ``print_job.updated`` + ``printer.*``
    for those printers. Pure relay: the snapshot comes from the stored status
    docs and ``printer.delta`` events are forwarded as printerd published them."""
    client = get_async_redis(redis_url)
    pubsub = client.pubsub()
    await pubsub.subscribe(CHANNEL)
    # Wait for the server's subscribe ack before reading the snapshot, so a delta
    # published in between can't be lost (merge patches replay idempotently).
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        ack = await pubsub.get_message(timeout=1.0)
        if ack is not None and ack.get("type") == "subscribe":
            break
    ids = set(printer_ids or [])
    # Non-admin web sessions: print_job.*/printer.* always limited to the
    # caller's visible printers, even with no printer_ids param.
    scope = ids if (ids or key_stream or visible_ids is None) else visible_ids
    want_printer = bool(ids)
    heartbeat = min(heartbeat_interval, PING_MAX_S)
    last_out = time.monotonic()
    next_recheck = last_out + RECHECK_S
    filter_ids = key_stream or bool(ids) or visible_ids is not None
    try:
        if ids:
            for ev in await _snapshot(client, sorted(ids)):
                last_out = time.monotonic()
                yield f"data: {json.dumps(ev, separators=(',', ':'))}\n\n".encode()
        while True:
            now = time.monotonic()
            due = last_out + heartbeat
            if recheck:
                due = min(due, next_recheck)
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=max(0.0, due - now)
            )
            if message is not None:
                data = message["data"]
                if isinstance(data, bytes):
                    data = data.decode()
                if _forward(data, scope, key_stream, filter_ids, want_printer, user_id):
                    last_out = time.monotonic()
                    yield f"data: {data}\n\n".encode()
            if recheck and time.monotonic() >= next_recheck:
                next_recheck = time.monotonic() + RECHECK_S
                allowed = await recheck()
                if allowed is None:
                    return  # key revoked / expired / owner deactivated
                ids &= allowed
            if time.monotonic() - last_out >= heartbeat:
                last_out = time.monotonic()
                yield b": ping\n\n"
    finally:
        # Client disconnect closes this generator from inside an already-
        # cancelled scope (Starlette cancels the request task, which throws
        # into wherever the generator was suspended -- here, the
        # `get_message` await above). Without shielding, the FIRST await
        # below raises `CancelledError` immediately, skipping
        # `pubsub.aclose()`/`client.aclose()` entirely and leaking the Redis
        # connection. Shield just these cleanup awaits so they run to
        # completion regardless of the outer cancellation.
        with anyio.CancelScope(shield=True):
            await pubsub.unsubscribe(CHANNEL)
            await pubsub.aclose()
            await client.aclose()


def _forward(
    data: str,
    ids: set[int],
    key_stream: bool,
    filter_ids: bool,
    want_printer: bool = True,
    user_id: int | None = None,
) -> bool:
    """Whether a pub/sub payload goes out on this stream. Streams with a
    printer set (always for keys) get only allowed printers' print/printer
    events; others are unfiltered. ``printer.state_changed`` is an internal
    wake-up and never leaves; ``printer.*`` needs ``want_printer``.
    ``guide_progress.*``, ``guide_build.*`` and ``hardware_import.*`` reach only
    their own user's sessions."""
    try:
        ev = json.loads(data)
    except ValueError:
        return not key_stream
    typ = ev.get("type", "") if isinstance(ev, dict) else ""
    if typ == STATE_CHANGED:
        return False
    if typ.startswith(("guide_progress.", "guide_build.", "hardware_import.")):
        return user_id is not None and ev.get("user_id") == user_id
    if typ.startswith("printer."):
        return want_printer and ev.get("printer_id") in ids
    if typ.startswith("print_job."):
        return not filter_ids or ev.get("printer_id") in ids
    return not key_stream


def _key_recheck(token: str) -> Callable[[], Awaitable[set[int] | None]]:
    """Re-verify a key mid-stream: the current allowlist, or None if the key
    is revoked/expired/lost ``read`` or its owner is inactive."""

    async def check() -> set[int] | None:
        async with get_sessionmaker()() as db:
            key = await api_tokens.verify(db, token)
            if key is None or "read" not in (key.scopes or []):
                return None
            owner = await db.get(User, key.user_id)
            if owner is None or not owner.is_active:
                return None
            _, perms, acl = await load_grants(db, owner)
            if "admin" in perms:
                acl = dict.fromkeys((await db.execute(select(Printer.id))).scalars().all(), 1)
            if not api_tokens.SCOPE_PERMS["read"] <= (perms & api_tokens.scope_perms(key.scopes)):
                return None
            if key.printer_ids:
                acl = {p: a for p, a in acl.items() if p in key.printer_ids}
            return set(acl)

    return check


async def _heartbeat_s(db: AsyncSession) -> float:
    return (await get_server_config(db)).sse_heartbeat_s


@dataclass(slots=True)
class StreamAuth:
    is_key: bool
    allowed: set[int] | None  # None = unrestricted (admin session)
    token: str | None = None
    headers: dict[str, str] | None = None
    user_id: int | None = None  # web sessions only


async def stream_auth(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    tdmm_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StreamAuth:
    """Session cookie (web) OR a scoped ``read`` API key (HA)."""
    bearer = authorization is not None and authorization.lower().startswith("bearer ")
    if x_api_key or bearer:
        auth = await ext_v2.require_key(request, response, authorization, x_api_key, db, settings)
        if "read" not in (auth.key.scopes or []):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "missing scope: read")
        if not api_tokens.SCOPE_PERMS["read"] <= auth.ctx.perms:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "key owner lacks the permission")
        hdrs = {k: v for k, v in response.headers.items() if k.lower().startswith("x-ratelimit")}
        return StreamAuth(
            True,
            set(auth.ctx.printer_acl),
            extract_credential(authorization, x_api_key),
            hdrs,
        )
    ctx = await require_session(request, tdmm_session, db)
    return StreamAuth(False, visible_printer_ids(ctx), user_id=ctx.user.id)


def _parse_ids(raw: str | None) -> set[int] | None:
    if raw is None or not raw.strip():
        return None
    try:
        return {int(p) for p in raw.split(",") if p.strip()}
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad printer_ids") from None


@router.get("/events")
async def sse_events(
    printer_ids: str | None = Query(default=None),
    auth: StreamAuth = Depends(stream_auth),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    # Read once per stream open (the session is closed below, not held for the stream's lifetime).
    heartbeat = await _heartbeat_s(db)
    wanted = _parse_ids(printer_ids)
    if auth.is_key:
        ids = auth.allowed if wanted is None else auth.allowed & wanted
    elif wanted is None:
        ids = set()  # web unchanged: no printer.* unless asked
    elif auth.allowed is None:
        existing = (await db.execute(select(Printer.id).where(Printer.id.in_(wanted)))).scalars()
        ids = set(existing)
    else:
        ids = auth.allowed & wanted
    # FastAPI >= 0.118 runs yield-dependency teardown only after the response
    # finishes -- for SSE that is the stream's lifetime -- so release the
    # connection explicitly before streaming.
    await db.close()
    return StreamingResponse(
        _event_stream(
            settings.redis_url,
            heartbeat,
            printer_ids=sorted(ids),
            key_stream=auth.is_key,
            visible_ids=None if auth.is_key else auth.allowed,
            recheck=_key_recheck(auth.token) if auth.is_key and auth.token else None,
            user_id=auth.user_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            **(auth.headers or {}),
        },
    )
