"""Printerd-death -> offline push, run by the API.

printerd renews each printer's state key as a liveness lease; if printerd dies
the key expires. With Redis ``notify-keyspace-events`` including ``Ex`` that
expiry is an event: the printer's stored status doc is rewritten as offline and
the delta is published so SSE clients (HA) flip immediately. Event-driven; one
API replica wins a short NX lock per expiry.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re

from app.printers.base import state_key, status_doc_key
from app.services.events import CHANNEL
from app.services.printer_stream import comparable, merge_patch_diff

log = logging.getLogger("offline_watcher")
_STATE_RE = re.compile(r"^printer:(\d+):state$")
_BACKOFF_S = 2.0


async def mark_offline(r, printer_id: int) -> bool:
    """Rewrite the stored doc as offline and publish the delta. Returns whether
    a delta went out. No-op if the state key is back (printerd restarted)."""
    if await r.exists(state_key(printer_id)):
        return False
    if not await r.set(f"printer:{printer_id}:offline_lock", "1", nx=True, ex=5):
        return False
    raw = await r.get(status_doc_key(printer_id))
    if not raw:
        return False
    doc = json.loads(raw)
    if doc.get("online") is False:
        return False
    new = {**doc, "online": False}
    await r.set(status_doc_key(printer_id), json.dumps(new))
    await r.publish(
        CHANNEL,
        json.dumps(
            {
                "type": "printer.delta",
                "printer_id": printer_id,
                "patch": merge_patch_diff(comparable(doc), comparable(new)),
            },
            separators=(",", ":"),
        ),
    )
    return True


async def watch(redis_url: str) -> None:
    """Run until cancelled; resubscribes (with backoff) after a Redis blip."""
    import asyncio

    from app.services.redis_pool import get_async_redis

    r = get_async_redis(redis_url)
    try:
        while True:
            ps = r.pubsub()
            try:
                await ps.psubscribe("__keyevent@*__:expired")
                async for msg in ps.listen():
                    if msg.get("type") != "pmessage":
                        continue
                    key = msg["data"].decode() if isinstance(msg["data"], bytes) else msg["data"]
                    m = _STATE_RE.match(key)
                    if m:
                        with contextlib.suppress(Exception):
                            await mark_offline(r, int(m.group(1)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("offline watcher resubscribing: %s", type(exc).__name__)
            finally:
                with contextlib.suppress(Exception):
                    await ps.aclose()
            await asyncio.sleep(_BACKOFF_S)
    finally:
        with contextlib.suppress(Exception):
            await r.aclose()
