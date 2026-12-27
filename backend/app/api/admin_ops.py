"""Q7 admin ops: backups, support bundle (admin only); ops settings and the
update badge data (``settings:write`` / any session)."""

from __future__ import annotations

import io
import json
import platform
import re
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from importlib import metadata

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm
from app.config import Settings, get_settings
from app.db import get_db
from app.logging_config import RING
from app.models import BackupRun, Setting
from app.schemas.ops import (
    BackupRunOut,
    LeftoverBlobsOut,
    LeftoverCleanupOut,
    OpsSettingsIn,
    OpsSettingsOut,
    RestoreSettingsOut,
    UpdateOut,
)
from app.services import backup as backup_svc
from app.services import blob_sweep, schedules, service_status, updates
from app.services.log_stream import redact_line
from app.services.mcp_guard import deny_over_mcp
from app.services.notify import events
from app.services.ops_settings import get_ops_config, get_update_cache, set_ops_config
from app.services.redis_pool import get_async_redis
from app.services.service_status import AdminStatusOut
from app.tasks import base
from app.tasks.ops import backup_run, updates_check

router = APIRouter(
    prefix="/admin", tags=["admin-ops"], dependencies=[Depends(require_perm("admin"))]
)
settings_router = APIRouter(
    prefix="/settings/ops",
    tags=["ops-settings"],
    dependencies=[Depends(require_perm("settings:write"))],
)
_admin = Depends(require_perm("admin"))
system_router = APIRouter(prefix="/system", tags=["system"])

_SECRET_RE = re.compile(
    r"(token|password|secret|_enc$|api_?key|access_?key|private|credential)", re.I
)


def redact(value: object) -> object:
    if isinstance(value, dict):
        return {k: ("***" if _SECRET_RE.search(k) and v else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


# --- backups -----------------------------------------------------------


def _leftover_stats() -> LeftoverBlobsOut:
    with base.sync_session() as s:
        st = blob_sweep.get_stats(s)
        try:
            keep_h, error = schedules.keep_hours(s, get_settings()), None
        except schedules.InvalidSettings as e:
            # Counts still work (shown against the default window); the error is
            # exposed and nothing will be deleted until it is repaired.
            keep_h, error = schedules.BY_ID["blob_sweep"].fields[0].default, str(e)
        ready, recent = blob_sweep.count_split(s, timedelta(hours=keep_h))
        return LeftoverBlobsOut(count=ready + recent, ready=ready, recent=recent, error=error, **st)


def _leftover_cleanup(settings: Settings) -> blob_sweep.SweepResult | None:
    with schedules.job_lock(settings, "blob_sweep"), base.sync_session() as s:
        res = blob_sweep.run_locked(s, settings)
        if res is not None:
            schedules.record_manual(s, "blob_sweep", "ok", f"removed {res.deleted}")
        return res


@router.get("/blobs/leftovers", response_model=LeftoverBlobsOut)
async def leftover_blobs() -> LeftoverBlobsOut:
    """Blob rows nothing references any more, plus when the sweep last ran."""
    return await run_in_threadpool(_leftover_stats)


@router.post("/blobs/leftovers/cleanup", response_model=LeftoverCleanupOut)
async def cleanup_leftover_blobs(
    settings: Settings = Depends(get_settings),
) -> LeftoverCleanupOut:
    """Run the leftover-blob cleanup now (configured keep time, even when the schedule is off)."""
    try:
        res = await run_in_threadpool(_leftover_cleanup, settings)
    except schedules.JobBusy:
        raise HTTPException(status.HTTP_409_CONFLICT, "a cleanup is already running") from None
    except schedules.InvalidSettings as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    if res is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a cleanup is already running")
    return LeftoverCleanupOut(
        deleted=res.deleted,
        bytes=res.bytes,
        skipped=res.skipped_archive + res.skipped_locked + res.skipped_referenced,
    )


@router.post("/backups/run", response_model=BackupRunOut, status_code=status.HTTP_202_ACCEPTED)
async def run_backup(ctx: AuthContext = _admin, db: AsyncSession = Depends(get_db)) -> BackupRun:
    deny_over_mcp()
    now = datetime.now(UTC)
    stale = await db.execute(
        update(BackupRun)
        .where(
            BackupRun.status == "running",
            BackupRun.created_at < now - timedelta(seconds=backup_svc.STALE_AFTER_S),
        )
        .values(status="failed", error="timed out (worker killed)", finished_at=now)
    )
    await db.commit()
    if stale.rowcount:
        events.emit_bg("backup_failed", payload={"error": "timed out (worker killed)"})
    running = await db.scalar(select(BackupRun.id).where(BackupRun.status == "running").limit(1))
    if running is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a backup is already running")
    run = BackupRun(kind="manual", status="running", created_by_user_id=ctx.user.id)
    db.add(run)
    await db.commit()
    await db.refresh(run)
    run_id = run.id
    backup_run.delay(run_id)
    db.expire_all()
    return await db.get(BackupRun, run_id)


@router.get("/backups", response_model=list[BackupRunOut])
async def list_backups(db: AsyncSession = Depends(get_db)) -> list[BackupRun]:
    return list(
        (await db.scalars(select(BackupRun).order_by(BackupRun.id.desc()).limit(100))).all()
    )


def _restore(run_id: int, settings: Settings) -> int:
    with base.sync_session() as s:
        run = s.get(BackupRun, run_id)
        if run is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "backup not found")
        try:
            return backup_svc.restore_settings(s, settings, run)
        except backup_svc.BackupError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.post("/backups/{run_id}/restore-settings", response_model=RestoreSettingsOut)
async def restore_settings(
    run_id: int, settings: Settings = Depends(get_settings)
) -> RestoreSettingsOut:
    return RestoreSettingsOut(restored=await run_in_threadpool(_restore, run_id, settings))


# --- support bundle ----------------------------------------------------


def _versions(settings: Settings, alembic_rev: str | None) -> dict:
    pkgs = {}
    for name in ("fastapi", "sqlalchemy", "celery", "redis", "httpx", "paho-mqtt", "alembic"):
        try:
            pkgs[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pkgs[name] = None
    return {
        "app_version": settings.app_version,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "alembic_revision": alembic_rev,
        "packages": pkgs,
    }


async def _service_logs(settings: Settings) -> str:
    """Last lines shipped by every service (api/workers/beat/printerd), redacted."""
    from app.services import log_stream as ls

    r = get_async_redis(settings.redis_url)
    try:
        raw = await r.lrange(ls.LOG_LIST_KEY, 0, 1999)
    except Exception:  # noqa: BLE001 - the bundle must still build without redis
        return ""
    finally:
        await r.aclose()
    entries = list(reversed(ls.parse_entries(raw)))
    return "\n".join(ls.format_entry(e) for e in entries) + "\n"


@router.get("/support-bundle")
async def support_bundle(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> Response:
    rows = (await db.scalars(select(Setting).order_by(Setting.key))).all()
    redacted = {r.key: redact(r.value) for r in rows}
    try:
        rev = await db.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception:  # noqa: BLE001
        rev = None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("settings.json", json.dumps(redacted, indent=2, sort_keys=True))
        z.writestr("versions.json", json.dumps(_versions(settings, rev), indent=2))
        z.writestr("logs.txt", "\n".join(redact_line(x) for x in list(RING.lines)[-1000:]) + "\n")
        z.writestr("logs-services.txt", await _service_logs(settings))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="tdmm-support-{stamp}.zip"'},
    )


# --- ops settings ------------------------------------------------------


async def _settings_out(db: AsyncSession, settings: Settings) -> OpsSettingsOut:
    c = await get_ops_config(db, settings)
    return OpsSettingsOut(
        backup_enabled=c.backup_enabled,
        backup_interval_hours=c.backup_interval_hours,
        backup_retention=c.backup_retention,
        git_provider=c.git_provider,
        git_base_url=c.git_base_url,
        git_repo=c.git_repo,
        git_branch=c.git_branch,
        git_token_set=bool(c.git_token),
        git_push_dump=c.git_push_dump,
        update_check_enabled=c.update_check_enabled,
    )


@settings_router.get("", response_model=OpsSettingsOut)
async def get_ops_settings(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> OpsSettingsOut:
    return await _settings_out(db, settings)


@settings_router.put("", response_model=OpsSettingsOut)
async def put_ops_settings(
    payload: OpsSettingsIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OpsSettingsOut:
    patch = payload.model_dump(exclude_unset=True)
    for k in (
        "backup_enabled",
        "backup_interval_hours",
        "backup_retention",
        "update_check_enabled",
        "git_branch",
        "git_push_dump",
    ):
        if patch.get(k) is None:
            patch.pop(k, None)
    stored = await get_ops_config(db, settings)
    moved = any(
        k in patch and (patch[k] or "").rstrip("/") != (getattr(stored, k) or "").rstrip("/")
        for k in ("git_provider", "git_base_url")
    )
    # Clearing the provider turns the push off: nothing is sent.
    off = "git_provider" in patch and not patch["git_provider"]
    if moved and not off and stored.git_token and patch.get("git_token") in (None, "***"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "the git server changed: enter the access token again",
        )
    await set_ops_config(db, settings, patch)
    return await _settings_out(db, settings)


# --- update badge ------------------------------------------------------


@system_router.get("/update", response_model=UpdateOut)
async def get_update(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> UpdateOut:
    cache = await get_update_cache(db)
    if updates.is_stale(cache, settings.app_version):
        # Cache is empty or predates the running release: refresh once (deduped)
        # instead of showing a "latest" older than current until the daily beat.
        enabled = (await get_ops_config(db, settings)).update_check_enabled
        if enabled:
            r = get_async_redis(settings.redis_url)
            try:
                if await r.set(updates.LOCK_KEY, "1", nx=True, ex=updates.LOCK_TTL_S):
                    updates_check.delay()
            finally:
                await r.aclose()
        if cache and updates._parse(cache.get("latest")):
            return UpdateOut(
                latest=None,
                current=settings.app_version,
                url=None,
                notes=None,
                update_available=False,
                checked_at=None,
                error=None,
                checking=enabled,
            )
    cache = cache or {}
    return UpdateOut(
        latest=cache.get("latest"),
        current=settings.app_version,
        url=cache.get("url"),
        notes=cache.get("notes"),
        # Recompute vs the running version: the stored flag goes stale after an upgrade.
        update_available=updates.is_newer(cache.get("latest"), settings.app_version),
        checked_at=cache.get("checked_at"),
        error=cache.get("error"),
    )


@router.post("/updates/check", response_model=UpdateOut)
async def check_update_now(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> UpdateOut:
    """Admin "Check now": fetch the latest release immediately."""

    def _run() -> dict:
        with schedules.job_lock(settings, "updates_check"), base.sync_session() as s:
            return updates.check(s, settings)

    try:
        await run_in_threadpool(_run)
    except schedules.JobBusy:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an update check is already running"
        ) from None
    db.expire_all()
    return await get_update(db=db, settings=settings)


@router.get("/status", response_model=AdminStatusOut)
async def admin_status(
    refresh: bool = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AdminStatusOut:
    """Health of every backing service and sidecar (admin only, cached ~15 s)."""
    r = get_async_redis(settings.redis_url)
    try:
        return await service_status.cached_collect(db, r, settings, refresh=refresh)
    finally:
        await r.aclose()
