"""``python -m app.virtual_printer --internal``: the OrcaSlicer proxy printers.

Serves every internal ``VirtualPrinter`` row (one per enabled real printer) as TWO
identities on a stable port block (``proxy_layout``). The Orca container's launcher forwards
loopback addresses to those ports. Nothing here polls: the loop wakes on a ``tdmm:events``
message (printer / setting changes, ``orcaslicer.printers_changed``) and restarts only the
rows that changed; ``printer.status`` / ``printer.delta`` events refresh the filament mirror.
A slow fallback timer only refreshes the status heartbeat (``STATUS_TTL_S``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.crypto import decrypt_secret
from app.models import PrintJob, PrintQueueEntry, VirtualPrinter
from app.models.enums import PrintJobState, VirtualPrinterMode
from app.printers.base import state_key
from app.printers.commands import PRINTING_STATES
from app.services.events import CHANNEL, publish_event
from app.services.printer_events import SPOOLS_CHANGED
from app.services.redis_pool import get_async_redis, get_sync_redis
from app.services.spool_overlay import load_overlay, overlay_state
from app.tasks import base
from app.virtual_printer import device_commands, filament_commands, proxy_layout
from app.virtual_printer.filament import FilamentMirror
from app.virtual_printer.intake import SessionTarget, VpConfig, VpNetwork
from app.virtual_printer.service import VirtualPrinterService, preflight

log = logging.getLogger("virtual_printer.internal")

STATUS_KEY = "tdmm:orcaslicer:proxy"
STATUS_TTL_S = 90
HEARTBEAT_S = 30.0
ACTIVE_KEY = "tdmm:orcaslicer:active"  # == services.orcaslicer_sessions.ACTIVE_KEY
PRINTERS_CHANGED = "orcaslicer.printers_changed"
LIVE_DEBOUNCE_S = 1.0
_STATE_EVENTS = frozenset({"printer.status", "printer.delta", SPOOLS_CHANGED})
_BIND = "0.0.0.0"  # noqa: S104 - reached from the orcaslicer_net container; access-code gated


@dataclass(frozen=True)
class InternalSpec:
    """One internal row. Frozen so ``wanted != running`` detects any change."""

    cfg: VpConfig  # the primary identity
    serial_secondary: str
    slot: int


def load_internal(settings: Settings) -> list[InternalSpec]:
    with base.sync_session() as s:
        rows = s.scalars(
            select(VirtualPrinter)
            .where(
                VirtualPrinter.internal.is_(True),
                VirtualPrinter.enabled.is_(True),
                VirtualPrinter.proxy_slot.is_not(None),
                VirtualPrinter.serial_secondary.is_not(None),
                VirtualPrinter.target_printer_id.is_not(None),
            )
            .order_by(VirtualPrinter.id)
        ).all()
        return [
            InternalSpec(
                cfg=VpConfig(
                    id=r.id,
                    name=r.name,
                    model=r.model,
                    serial=r.serial,
                    access_code=decrypt_secret(settings, r.access_code_enc),
                    mode=VirtualPrinterMode.REVIEW,
                    target_printer_id=r.target_printer_id,
                    created_by_user_id=None,
                    internal=True,
                ),
                serial_secondary=str(r.serial_secondary),
                slot=int(r.proxy_slot),
            )
            for r in rows
            if r.proxy_slot is not None and r.proxy_slot < proxy_layout.MAX_SLOTS
        ]


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def read_session(settings: Settings) -> SessionTarget | None:
    """The active OrcaSlicer session: user, model, revision and file names (None when
    there is none, or it is unreadable)."""
    client = get_sync_redis(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
    try:
        token = client.get(ACTIVE_KEY)
        if token is None:
            return None
        token = token.decode() if isinstance(token, bytes) else token
        raw = client.get(f"tdmm:orcaslicer:session:{token}")
        rec = json.loads(raw) if raw else None
        if not isinstance(rec, dict):
            return None
        files = rec.get("files")
        if files is None and "file_id" in rec:  # legacy single-file record
            files = [{"name": rec.get("file_name")}]
        named = [f for f in files or () if isinstance(f, dict) and isinstance(f.get("name"), str)]
        names = tuple(f["name"] for f in named)
        opened = tuple((i, f["name"]) for f in named if (i := _int(f.get("id"))) is not None)
        return SessionTarget(
            user_id=_int(rec.get("user_id")),
            model_id=_int(rec.get("model_id")),
            revision_id=_int(rec.get("revision_id")),
            names=names,
            files=opened,
        )
    finally:
        client.close()


ORCA_JOB_POLL_S = 5.0
_ACTIVE_JOB_STATES = (PrintJobState.STARTING, PrintJobState.PRINTING, PrintJobState.PAUSED)


def orca_job_running(printer_id: int) -> bool:
    """An app job on this printer that came from an OrcaSlicer review entry is in progress."""
    with base.sync_session() as s:
        return (
            s.scalar(
                select(PrintQueueEntry.id)
                .join(PrintJob, PrintJob.id == PrintQueueEntry.print_job_id)
                .where(
                    PrintQueueEntry.source == "orcaslicer",
                    PrintJob.printer_id == printer_id,
                    PrintJob.state.in_(_ACTIVE_JOB_STATES),
                )
                .limit(1)
            )
            is not None
        )


class InternalService:
    """Both identities of one proxy printer, sharing one filament mirror."""

    _orca_job_at = 0.0

    def __init__(
        self,
        settings: Settings,
        spec: InternalSpec,
        on_change: Callable[[], None],
        make_service: Callable[..., VirtualPrinterService] = VirtualPrinterService,
        layout_fn: Callable[[int, str], proxy_layout.Layout] = proxy_layout.layout,
    ):
        self.spec = spec
        self._settings = settings
        self.mirror = FilamentMirror()
        self._counts: dict[str, int] = {}
        self._live_task: asyncio.Task | None = None
        self._on_change = on_change
        self.services: list[VirtualPrinterService] = []
        for role, serial in (
            (proxy_layout.PRIMARY, spec.cfg.serial),
            (proxy_layout.SECONDARY, spec.serial_secondary),
        ):
            lay = layout_fn(spec.slot, role)
            net = VpNetwork(
                bind=_BIND,
                port_ssdp=0,
                port_mqtt=lay.mqtt,
                port_ftp=lay.ftps,
                pasv_min=lay.pasv_min,
                pasv_max=lay.pasv_max,
                pasv_address=lay.ip,
                port_camera=lay.camera,
            )
            svc = make_service(
                settings,
                _cfg_for(spec.cfg, serial),
                net,
                internal=True,
                mirror=self.mirror,
                on_clients=lambda n, r=role: self._clients(r, n),
                resolve_session=lambda: read_session(settings),
            )
            if (mqtt := getattr(svc, "mqtt", None)) is not None:
                mqtt.on_filament_command = self._filament_command
                mqtt.on_device_command = self._device_command
            self.services.append(svc)

    async def _filament_command(self, pr: dict) -> dict | None:
        pid = self.spec.cfg.target_printer_id
        if pid is None:
            return None
        return await filament_commands.handle(self._settings, pid, pr)

    async def _device_command(self, section: str, body: dict) -> dict | None:
        pid = self.spec.cfg.target_printer_id
        if pid is None:
            return None
        return await device_commands.handle(self._settings, pid, section, body)

    def problems(self) -> list[str]:
        return [p for svc in self.services for p in preflight(svc.net)]

    @property
    def connected(self) -> bool:
        return any(n > 0 for n in self._counts.values())

    def _clients(self, role: str, n: int) -> None:
        was = self.connected
        self._counts[role] = n
        if was != self.connected:
            self._on_change()

    async def start(self) -> None:
        started: list[VirtualPrinterService] = []
        try:
            for svc in self.services:
                await svc.start()
                started.append(svc)
        except BaseException:
            for svc in started:
                await svc.stop()
            raise

    async def stop(self) -> None:
        self._cancel_live_push()
        for svc in self.services:
            with contextlib.suppress(Exception):
                await svc.stop()

    async def refresh(self, state: dict | None) -> bool:
        """Adopt the real printer's state; push to connected sessions only when it changed."""
        flipped = await self._track_orca_job(state)
        filaments = self.mirror.update(state)
        if flipped and not filaments:
            self.mirror.live_changed = True
        if filaments:
            self._cancel_live_push()
            for svc in self.services:
                await svc.mqtt.push_all()
        elif self.mirror.live_changed and self.connected and self._live_task is None:
            self._live_task = asyncio.create_task(self._live_push())
        return filaments

    async def _track_orca_job(self, state: dict | None) -> bool:
        """Is the real printer's running job one sent from OrcaSlicer? True when that changed.

        Only then does the proxy report the real ``gcode_state`` (Pause/Stop enabled in Orca's
        Device tab); otherwise it stays idle so Send is never blocked. Looked up at most every
        ``ORCA_JOB_POLL_S`` and only while the printer is printing.
        """
        spec = getattr(self, "spec", None)
        pid = spec.cfg.target_printer_id if spec is not None else None
        printing = isinstance(state, dict) and state.get("gcode_state") in PRINTING_STATES
        now = time.monotonic()
        if pid is None or not printing:
            found = False
            self._orca_job_at = 0.0
        elif now - self._orca_job_at < ORCA_JOB_POLL_S:
            return False
        else:
            self._orca_job_at = now
            try:
                found = await asyncio.to_thread(orca_job_running, pid)
            except Exception as exc:  # noqa: BLE001
                log.warning("orca job lookup failed: %s", type(exc).__name__)
                found = False
        flipped = found != self.mirror.orca_job
        self.mirror.orca_job = found
        return flipped

    def _cancel_live_push(self) -> None:
        if self._live_task is not None:
            self._live_task.cancel()
            self._live_task = None

    async def _live_push(self) -> None:
        """Debounced re-push of live temps/progress: one push folds a burst of deltas."""
        try:
            await asyncio.sleep(LIVE_DEBOUNCE_S)
            for svc in self.services:
                await svc.mqtt.push_all()
        except asyncio.CancelledError:
            pass
        finally:
            if self._live_task is asyncio.current_task():
                self._live_task = None


def _cfg_for(cfg: VpConfig, serial: str) -> VpConfig:
    return replace(cfg, serial=serial)


@dataclass
class _Runner:
    settings: Settings
    load: Callable[[Settings], list[InternalSpec]]
    make_internal: Callable[..., InternalService]
    running: dict[int, InternalService] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    announce: asyncio.Event = field(default_factory=asyncio.Event)
    _last_connected: dict[int, bool] = field(default_factory=dict)

    async def read_state(self, printer_id: int) -> dict | None:
        r = get_async_redis(self.settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
        try:
            raw = await r.get(state_key(printer_id))
        finally:
            await r.aclose()
        try:
            return json.loads(raw) if raw else None
        except (TypeError, ValueError):
            return None

    def _overlay(self, printer_id: int) -> dict:
        with base.sync_session() as s:
            return load_overlay(s, printer_id)

    async def refresh_state(self, printer_id: int) -> None:
        for svc in list(self.running.values()):
            if svc.spec.cfg.target_printer_id == printer_id:
                with contextlib.suppress(Exception):
                    state = await self.read_state(printer_id)
                    try:  # the spools assigned in the app beat the printer's own data
                        overlay = await asyncio.to_thread(self._overlay, printer_id)
                        state = overlay_state(state, overlay)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("spool overlay unavailable: %s", type(exc).__name__)
                    await svc.refresh(state)

    async def reconcile(self) -> None:
        wanted = {s.cfg.id: s for s in await asyncio.to_thread(self.load, self.settings)}
        for sid in list(self.running):
            if sid not in wanted or self.running[sid].spec != wanted[sid]:
                await self.running.pop(sid).stop()
                self.errors.pop(sid, None)
        for sid, spec in wanted.items():
            if sid in self.running:
                continue
            svc = self.make_internal(self.settings, spec, self.announce.set)
            problems = svc.problems()
            if problems:
                self.errors[sid] = "; ".join(problems)
                log.error("proxy printer %s cannot start: %s", spec.cfg.name, self.errors[sid])
                continue
            try:
                await svc.start()
            except Exception as exc:  # noqa: BLE001
                log.exception("proxy printer %s failed to start", spec.cfg.name)
                self.errors[sid] = f"start failed: {exc}"
                continue
            self.errors.pop(sid, None)
            self.running[sid] = svc
            await self.refresh_state(spec.cfg.target_printer_id or 0)
        self.announce.set()

    def status(self) -> dict[str, Any]:
        printers = {
            str(s.spec.cfg.target_printer_id): {"connected": s.connected, "error": None}
            for s in self.running.values()
        }
        for sid, err in self.errors.items():
            printers[f"vp{sid}"] = {"connected": False, "error": err}
        return {
            "running": True,
            "printers": printers,
            "errors": list(self.errors.values()),
            "ts": datetime.now(UTC).isoformat(),
        }

    async def publish(self, *, event: bool) -> None:
        r = get_async_redis(self.settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
        came_up = False
        try:
            # no previous heartbeat: first start, or it lapsed (Redis restart, long stall)
            came_up = not await r.set(
                STATUS_KEY, json.dumps(self.status()), ex=STATUS_TTL_S, get=True
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("could not publish proxy status: %s", exc)
        finally:
            await r.aclose()
        now = {int(s.spec.cfg.target_printer_id or 0): s.connected for s in self.running.values()}
        if event and now != self._last_connected:
            await publish_event(
                self.settings.redis_url, {"type": PRINTERS_CHANGED, "source": "proxy"}
            )
        self._last_connected = now
        if came_up:  # the api turns sharing on (provision + plugin) when it sees this
            await publish_event(
                self.settings.redis_url,
                {"type": PRINTERS_CHANGED, "source": "proxy", "proxy": "up"},
            )

    async def listen(self, stop: asyncio.Event) -> None:
        """Wake on config events, refresh the mirror on printer events; resubscribe forever."""
        while not stop.is_set():
            r = get_async_redis(self.settings.redis_url)
            ps = r.pubsub()
            try:
                await ps.subscribe(CHANNEL)
                for svc in list(self.running.values()):  # re-read after a (re)connect
                    await self.refresh_state(svc.spec.cfg.target_printer_id or 0)
                async for msg in ps.listen():
                    if msg.get("type") != "message":
                        continue
                    try:
                        ev = json.loads(msg["data"])
                    except (TypeError, ValueError):
                        continue
                    kind = ev.get("type") if isinstance(ev, dict) else None
                    if kind in _STATE_EVENTS and isinstance(ev.get("printer_id"), int):
                        await self.refresh_state(ev["printer_id"])
                    elif kind == PRINTERS_CHANGED and ev.get("source") != "proxy":
                        self.wake.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("proxy event listener failed: %s", type(exc).__name__)
            finally:
                with contextlib.suppress(Exception):
                    await ps.aclose()
                with contextlib.suppress(Exception):
                    await r.aclose()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 2.0)


async def run_internal(
    settings: Settings,
    *,
    load: Callable[[Settings], list[InternalSpec]] = load_internal,
    make_internal: Callable[..., InternalService] = InternalService,
    stop: asyncio.Event | None = None,
    seed: Callable[[], None] | None = None,
    heartbeat_s: float = HEARTBEAT_S,
) -> int:
    if seed:
        await asyncio.to_thread(seed)
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    runner = _Runner(settings, load, make_internal)
    listener = asyncio.create_task(runner.listen(stop))
    try:
        while not stop.is_set():
            try:
                await runner.reconcile()
            except Exception:
                log.exception("could not reconcile the proxy printers")
            await runner.publish(event=True)
            runner.wake.clear()
            runner.announce.clear()
            wake = asyncio.create_task(runner.wake.wait())
            ann = asyncio.create_task(runner.announce.wait())
            stopper = asyncio.create_task(stop.wait())
            try:
                while not stop.is_set() and not runner.wake.is_set():
                    done, _ = await asyncio.wait(
                        {wake, ann, stopper},
                        timeout=heartbeat_s,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if ann in done:  # a connection opened/closed: tell the UI, keep waiting
                        runner.announce.clear()
                        await runner.publish(event=True)
                        ann = asyncio.create_task(runner.announce.wait())
                    elif not done:  # heartbeat: reconcile + republish keeps the status key alive
                        break
            finally:
                for t in (wake, ann, stopper):
                    t.cancel()
    finally:
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await listener
        for svc in list(runner.running.values()):
            await svc.stop()
        with contextlib.suppress(Exception):
            r = get_async_redis(settings.redis_url, socket_timeout=2)
            await r.delete(STATUS_KEY)
            await r.aclose()
    return 0
