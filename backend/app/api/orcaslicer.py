"""OrcaSlicer sidecar sessions: open a library file in OrcaSlicer, inspect/end
the active session. Returned files are ingested by ``app.tasks.orcaslicer_exchange``.
Error bodies follow the house convention ``{"detail": {"code": ...}}``.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator

import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.config import Settings, get_settings
from app.db import get_db
from app.models.printing import Printer
from app.services import (
    events,
    library,
    orcaslicer_filaments,
    orcaslicer_plugin,
    orcaslicer_provision,
    orcaslicer_sessions,
)
from app.services import jobs as jobs_service
from app.services.launcher_token import launcher_headers
from app.services.printer_state import read_state_async
from app.services.redis_pool import get_async_redis
from app.services.server_config import ServerConfig, get_server_config

router = APIRouter(tags=["orcaslicer"])
MAX_FILES = 50


async def _redis(settings: Settings = Depends(get_settings)) -> AsyncIterator[aioredis.Redis]:
    r = get_async_redis(settings.redis_url)
    try:
        yield r
    finally:
        await r.aclose()


async def _launcher_health(cfg: ServerConfig) -> dict:
    if not cfg.orcaslicer_enabled:
        return {}
    headers = launcher_headers(cfg)
    with contextlib.suppress(httpx.HTTPError, ValueError):
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as c:
            resp = await c.get(f"{cfg.orcaslicer_launcher_url.rstrip('/')}/health", headers=headers)
        body = resp.json() if resp.status_code == 200 else {}
        return body if isinstance(body, dict) else {}
    return {}


class OpenBody(BaseModel):
    file_ids: list[int] = Field(min_length=1, max_length=MAX_FILES)
    # The printer whose loaded filaments OrcaSlicer opens with. Omitted: the first enabled
    # printer the user can see (none: OrcaSlicer opens as configured).
    printer_id: int | None = None


async def _printer_for_open(
    db: AsyncSession, ctx: AuthContext, printer_id: int | None
) -> Printer | None:
    printers = await orcaslicer_filaments.enabled_printers(db, ctx)
    if printer_id is not None:
        # 404 for hidden, disabled or unknown alike: ids of printers the user can't see
        # are not enumerable
        match = next((p for p in printers if p.id == printer_id), None)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
        return match
    return printers[0] if printers else None  # no choice made: the first visible printer


async def _open(
    slug: str,
    file_ids: list[int],
    db: AsyncSession,
    settings: Settings,
    r: aioredis.Redis,
    ctx: AuthContext,
    printer_id: int | None = None,
) -> dict:
    model = await library.get_model_by_slug(db, slug)
    files = []
    for fid in dict.fromkeys(file_ids):
        f = await _arrangeable_file(db, model, fid)
        files.append(f)
    if len({f.revision_id for f in files}) != 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "files must share one revision")
    revision = await library.get_revision_or_404(db, files[0].revision_id)
    cfg = await get_server_config(db)
    if not cfg.orcaslicer_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "orcaslicer_disabled"})
    printer = await _printer_for_open(db, ctx, printer_id)
    # keep the proxy printers / plugin file current for this launch (never blocks the open)
    await orcaslicer_provision.refresh(db, settings)
    created = await orcaslicer_sessions.create(
        db,
        settings,
        cfg,
        r,
        model=model,
        revision=revision,
        files=files,
        user_id=ctx.user.id,
        printer_id=printer.id if printer else None,
        filaments=await orcaslicer_filaments.build_spec(r, printer, db) if printer else None,
    )
    await events.publish_event(
        settings.redis_url,
        {
            "type": "orcaslicer.session_started",
            "token": created.token,
            "model_slug": model.slug,
            "file_name": created.file_name,
            "files": created.files,
        },
    )
    return {
        "token": created.token,
        "iframe_path": "/slicer/",
        "replaced_session": created.replaced,
        "printer_id": printer.id if printer else None,
        "files": created.files,
        "file": created.files[0],
        "removed_settings": created.removed_settings,
    }


async def _arrangeable_file(db: AsyncSession, model, file_id: int):
    file = await library.get_live_file(db, file_id)
    revision = await library.get_revision_or_404(db, file.revision_id) if file else None
    if file is None or revision is None or revision.model_id != model.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    if model.current_revision_id is not None and revision.id != model.current_revision_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "file is not in the current revision")
    if not file.rel_path.lower().endswith(orcaslicer_sessions.ARRANGEABLE_EXTS):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "file type cannot be opened in OrcaSlicer")
    await jobs_service.refuse_unstored(db, [file])
    return file


@router.post(
    "/models/{slug}/orcaslicer",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_perm("admin"))],
)
async def open_files_in_orcaslicer(
    slug: str,
    body: OpenBody,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    r: aioredis.Redis = Depends(_redis),
    ctx: AuthContext = Depends(require_session),
) -> dict:
    return await _open(slug, body.file_ids, db, settings, r, ctx, body.printer_id)


@router.post(
    "/models/{slug}/files/{file_id}/orcaslicer",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_perm("admin"))],
)
async def open_in_orcaslicer(
    slug: str,
    file_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    r: aioredis.Redis = Depends(_redis),
    ctx: AuthContext = Depends(require_session),
    printer_id: int | None = Query(default=None),
) -> dict:
    return await _open(slug, [file_id], db, settings, r, ctx, printer_id)


@router.post(
    "/models/{slug}/files/{file_id}/orcaslicer/add",
    dependencies=[Depends(require_perm("admin"))],
)
async def add_to_orcaslicer(
    slug: str,
    file_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    r: aioredis.Redis = Depends(_redis),
) -> dict:
    model = await library.get_model_by_slug(db, slug)
    file = await _arrangeable_file(db, model, file_id)
    cfg = await get_server_config(db)
    if not cfg.orcaslicer_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "orcaslicer_disabled"})
    rec = await orcaslicer_sessions.get_active(r)
    pid = rec.get("printer_id") if rec else None
    printer = await db.get(Printer, pid) if pid else None
    spec = await orcaslicer_filaments.build_spec(r, printer, db) if printer else None
    res = await orcaslicer_sessions.add(
        db, settings, cfg, r, model=model, file=file, filaments=spec
    )
    await events.publish_event(
        settings.redis_url,
        {
            "type": "orcaslicer.session_updated",
            "token": res["token"],
            "model_slug": model.slug,
            "files": res["files"],
        },
    )
    return {
        "mode": res["mode"],
        "file": res["file"],
        "preload": res.get("preload"),
        "removed_settings": res["removed_settings"],
    }


@router.get(
    "/orcaslicer/printers",
    dependencies=[Depends(require_perm("admin"))],
)
async def list_printers(
    db: AsyncSession = Depends(get_db),
    r: aioredis.Redis = Depends(_redis),
    ctx: AuthContext = Depends(require_session),
) -> list[dict]:
    """Enabled printers the user can see, with the colours loaded in each (the choices for
    "which printer's filaments should OrcaSlicer open with")."""
    proxy = (await _proxy_status(r)).get("printers") or {}
    out = []
    for p in await orcaslicer_filaments.enabled_printers(db, ctx):
        slots = orcaslicer_filaments.loaded_slots(await read_state_async(r, p.id))
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "model": p.model,
                "colors": [s["color"] for s in slots if s["color"]],
                # an OrcaSlicer session is connected to this printer's proxy right now
                "connected": bool((proxy.get(str(p.id)) or {}).get("connected")),
            }
        )
    return out


async def _proxy_status(r: aioredis.Redis) -> dict:
    """The proxy service's heartbeat (``tdmm:orcaslicer:proxy``); {} when it is not running."""
    with contextlib.suppress(Exception):
        raw = await r.get("tdmm:orcaslicer:proxy")
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    return {}


@router.get("/orcaslicer/connection", dependencies=[Depends(require_perm("admin"))])
async def get_connection(
    db: AsyncSession = Depends(get_db),
    r: aioredis.Redis = Depends(_redis),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Is printer sharing on, is the proxy service up, and the state of Bambu's plugin."""
    cfg = await get_server_config(db)
    enabled = cfg.orcaslicer_enabled and cfg.orcaslicer_share_printers
    proxy = await _proxy_status(r)
    errors = proxy.get("errors") or []
    running = enabled and bool(proxy.get("running"))
    error = "; ".join(str(e) for e in errors) if errors and enabled else None
    if enabled and not running:
        error = "The orcaslicer-printer service is not running (add it to your compose file)."
    return {
        "enabled": enabled,
        "proxy_running": running,
        "error": error,
        "plugin": await orcaslicer_plugin.status(settings),
    }


@router.post(
    "/orcaslicer/plugin/reinstall",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_perm("admin"))],
)
async def reinstall_plugin(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> dict:
    """Download Bambu's networking plugin again (background; watch ``/orcaslicer/connection``)."""
    cfg = await get_server_config(db)
    if not (cfg.orcaslicer_enabled and cfg.orcaslicer_share_printers):
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "sharing_disabled"})
    await orcaslicer_plugin.ensure(settings, force=True)
    return {"state": "installing"}


@router.get("/orcaslicer/filaments", dependencies=[Depends(require_session)])
async def list_user_filaments(db: AsyncSession = Depends(get_db)) -> dict:
    """The user's own OrcaSlicer filament presets (for the spool form's preset picker).
    ``online`` is false (and the list empty) when OrcaSlicer is off or its launcher unreachable."""
    cfg = await get_server_config(db)
    if not cfg.orcaslicer_enabled:
        return {"online": False, "filaments": []}
    try:
        resp = await orcaslicer_sessions.launcher_get(cfg, "/filaments")
        rows = resp.json().get("filaments") if resp.status_code == 200 else None
    except (HTTPException, ValueError, AttributeError):
        rows = None
    if not isinstance(rows, list):
        return {"online": False, "filaments": []}
    return {"online": True, "filaments": [r for r in rows if isinstance(r, dict)]}


@router.get(
    "/orcaslicer/session",
    response_model=None,
    dependencies=[Depends(require_perm("admin"))],
)
async def get_session(
    db: AsyncSession = Depends(get_db), r: aioredis.Redis = Depends(_redis)
) -> Response | dict:
    rec = await orcaslicer_sessions.get_active(r)
    if rec is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    cfg = await get_server_config(db)
    health = await _launcher_health(cfg)
    return {
        "token": rec["token"],
        "model_slug": rec["model_slug"],
        "model_id": rec["model_id"],
        "revision_id": rec["revision_id"],
        "printer_id": rec.get("printer_id"),
        "files": [{"id": f["id"], "name": f["name"]} for f in rec["files"]],
        "created_at": rec["created_at"],
        "expires_at": rec["expires_at"],
        "orcaslicer_running": bool(health.get("orcaslicer_running")),
        # latest filament preload: {status: applied|skipped|failed|none, at, mode}; "skipped"
        # = the printer/filament presets could not be resolved, OrcaSlicer opened as configured
        "preload": health.get("preload"),
        # the provision changed while this session kept OrcaSlicer from restarting
        "proxy_pending_restart": bool((health.get("proxy") or {}).get("pending_restart")),
    }


@router.delete(
    "/orcaslicer/session",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("admin"))],
)
async def end_session(
    db: AsyncSession = Depends(get_db), r: aioredis.Redis = Depends(_redis)
) -> Response:
    await orcaslicer_sessions.end(await get_server_config(db), r)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
