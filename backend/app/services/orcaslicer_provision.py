"""Write ``<exchange>/.provision/provision.json`` for the OrcaSlicer launcher.

The file tells the (root) launcher which proxy printers to seed into OrcaSlicer, where the
proxy service listens, which plugin to install and which certificate to pin for each proxy
identity (the plugin then accepts exactly that certificate, see ``orca_provision.py``). The
api owns it; every other consumer of the exchange dir ignores dot-entries. ``refresh`` runs
on startup, printer and setting changes and before each open, and NEVER raises: a failure
must not block opening OrcaSlicer (the launcher then just starts it as before).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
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
FILE_NAME = "provision.json"
MAX_NAME = 64


def pin_name(serial: str) -> str:
    return f"pin-{serial}.pem"


def leaf_pem(settings: Settings, serial: str) -> str | None:
    """The proxy service's certificate for ``serial`` (PEM), or None unless it exists, is
    current, is named after the serial and is signed by our CA. The proxy service creates
    it; we only read it (issuing it here with other addresses would replace it)."""
    certs_dir = settings.data_dir / "virtual-printer" / "certs"
    try:
        leaf = x509.load_pem_x509_certificate((certs_dir / f"{serial}.crt").read_bytes())
        ca = x509.load_pem_x509_certificate((certs_dir / certs.CA_CERT).read_bytes())
        cn = leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        leaf.verify_directly_issued_by(ca)
    except (OSError, ValueError, TypeError, InvalidSignature):  # unreadable or not ours
        return None
    if not (cn and cn[0].value == serial) or leaf.not_valid_after_utc <= datetime.now(UTC):
        return None
    return leaf.public_bytes(serialization.Encoding.PEM).decode("ascii")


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


async def build(
    db: AsyncSession, settings: Settings, cfg: ServerConfig, pins: dict[str, str] | None = None
) -> dict:
    """The provision document. The pinned certificates it names (``{serial: PEM}``) are
    collected into ``pins`` for ``_write``; a printer whose certificates are not there yet is
    left out (it would otherwise be trusted on first use)."""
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
        found = {
            s: await asyncio.to_thread(leaf_pem, settings, s)
            for s in (r.serial, r.serial_secondary)
        }
        if not all(found.values()):
            log.info("proxy printer %s has no certificate yet; not provisioned", r.serial)
            continue
        if pins is not None:
            pins.update({s: pem for s, pem in found.items() if pem})
        printers.append(
            {
                "printer_id": r.target_printer_id,
                "name": (r.name or "Printer")[:MAX_NAME],
                "printer_type": r.model,
                "access_code": decrypt_secret(settings, r.access_code_enc),
                "primary": {
                    **proxy_layout.layout(r.proxy_slot, proxy_layout.PRIMARY).as_dict(r.serial),
                    "pin": pin_name(r.serial),
                },
                "secondary": {
                    **proxy_layout.layout(r.proxy_slot, proxy_layout.SECONDARY).as_dict(
                        r.serial_secondary
                    ),
                    "pin": pin_name(r.serial_secondary),
                },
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
        "printers": printers,
    }


def _write(settings: Settings, doc: dict, pins: dict[str, str]) -> None:
    prov = orcaslicer_plugin.provision_dir(settings)
    prov.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        prov.chmod(0o700)
    want = {pin_name(serial): pem for serial, pem in pins.items()} if doc.get("enabled") else {}
    for name, pem in want.items():
        _atomic(prov / name, pem.encode("ascii"))
    for old in prov.glob("pin-*.pem"):  # certificates of printers that are gone
        if old.name not in want:
            old.unlink(missing_ok=True)
    (prov / "ca.pem").unlink(missing_ok=True)  # written by versions that appended our CA
    _atomic(prov / FILE_NAME, json.dumps(doc, indent=2).encode())


_notify_tasks: set[asyncio.Task] = set()


def _spawn_notify(cfg: ServerConfig) -> None:
    """Push the change to the launcher without delaying the caller."""
    from app.services import orcaslicer_sessions

    t = asyncio.get_running_loop().create_task(orcaslicer_sessions.notify_provision(cfg))
    _notify_tasks.add(t)
    t.add_done_callback(_notify_tasks.discard)


async def refresh(db: AsyncSession, settings: Settings, *, install_plugin: bool = True) -> bool:
    """Rewrite the provision file (and kick off the plugin download when sharing is on).
    Returns False on any failure, which is logged and otherwise ignored."""
    try:
        cfg = await get_server_config(db)
        pins: dict[str, str] = {}
        doc = await build(db, settings, cfg, pins)
        await asyncio.to_thread(_write, settings, doc, pins)
        if install_plugin and doc.get("enabled"):
            await orcaslicer_plugin.ensure(settings)
        _spawn_notify(cfg)
        return True
    except Exception:
        log.warning("could not write the OrcaSlicer provision file", exc_info=True)
        return False
