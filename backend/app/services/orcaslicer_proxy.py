"""Lifecycle of the OrcaSlicer proxy printers: one internal ``VirtualPrinter`` row per enabled
real Bambu printer, created / renamed / re-serialled / disabled / deleted with it.

``sync`` is the single entry point (sync session; async callers use ``db.run_sync``). It is
idempotent and runs on api startup and after every printer change. Rows keep their access
code, serials and port slot for as long as the printer lives, so a rename or a disable/enable
does not disturb OrcaSlicer's saved connection.
"""

from __future__ import annotations

import logging

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings
from app.crypto import encrypt_secret
from app.models import Printer, VirtualPrinter
from app.models.enums import PrinterKind, VirtualPrinterMode
from app.virtual_printer import proxy_layout
from app.virtual_printer.catalog import model_code, new_access_code, new_internal_serials

log = logging.getLogger(__name__)


def _free_slot(rows: list[VirtualPrinter]) -> int | None:
    used = {r.proxy_slot for r in rows if r.proxy_slot is not None}
    return next((n for n in range(proxy_layout.MAX_SLOTS) if n not in used), None)


def sync(session: Session, settings: Settings) -> bool:
    """Reconcile the internal rows with the printers. Returns True when anything changed."""
    # api startup and every printer edit race here; one reconcile at a time.
    session.execute(text("SELECT pg_advisory_xact_lock(7340211)"))
    printers = list(
        session.scalars(
            select(Printer).where(Printer.kind == PrinterKind.BAMBU_LAN).order_by(Printer.id)
        )
    )
    rows = list(session.scalars(select(VirtualPrinter).where(VirtualPrinter.internal.is_(True))))
    by_target = {r.target_printer_id: r for r in rows if r.target_printer_id is not None}
    changed = False
    wanted = {p.id for p in printers if model_code(p.model, p.serial) is not None}
    for row in [r for r in rows if r.target_printer_id not in wanted]:
        session.delete(row)  # first, so a new printer can take the freed port block
        rows.remove(row)
        changed = True
    session.flush()
    for p in printers:
        code = model_code(p.model, p.serial)
        row = by_target.get(p.id)
        if code is None:  # a model the plugin cannot be told about: no proxy for it
            continue
        if row is None:
            slot = _free_slot(rows)
            if slot is None:
                log.warning("orcaslicer proxy: no free port slot for printer %s", p.id)
                continue
            primary, secondary = new_internal_serials(code)
            row = VirtualPrinter(
                name=p.name,
                model=code,
                serial=primary,
                serial_secondary=secondary,
                proxy_slot=slot,
                access_code_enc=encrypt_secret(settings, new_access_code()),
                mode=VirtualPrinterMode.REVIEW,
                target_printer_id=p.id,
                enabled=p.enabled,
                internal=True,
            )
            session.add(row)
            rows.append(row)
            changed = True
            continue
        if row.model != code:  # a new model is a new device to the plugin
            row.model = code
            row.serial, row.serial_secondary = new_internal_serials(code)
            changed = True
        if row.name != p.name:
            row.name = p.name
            changed = True
        if row.enabled != p.enabled:
            row.enabled = p.enabled
            changed = True
    if changed:
        session.commit()
    return changed


async def resync(db: AsyncSession, settings: Settings) -> None:
    """``sync`` + rewrite the provision file, for async callers. Never raises: a proxy
    problem must not fail the printer edit (or the api start) that triggered it."""
    from app.services import orcaslicer_provision

    try:
        await db.run_sync(lambda s: sync(s, settings))
    except Exception:
        await db.rollback()
        log.warning("orcaslicer proxy: could not sync the internal printers", exc_info=True)
    await orcaslicer_provision.refresh(db, settings)


async def watch(settings: Settings) -> None:
    """Api background task: when the proxy service announces itself (it came up, or a printer
    started or changed: its certificates now exist), rewrite the provision file and start the
    plugin download, so the first OrcaSlicer session already has the printers. Turning
    sharing OFF when the proxy goes away stays lazy (next refresh) so a quick proxy restart
    does not flap."""
    import asyncio
    import json

    from app.db import get_sessionmaker
    from app.services.events import CHANNEL
    from app.services.redis_pool import get_async_redis

    while True:
        r = get_async_redis(settings.redis_url)
        ps = r.pubsub()
        try:
            await ps.subscribe(CHANNEL)
            async for msg in ps.listen():
                if msg.get("type") != "message":
                    continue
                try:
                    ev = json.loads(msg["data"])
                except (TypeError, ValueError):
                    continue
                if isinstance(ev, dict) and ev.get("source") == "proxy":
                    from app.services import orcaslicer_provision

                    async with get_sessionmaker()() as db:
                        await orcaslicer_provision.refresh(db, settings)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("orcaslicer proxy watcher failed; retrying", exc_info=True)
        finally:
            try:
                await ps.aclose()
                await r.aclose()
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(2)
