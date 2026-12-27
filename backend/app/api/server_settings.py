"""Admin "Server" settings API (``/settings/server``): the DB-backed infra
knobs in ``app.services.server_config`` plus live probes for the sidecars.
Admin only (``require_perm("admin")``), like ``admin_ops``."""

from __future__ import annotations

import contextlib
import json
import time

import anyio
import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm
from app.config import Settings, get_settings
from app.db import get_db
from app.logging_config import apply_level
from app.models import AuditLog
from app.schemas.settings import (
    ProbeOut,
    ServerDerivedOut,
    ServerSettingsIn,
    ServerSettingsOut,
    ServerStatusOut,
    SlicerProbeOut,
    SlicerTestIn,
    SlicerTestOut,
    VpStatusOut,
)
from app.services import events, mailer, obico, orcaslicer_provision, two_factor
from app.services.mcp_guard import deny_over_mcp
from app.services.oauth import offer_status
from app.services.redis_pool import get_async_redis
from app.services.server_config import (
    ENV_SEED,
    SECRET_MASK,
    ServerConfig,
    cookie_secure,
    flat,
    get_server_config,
    ignored_env,
    migrate_legacy_slicer,
    seeded_fields,
    set_server_config,
)

router = APIRouter(
    prefix="/settings/server",
    tags=["server-settings"],
    dependencies=[Depends(require_perm("admin"))],
)
_admin = Depends(require_perm("admin"))

VP_STATUS_KEY = "tdmm:vp:status"
PROBE_KEY = "tdmm:server:probe"
PROBE_TTL_S = 10
SLICER_TEST_TIMEOUT_S = 5.0
SLICER_PROBE_TIMEOUT_S = 3.0
OBICO_PROBE_TIMEOUT_S = 2.0
SLICER_INFO_KEYS = (
    "version",
    "slicer_name",
    "slicer_version",
    "busy",
    "running",
    "max_concurrency",
    "job_timeout_s",
    "mem_limit",
)


async def _out(db: AsyncSession, request: Request) -> ServerSettingsOut:
    cfg = await get_server_config(db)
    seeded = await seeded_fields(db)
    return ServerSettingsOut(
        config=cfg,
        seeded_from_env={f: ENV_SEED[f] for f in seeded},
        ignored_env=ignored_env(),
        mcp_oauth_status=offer_status(cfg),
        derived=ServerDerivedOut(
            cookie_secure=cookie_secure(cfg, None) if cfg.public_url else None,
            request_origin=str(request.base_url).rstrip("/"),
        ),
    )


@router.get("", response_model=ServerSettingsOut)
async def get_server_settings(
    request: Request, db: AsyncSession = Depends(get_db)
) -> ServerSettingsOut:
    await migrate_legacy_slicer(db)
    return await _out(db, request)


async def _guard_email_2fa(db: AsyncSession) -> None:
    """Without SMTP, accounts whose only second factor is emailed codes can no
    longer sign in."""
    if n := await db.scalar(two_factor.email_only_count()):
        raise HTTPException(status.HTTP_409_CONFLICT, two_factor.smtp_required_message(n))


@router.put("", response_model=ServerSettingsOut)
async def put_server_settings(
    payload: ServerSettingsIn,
    request: Request,
    ctx: AuthContext = _admin,
    db: AsyncSession = Depends(get_db),
) -> ServerSettingsOut:
    deny_over_mcp()
    await migrate_legacy_slicer(db)
    old = await get_server_config(db)
    incoming = ServerConfig.model_validate(payload.model_dump())
    pw = incoming.smtp.password
    if pw is not None and pw.get_secret_value() == SECRET_MASK:
        # "***" = keep the stored secret, but never send it somewhere new.
        moved = any(
            getattr(incoming.smtp, f) != getattr(old.smtp, f)
            for f in ("host", "port", "security", "username")
        )
        if moved and old.smtp.password is not None and incoming.smtp.host:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "the SMTP server settings changed: enter the SMTP password again",
            )
        incoming.smtp.password = old.smtp.password
    tok = incoming.orcaslicer_launcher_token
    if tok is not None and tok.get_secret_value() == SECRET_MASK:
        moved = incoming.orcaslicer_launcher_url != old.orcaslicer_launcher_url
        if moved and old.orcaslicer_launcher_token and incoming.orcaslicer_launcher_url:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "the OrcaSlicer launcher URL changed: enter the launcher token again",
            )
        incoming.orcaslicer_launcher_token = old.orcaslicer_launcher_token
    if old.smtp.configured and not incoming.smtp.configured:
        await _guard_email_2fa(db)
    new = await set_server_config(db, incoming, commit=False)
    fo, fn = flat(old), flat(new)
    # Secrets never enter the audit diff -- only that they changed.
    secret_fields = ("smtp.password", "orcaslicer_launcher_token")
    changed = {
        f: ([None, None] if f in secret_fields else [fo[f], fn[f]]) for f in fn if fo[f] != fn[f]
    }
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            action="server_settings.update",
            payload={"changed": changed},
        )
    )
    await db.commit()
    apply_level(new.log_level)
    if (old.orcaslicer_enabled, old.orcaslicer_share_printers) != (
        new.orcaslicer_enabled,
        new.orcaslicer_share_printers,
    ):
        await orcaslicer_provision.refresh(db, get_settings())
        await events.publish_event(
            get_settings().redis_url, {"type": "orcaslicer.printers_changed"}
        )
    return await _out(db, request)


class SmtpTestIn(BaseModel):
    to: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")


class SmtpTestOut(BaseModel):
    ok: bool
    error: str | None = None


@router.post("/smtp/test", response_model=SmtpTestOut)
async def test_smtp(payload: SmtpTestIn, db: AsyncSession = Depends(get_db)) -> SmtpTestOut:
    """Send a test message synchronously through the SAVED server SMTP."""
    cfg = (await get_server_config(db)).smtp
    if not cfg.configured:
        return SmtpTestOut(ok=False, error="not_configured")
    try:
        await anyio.to_thread.run_sync(
            mailer.deliver,
            cfg,
            payload.to,
            "SMTP test",
            "This is a test message from your server. SMTP is working.",
        )
    except mailer.MailError as exc:
        return SmtpTestOut(ok=False, error=str(exc))
    return SmtpTestOut(ok=True)


async def _probe(url: str, timeout: float) -> tuple[bool, str, int | None]:
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            resp = await client.get(url)
    except httpx.TimeoutException:
        return False, "timed out", None
    except httpx.HTTPError as exc:
        return False, type(exc).__name__, None
    ms = int((time.monotonic() - start) * 1000)
    if resp.status_code == 200:
        return True, "ok", ms
    return False, f"HTTP {resp.status_code}", ms


@router.post("/slicer/test", response_model=SlicerTestOut)
async def test_slicer(payload: SlicerTestIn, db: AsyncSession = Depends(get_db)) -> SlicerTestOut:
    url = (payload.url or (await get_server_config(db)).slicer_url).strip().rstrip("/")
    if not url:
        return SlicerTestOut(ok=False, latency_ms=None, detail="not_configured")
    ok, detail, ms = await _probe(f"{url}/health", SLICER_TEST_TIMEOUT_S)
    return SlicerTestOut(ok=ok, latency_ms=ms, detail=detail)


async def _probe_slicer(url: str) -> tuple[bool, str, dict | None]:
    """`_probe` plus the sidecar's `/health` body (version, busy x/max, limits)."""
    try:
        async with httpx.AsyncClient(timeout=SLICER_PROBE_TIMEOUT_S) as client:
            resp = await client.get(url)
    except httpx.TimeoutException:
        return False, "timed out", None
    except httpx.HTTPError as exc:
        return False, type(exc).__name__, None
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}", None
    info = None
    try:
        body = resp.json()
        if isinstance(body, dict):
            info = {k: body.get(k) for k in SLICER_INFO_KEYS if body.get(k) is not None}
            # Pre-OrcaSlicer sidecars only report `bambu_version`.
            if "slicer_version" not in info and body.get("bambu_version"):
                info["slicer_version"] = body["bambu_version"]
    except ValueError:
        pass
    return True, "ok", info


async def _probes(r: aioredis.Redis, cfg: ServerConfig, obico_url: str) -> dict:
    ident = f"{cfg.slicer_enabled}|{cfg.slicer_url}|{obico_url}"
    try:
        raw = await r.get(PROBE_KEY)
        if raw:
            cached = json.loads(raw)
            if cached.get("ident") == ident:
                return cached
    except (aioredis.RedisError, ValueError):
        pass
    if not cfg.slicer_enabled:
        slicer = {"ok": False, "detail": "disabled"}
    elif not cfg.slicer_url:
        slicer = {"ok": False, "detail": "not_configured"}
    else:
        ok, detail, info = await _probe_slicer(f"{cfg.slicer_url}/health")
        slicer = {"ok": ok, "detail": detail, "info": info}
    ok, detail, _ = await _probe(f"{obico_url}/hc/", OBICO_PROBE_TIMEOUT_S)
    out = {"ident": ident, "slicer": slicer, "obico": {"ok": ok, "detail": detail}}
    with contextlib.suppress(aioredis.RedisError):
        await r.set(PROBE_KEY, json.dumps(out), ex=PROBE_TTL_S)
    return out


async def _vp_status(r: aioredis.Redis) -> VpStatusOut:
    try:
        raw = await r.get(VP_STATUS_KEY)
        if raw:
            data = json.loads(raw)
            if data.get("state") in ("idle", "running", "error"):
                return VpStatusOut(**data)
    except (aioredis.RedisError, ValueError, TypeError):
        pass
    return VpStatusOut(state="offline")


@router.get("/status", response_model=ServerStatusOut)
async def server_status(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> ServerStatusOut:
    cfg = await get_server_config(db)
    obico_url = (await obico.get_config(db, settings)).url
    r = get_async_redis(settings.redis_url)
    try:
        probes = await _probes(r, cfg, obico_url)
        vp = await _vp_status(r)
    finally:
        await r.aclose()
    slicer = SlicerProbeOut(**probes["slicer"])
    live = cfg.slicer_enabled and bool(cfg.slicer_url)
    return ServerStatusOut(
        slicer=slicer,
        slicer_healthy=slicer.ok if live else None,
        obico=ProbeOut(**probes["obico"]),
        virtual_printer=vp,
    )
