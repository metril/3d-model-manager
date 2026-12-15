"""Single status publisher (runs inside printerd).

Builds each printer's full public status -- printerd's live state plus the DB
overlays (job, queue flags, spools, ...) -- ONCE per change, stores it in
``status_doc_key`` and publishes the RFC 7386 delta on the events channel.
SSE connections only relay: snapshot from the stored doc, then the published
deltas. Event-driven: it blocks on the events pubsub and wakes only for
``printer.state_changed`` / ``print_job.updated``; there is no timer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.models.printing import Printer
from app.printers.bambu import ECHO_HOLD_S
from app.printers.base import state_key, status_doc_key
from app.services import camera_state
from app.services.events import CHANNEL
from app.services.printer_events import STATE_CHANGED
from app.services.printer_status import build_status
from app.services.printer_stream import comparable, merge_patch_diff
from app.services.redis_pool import get_async_redis

log = logging.getLogger("printerd.status")
_WAKE_TYPES = frozenset({STATE_CHANGED, "print_job.updated"})
RESUBSCRIBE_BACKOFF_S = 2.0


PRINTERS_CHANGED = json.dumps({"type": "orcaslicer.printers_changed"})


def _loaded(doc: dict) -> list:
    """What the tray chips show (colour/material/preset per slot), not the volatile rest."""
    return [
        (t.get("slot"), t.get("color"), t.get("material"), t.get("tray_info_idx"))
        for t in doc.get("trays") or []
        if isinstance(t, dict)
    ]


class StatusPublisher:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._last: dict[int, dict] = {}
        self._dirty: set[int] = set()
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._halt = threading.Event()
        self._timers: dict[int, asyncio.TimerHandle] = {}  # one time-based deadline per printer
        self._retrying: set[int] = set()
        self._sessions: async_sessionmaker | None = None
        self.builds = 0  # status builds (DB overlay queries) performed

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        thread = threading.Thread(target=self._supervise, daemon=True, name="status-publisher")
        thread.start()
        # Publish only once started: a concurrent stop() must never see (and
        # join) a not-yet-started thread.
        self._thread = thread
        self._ready.wait(5.0)

    def _supervise(self) -> None:
        """Run ``_main`` and restart it (with backoff) if it ever dies."""
        while not self._halt.is_set():
            try:
                asyncio.run(self._main())
            except Exception as exc:  # noqa: BLE001
                log.error("status publisher crashed: %s; restarting", type(exc).__name__)
            self._ready.set()
            if self._halt.wait(RESUBSCRIBE_BACKOFF_S):
                return

    def stop(self) -> None:
        self._halt.set()
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set)
        thread = self._thread
        if thread is not None and thread.ident is not None:
            thread.join(timeout=3.0)

    # -- internals ------------------------------------------------------
    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._dirty.clear()
        self._timers.clear()
        self._ready.set()
        # Own engine: asyncpg connections are bound to this loop, so the
        # process-wide cached engine (other loops) must not be shared.
        engine = create_async_engine(self.settings.database_url, pool_pre_ping=True)
        self._sessions = async_sessionmaker(engine, expire_on_commit=False)
        r = get_async_redis(self.settings.redis_url)
        drain = asyncio.create_task(self._drain(r))
        try:
            while not self._stop.is_set():
                ps = r.pubsub()
                try:
                    await ps.subscribe(CHANNEL)
                    await self._seed()
                    listen = asyncio.create_task(self._listen(ps))
                    stopper = asyncio.create_task(self._stop.wait())
                    await asyncio.wait({listen, stopper}, return_when=asyncio.FIRST_COMPLETED)
                    listen.cancel()
                    stopper.cancel()
                except Exception as exc:  # noqa: BLE001
                    log.error("status publisher pubsub failed: %s", type(exc).__name__)
                finally:
                    with contextlib.suppress(Exception):
                        await ps.aclose()
                if not self._stop.is_set():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), RESUBSCRIBE_BACKOFF_S)
        finally:
            for h in self._timers.values():
                h.cancel()
            drain.cancel()
            # Let the drain unwind (closing its session) before the engine goes,
            # else its connection is orphaned "idle in transaction" on the server.
            await asyncio.gather(drain, return_exceptions=True)
            with contextlib.suppress(Exception):
                await r.aclose()
            with contextlib.suppress(Exception):
                await engine.dispose()

    async def _listen(self, ps) -> None:
        async for msg in ps.listen():
            if msg.get("type") != "message":
                continue
            try:
                ev = json.loads(msg["data"])
            except (ValueError, TypeError):
                continue
            pid = ev.get("printer_id") if isinstance(ev, dict) else None
            if isinstance(pid, int) and ev.get("type") in _WAKE_TYPES:
                self.mark(pid)

    def mark(self, printer_id: int) -> None:
        self._dirty.add(printer_id)
        if self._wake is not None:
            self._wake.set()

    def notify(self, printer_id: int) -> None:
        """Thread-safe wake (printerd threads)."""
        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self.mark, printer_id)

    async def _seed(self) -> None:
        """Rebuild every printer once per (re)subscribe so stored docs match
        reality after a restart / missed events."""
        async with self._sessions() as db:
            ids = (await db.execute(select(Printer.id))).scalars().all()
        for pid in ids:
            self.mark(pid)

    async def _drain(self, r) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            batch, self._dirty = self._dirty, set()
            for pid in sorted(batch):
                try:
                    await self.refresh(r, pid)
                    self._retrying.discard(pid)
                except Exception as exc:  # noqa: BLE001
                    log.error("status build failed for %s: %s", pid, type(exc).__name__)
                    if pid not in self._retrying:  # one retry, as a one-shot deadline
                        self._retrying.add(pid)
                        asyncio.get_running_loop().call_later(RESUBSCRIBE_BACKOFF_S, self.mark, pid)
                    else:
                        self._retrying.discard(pid)

    async def _arm_deadline(self, r, printer_id: int) -> None:
        """Re-arm the printer's single time-based wake (camera stalled / status
        key or viewer lapse). One-shot, cancelled and replaced on every build."""
        old = self._timers.pop(printer_id, None)
        if old is not None:
            old.cancel()
        delay = await camera_state.anext_deadline_s(r, printer_id)
        if delay is not None:
            self._timers[printer_id] = asyncio.get_running_loop().call_later(
                delay + 0.05, self.mark, printer_id
            )

    async def refresh(self, r, printer_id: int) -> bool:
        """Build once, store, publish the delta when something changed.
        Returns whether a delta was published."""
        raw = await r.get(state_key(printer_id))
        try:
            state = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            state = None
        async with self._sessions() as db:
            printer = await db.get(Printer, printer_id)
            if printer is None:
                self._last.pop(printer_id, None)
                await r.delete(status_doc_key(printer_id))
                return False
            # No redis here: awaiting it inside the session would hold the
            # connection "idle in transaction" across network IO.
            out = await build_status(db, self.settings, printer, state)
        out.camera_state = await camera_state.acamera_state(r, printer_id)
        self.builds += 1
        await self._arm_deadline(r, printer_id)
        doc = out.model_dump(mode="json")
        cmp = comparable(doc)
        last = self._last.get(printer_id)
        if last is None:  # after a restart: diff against what clients last saw
            prev = await r.get(status_doc_key(printer_id))
            with contextlib.suppress(TypeError, ValueError):
                last = comparable(json.loads(prev)) if prev else None
        # Stored before published: a client that subscribed then reads the doc
        # never misses a change (merge patches are idempotent when replayed).
        await r.set(status_doc_key(printer_id), json.dumps(doc))
        self._last[printer_id] = cmp
        if last is None or _loaded(cmp) != _loaded(last):
            # the filaments OrcaSlicer's printer choice shows: tell open pages (best effort)
            with contextlib.suppress(Exception):
                await r.publish(CHANNEL, PRINTERS_CHANGED)
        if last is None:
            # Nothing stored before (first build / fresh Redis): clients holding a
            # bare offline snapshot need the whole status, not a patch.
            await r.publish(
                CHANNEL,
                json.dumps(
                    {
                        "type": "printer.status",
                        "printer_id": printer_id,
                        "status": doc,
                        "echo_hold_s": ECHO_HOLD_S,
                    },
                    separators=(",", ":"),
                ),
            )
            return True
        if cmp == last:
            return False
        await r.publish(
            CHANNEL,
            json.dumps(
                {
                    "type": "printer.delta",
                    "printer_id": printer_id,
                    "patch": merge_patch_diff(last, cmp),
                },
                separators=(",", ":"),
            ),
        )
        return True
