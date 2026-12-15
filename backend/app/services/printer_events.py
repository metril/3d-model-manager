"""``printer.state_changed``: the internal wake-up that makes printerd's status
publisher rebuild + publish one printer's status. Anything that changes what a
status shows (state write, camera status, plate clear, spool assignment) calls
``notify``; the SSE endpoint never forwards it."""

from __future__ import annotations

import contextlib
import json

from app.services.events import CHANNEL

STATE_CHANGED = "printer.state_changed"
# A spool was (un)assigned, edited or deleted: the OrcaSlicer proxy re-reads the overlay.
SPOOLS_CHANGED = "printer.spools_changed"


def payload(printer_id: int) -> str:
    return json.dumps({"type": STATE_CHANGED, "printer_id": printer_id})


def notify(r, printer_id: int) -> None:
    """Sync publish; never raises (a missed wake only delays a refresh)."""
    with contextlib.suppress(Exception):
        r.publish(CHANNEL, payload(printer_id))


async def anotify(r, printer_id: int) -> None:
    with contextlib.suppress(Exception):
        await r.publish(CHANNEL, payload(printer_id))


def notify_url(redis_url: str, printer_id: int) -> None:
    from app.services.redis_pool import get_sync_redis

    with contextlib.suppress(Exception):
        notify(get_sync_redis(redis_url), printer_id)


async def anotify_url(redis_url: str, printer_id: int) -> None:
    from app.services.redis_pool import get_async_redis

    with contextlib.suppress(Exception):
        client = get_async_redis(redis_url)
        try:
            await anotify(client, printer_id)
        finally:
            await client.aclose()


def notify_spools_url(redis_url: str, printer_id: int) -> None:
    from app.services.redis_pool import get_sync_redis

    with contextlib.suppress(Exception):
        r = get_sync_redis(redis_url)
        r.publish(CHANNEL, json.dumps({"type": SPOOLS_CHANGED, "printer_id": printer_id}))
        notify(r, printer_id)


async def anotify_spools_url(redis_url: str, printer_id: int) -> None:
    """``printer.spools_changed`` (the status wake-up too): the AMS slots' spools changed."""
    from app.services.redis_pool import get_async_redis

    with contextlib.suppress(Exception):
        client = get_async_redis(redis_url)
        try:
            await client.publish(
                CHANNEL, json.dumps({"type": SPOOLS_CHANGED, "printer_id": printer_id})
            )
            await anotify(client, printer_id)
        finally:
            await client.aclose()
