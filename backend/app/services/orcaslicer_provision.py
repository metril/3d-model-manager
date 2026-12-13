"""Write ``<exchange>/.provision/provision.json`` for the OrcaSlicer launcher.

The file tells the (root) launcher which proxy printers to seed into OrcaSlicer, where the
proxy service listens and which CA / plugin to install. The api owns it; every other
consumer of the exchange dir ignores dot-entries. ``refresh`` runs on startup, printer and
setting changes and before each open, and NEVER raises: a failure must not block opening
OrcaSlicer (the launcher then just starts it as before).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.crypto import decrypt_secret
from app.models import VirtualPrinter
from app.services import orcaslicer_plugin
from app.services.redis_pool import get_async_redis
from app.services.server_config import ServerConfig, get_server_config
from app.virtual_printer import certs, proxy_layout
from app.virtual_printer.catalog import MODELS

log = logging.getLogger(__name__)

PROXY_HOST = "orcaslicer-printer"
CA_NAME = "ca.pem"
FILE_NAME = "provision.json"
MAX_NAME = 64


def _atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


PROXY_STATUS_KEY = "tdmm:orcaslicer:proxy"  # the proxy service's heartbeat (90 s TTL)


async def proxy_alive(settings: Settings) -> bool:
    """The ``orcaslicer-printer`` service has a live heartbeat. Deployments that upgraded the
    image but not their compose file never get one, and then behave exactly as before."""
    try:
        r = get_async_redis(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
        try:
            return bool(await r.exists(PROXY_STATUS_KEY))
        finally:
            await r.aclose()
    except Exception:  # noqa: BLE001
        return False


async def build(db: AsyncSession, settings: Settings, cfg: ServerConfig) -> dict:
    """The provision document (without the CA, which is a sibling file)."""
    if not (cfg.orcaslicer_enabled and cfg.orcaslicer_share_printers):
        return {"version": 1, "enabled": False}
    if not await proxy_alive(settings):
        return {"version": 1, "enabled": False}
    rows = (
        await db.scalars(
            select(VirtualPrinter)
            .where(
                VirtualPrinter.internal.is_(True),
                VirtualPrinter.enabled.is_(True),
                VirtualPrinter.proxy_slot.is_not(None),
                VirtualPrinter.target_printer_id.is_not(None),
            )
            .order_by(VirtualPrinter.id)
        )
    ).all()
    printers = []
    for r in rows:
        if r.proxy_slot is None or r.serial_secondary is None or r.model not in MODELS:
            continue
        printers.append(
            {
                "printer_id": r.target_printer_id,
                "name": (r.name or "Printer")[:MAX_NAME],
                "printer_type": r.model,
                "access_code": decrypt_secret(settings, r.access_code_enc),
                "primary": proxy_layout.layout(r.proxy_slot, proxy_layout.PRIMARY).as_dict(
                    r.serial
                ),
                "secondary": proxy_layout.layout(r.proxy_slot, proxy_layout.SECONDARY).as_dict(
                    r.serial_secondary
                ),
            }
        )
    if not printers:
        return {"version": 1, "enabled": False}
    installed = await asyncio.to_thread(orcaslicer_plugin.is_installed, settings)
    return {
        "version": 1,
        "enabled": True,
        "proxy_host": PROXY_HOST,
        "plugin": (
            {
                "version": orcaslicer_plugin.PLUGIN_VERSION,
                "dir": orcaslicer_plugin.dir_name(),
            }
            if installed
            else None
        ),
        "ca": CA_NAME,
        "printers": printers,
    }


def _write(settings: Settings, doc: dict) -> None:
    prov = orcaslicer_plugin.provision_dir(settings)
    prov.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        prov.chmod(0o700)
    if doc.get("enabled"):
        ca = certs.ensure_ca(settings.data_dir / "virtual-printer" / "certs")
        _atomic(prov / CA_NAME, ca.read_bytes())
    _atomic(prov / FILE_NAME, json.dumps(doc, indent=2).encode())


async def refresh(db: AsyncSession, settings: Settings, *, install_plugin: bool = True) -> bool:
    """Rewrite the provision file (and kick off the plugin download when sharing is on).
    Returns False on any failure, which is logged and otherwise ignored."""
    try:
        cfg = await get_server_config(db)
        doc = await build(db, settings, cfg)
        await asyncio.to_thread(_write, settings, doc)
        if install_plugin and doc.get("enabled"):
            await orcaslicer_plugin.ensure(settings)
        return True
    except Exception:
        log.warning("could not write the OrcaSlicer provision file", exc_info=True)
        return False
