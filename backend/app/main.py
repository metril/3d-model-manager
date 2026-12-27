"""FastAPI application factory and ASGI entrypoint (``app.main:app``)."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

from app.api import api_router
from app.api.oauth import public_router as oauth_router
from app.api.orcaslicer_proxy import close_client as close_orcaslicer_client
from app.api.orcaslicer_proxy import router as orcaslicer_router
from app.config import get_settings
from app.db import get_sessionmaker
from app.logging_config import LevelPoller, apply_level, configure_logging
from app.mcp_server import PATH as MCP_PATH
from app.mcp_server import McpEndpoint
from app.security_headers import SecurityHeadersMiddleware
from app.services import key_expiry, offline_watcher, spool, storage_backends
from app.services.app_config import get_app_config, seed_app_config, warn_ignored_env
from app.services.bootstrap import ensure_admin_user
from app.services.obico import seed_obico_config
from app.services.secrets_at_rest import reencrypt_secrets_at_rest
from app.services.server_config import (
    get_server_config,
    seed_server_config,
    warn_ignored_server_env,
)
from app.services.slicer_profiles import backfill_profile_meta_async
from app.static import mount_spa
from app.storage.errors import StorageNotConnected

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run first-run bootstrap (SPEC requirement 1), create the upload spool
    directory (Task 6), seed the DB-backed runtime feature settings from env
    (Round 10; a no-op once seeded) and warn about any now-ignored deprecated
    env var, and eagerly re-encrypt any legacy plaintext secret (M6 A1) --
    all once on startup.
    """
    spool.ensure_spool_dir(get_settings())
    async with get_sessionmaker()() as session:
        await ensure_admin_user(session)
        settings = get_settings()
        if await seed_app_config(session, settings):
            config = await get_app_config(session, settings)
            logger.info(
                "Seeded app settings from env: printer_enabled=%s scan_interval_s=%s "
                "collection_sync_interval_s=%s watch_interval_s=%s watch_stable_s=%s",
                config.printer_enabled,
                config.scan_interval_s,
                config.collection_sync_interval_s,
                config.watch_interval_s,
                config.watch_stable_s,
            )
        warn_ignored_env(logger)
        if await seed_server_config(session, settings):
            logger.info("Seeded server settings (env / legacy app row / defaults)")
        await seed_obico_config(session, settings)
        server_cfg = await get_server_config(session, settings)
        warn_ignored_server_env(settings, server_cfg)
        apply_level(server_cfg.log_level)
        await reencrypt_secrets_at_rest(session, settings)
        await backfill_profile_meta_async(session)
        await storage_backends.prepare_first_run(session, settings)
    await _sync_orcaslicer_proxy(get_settings())
    poll_task = asyncio.create_task(_poll_log_level())
    offline_task = asyncio.create_task(offline_watcher.watch(get_settings().redis_url))
    expiry_task = asyncio.create_task(key_expiry.watch(get_settings().redis_url))
    from app.services import orcaslicer_proxy

    proxy_task = asyncio.create_task(orcaslicer_proxy.watch(get_settings()))
    try:
        async with app.state.mcp.run():
            yield
    finally:
        proxy_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await proxy_task
        offline_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await offline_task
        expiry_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await expiry_task
        await close_orcaslicer_client()
        poll_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poll_task


async def _sync_orcaslicer_proxy(settings) -> None:
    """Reconcile the OrcaSlicer proxy printers and the provision file at start (best effort)."""
    from app.services import orcaslicer_proxy

    try:
        async with get_sessionmaker()() as session:
            await orcaslicer_proxy.resync(session, settings)
    except Exception:  # noqa: BLE001
        logger.warning("OrcaSlicer proxy sync at startup failed", exc_info=True)


_LEVEL_POLL_INTERVAL_S = 15.0


async def _poll_log_level() -> None:
    """Pick up `server.log_level` edits made through another api replica."""
    poller = LevelPoller(ttl_s=0)
    while True:
        await asyncio.sleep(_LEVEL_POLL_INTERVAL_S)
        try:
            await poller.maybe_apply(get_sessionmaker())
        except Exception:  # noqa: BLE001 -- a transient DB error must not end the poll loop
            logger.warning("log-level poll failed", exc_info=True)


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    configure_logging()
    settings = get_settings()
    # `version` is the APP_VERSION baked in at image build time (see
    # docker/Dockerfile); it surfaces in /api/openapi.json's `info.version`
    # and in the /docs page header.
    app = FastAPI(title="3D Model Manager", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(StorageNotConnected)
    async def not_connected(_request: Request, exc: StorageNotConnected) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": "storage_not_connected"}, status_code=503)

    app.include_router(api_router, prefix="/api")
    # OrcaSlicer sidecar proxy: outside /api, before the SPA catch-all.
    app.include_router(orcaslicer_router)
    # OAuth sign-in for /mcp: its paths are fixed by the specifications.
    app.include_router(oauth_router)
    # MCP server for the library API: also before the SPA catch-all.
    app.state.mcp = McpEndpoint(app)
    app.router.routes.append(Route(MCP_PATH, app.state.mcp))

    # SPA static serving (Task 9): only when STATIC_DIR is set AND
    # actually has a built frontend in it. Registered last so its catch-all
    # route never shadows an api_router route.
    if settings.static_dir is not None:
        static_dir = Path(settings.static_dir)
        if (static_dir / "index.html").is_file():
            mount_spa(app, static_dir)
        else:
            logger.warning("STATIC_DIR=%s has no index.html; SPA serving disabled", static_dir)

    return app


app = create_app()
