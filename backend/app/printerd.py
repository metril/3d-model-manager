"""printerd: long-lived Bambu MQTT supervisor (SPEC "Architecture"). Holds one
bambulabs_api client session per enabled printer (the lib owns the MQTT
stream + incremental merge); on every report (push, coalesced ~100 ms) writes
the adapter's normalized snapshot into Redis printer:{id}:state and wakes the
status publisher, which builds + publishes the SSE delta once -- no polling; transitions the active
print_jobs row + publishes a coarse print_job.updated SSE event; subscribes
a Redis command channel for pause/resume/stop. NOT a Celery task -- a plain
long-lived, always-on compose service reusing app.tasks.base.sync_session().

The daemon always runs. The ``printer_enabled`` flag (DB-backed ``AppConfig``,
``PUT /settings/app``) is read live, once per ``reconcile()`` tick, in
``enabled_printers()``: off means every running worker tears down within one
``_HOUSEKEEPING_S`` cycle; back on picks every enabled printer up on the next
tick. No process restart is needed."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import signal
import threading
import time
from datetime import UTC, datetime, timedelta

import redis
from sqlalchemy import or_, select

from app.config import Settings, get_settings
from app.logging_config import LevelPoller, configure_logging
from app.models import File, Printer, PrintJob
from app.models.enums import ArchiveResult, PrintJobOrigin, PrintJobState, QueueState
from app.models.library import PrintQueueEntry
from app.printers import commands as cmds
from app.printers import pause_eta
from app.printers.base import (
    CMD_RESULT_TTL_S,
    PrinterAdapter,
    PrinterPublicState,
    cmd_reply_channel,
    cmd_result_key,
    command_channel,
    state_key,
)
from app.printers.camera_supervisor import CameraSupervisor
from app.printers.connection import connection_from_printer
from app.printers.devmode import DevModeTracker, is_verify_failed_reply
from app.printers.ha_bridge import HaBridge
from app.printers.mqtt_relay import MqttRelay
from app.printers.obico_watcher import ObicoSupervisor
from app.printers.registry import build_adapter
from app.services import (
    camera_state,
    file_parts,
    ha_state,
    hms,
    kprofiles,
    layer_timelapse,
    mqtt_debug,
    printer_events,
    spool_inventory,
)
from app.services.app_config import get_app_config_sync
from app.services.energy_price import sample_energy_price
from app.services.events import publish_print_job_event_sync
from app.services.notify import hms_dedup
from app.services.notify.events import emit_bg
from app.services.printer_state import CANCEL_ERROR_CODES, STATE_UNKNOWN_ERROR, data_gap_key
from app.services.printer_stream import fingerprint
from app.services.queue_settings import get_queue_config_sync
from app.services.redis_pool import get_sync_redis
from app.services.server_config import seed_all_sync_safe
from app.services.service_status import PRINTERD_KEY as PRINTERD_HEARTBEAT_KEY
from app.services.status_publisher import StatusPublisher
from app.tasks import base

log = logging.getLogger("printerd")
_TERMINAL = {PrintJobState.FINISHED, PrintJobState.FAILED, PrintJobState.CANCELED}
_LIVE_JOB_STATES = {
    PrintJobState.QUEUED.value,
    PrintJobState.UPLOADING.value,
    PrintJobState.STARTING.value,
}
# Config-reconcile + liveness-heartbeat cadence only (NOT the state path: state
# is written when a report arrives, see PrinterWorker._push_loop).
_HOUSEKEEPING_S = 2.5
# Reports arriving within this window of a write are folded into one more write.
PUSH_COALESCE_S = 0.1
# Redis state key = liveness LEASE: housekeeping renews it for every live worker,
# so expiry means printerd died (not "printer quiet") and the API marks the
# printer offline (services/offline_watcher.py).
STATE_TTL_S = 60
# Q8b: sensor-history sampling cadence (no extra printer polling).
SENSOR_INTERVAL_S = 60.0
# How long a command waits for the printer's MQTT reply (adapters that emit
# replies only). Must stay well under the API's 3 s wait.
REPLY_WAIT_S = 1.5
START_BACKOFF_BASE_S = 5.0  # per-printer start retry: 5s, 10s, ... capped
START_BACKOFF_MAX_S = 300.0
CMD_RECONNECT_BASE_S = 1.0
CMD_RECONNECT_MAX_S = 30.0
# T2: how long ``kprofile_list`` waits for the ``extrusion_cali_get`` table.
KPROFILE_WAIT_S = 5.0
# ...and when it re-sends the request once (firmware sometimes ignores the first).
KPROFILE_RETRY_S = 2.5
# How long a started job's printer must stay IDLE (no end report) before the
# job is failed as interrupted, so one stale report after a reconnect is ignored.
INTERRUPTED_GRACE_S = 30.0
# How long a skip we sent outlives a printer list that does not name it yet.
SKIP_CONFIRM_S = 60.0
INTERRUPTED_ERROR = "print interrupted: the printer went idle without finishing"


def terminal_result(
    state: PrintJobState, print_error: int | None, stop_requested: bool
) -> ArchiveResult:
    """Classify a terminal transition for the archive."""
    if state == PrintJobState.FINISHED:
        return ArchiveResult.COMPLETED
    if stop_requested:
        return ArchiveResult.STOPPED
    if print_error in CANCEL_ERROR_CODES:
        return ArchiveResult.CANCELED
    return ArchiveResult.FAILED


def _refused(reply: dict | None) -> bool:
    return str((reply or {}).get("result", "")).lower() in ("fail", "failed")


def _hms_code(h: dict) -> int:
    try:
        return int(h.get("code") or 0)
    except (TypeError, ValueError):
        return 0


def hms_payload(code: str) -> dict:
    """Notification payload for a 16-hex HMS code, decoded via the HMS catalog."""
    pretty = "_".join(code[i : i + 4] for i in range(0, 16, 4))
    out: dict = {"code": pretty, "raw_code": code}
    entry = hms.decode_hms(int(code[:8], 16), int(code[8:], 16))
    if entry.get("description"):
        out["message"] = entry["description"]
    out["severity"] = entry["severity"]
    out["module"] = entry["module"]
    return out


def _enqueue_archive(print_job_id: int, result: ArchiveResult) -> None:
    from app.tasks.archive import archive_print

    archive_print.apply_async(args=[print_job_id, result.value])


def _read_ids_later(session, file_id: int | None) -> None:
    """A skip names objects by id: a file read before the ids were kept is read
    again, on the worker. Never raises."""
    from app.tasks.slicing import read_plate_parts

    try:
        file = session.get(File, file_id) if file_id is not None else None
        if file is not None and (file.plate_parts_v or 0) < file_parts.PLATE_PARTS_V:
            read_plate_parts.apply_async(args=[file.revision_id])
    except Exception:  # noqa: BLE001 -- the guide page asks for the reading too
        log.warning("printerd: could not queue a reading of plates", exc_info=True)


def _sensor_snapshot(public: PrinterPublicState) -> dict:
    return {
        "ts": datetime.now(UTC).isoformat(),
        "nozzle": public.nozzle_temper,
        "nozzle_target": public.nozzle_target,
        "bed": public.bed_temper,
        "bed_target": public.bed_target,
        "chamber": public.chamber_temper,
        "fan_part": public.fan_part_pct,
        "ams": [
            {"id": u.get("id"), "humidity": u.get("humidity"), "temp": u.get("temp")}
            for u in public.ams_units
            if isinstance(u, dict)
        ],
    }


def _enqueue_sensor_sample(printer_id: int, snapshot: dict) -> None:
    """Runs on a throwaway daemon thread -- a slow/unreachable broker must
    never stall the poll loop or an MQTT callback."""
    try:
        from app.tasks.sensors import record

        record.apply_async(args=[printer_id, snapshot], retry=False)
    except Exception as exc:
        log.error("printerd: sensor enqueue failed: %s", type(exc).__name__)


def _tray_pcts(trays: list[dict]) -> list[int | None]:
    """A ``remain_pct``-by-global-tray positional snapshot --
    ``spool_inventory.record_job_usage``'s ``ams_delta`` fallback indexes
    straight into this list by global tray id (``spool_for_tray`` takes the
    same int), so it must stay positional rather than keyed."""
    if not trays:
        return []
    size = max((t.get("slot") or 0) for t in trays) + 1
    out: list[int | None] = [None] * size
    for t in trays:
        slot = t.get("slot")
        if slot is not None and 0 <= slot < size:
            out[slot] = t.get("remain_pct")
    return out


def _signature(printer: Printer) -> tuple[str, str, str]:
    """The subset of a ``Printer`` row that a running worker's MQTT session
    is actually built from (Round 8 T2) -- ``connection_from_printer``'s
    exact inputs, minus ``kind``/``model``/``options`` (unused by the one
    adapter today) and minus anything cosmetic (``name``). Changing any of
    these three columns invalidates the worker's live session; reconcile()
    diffs this against the signature captured when the worker was started to
    decide whether a restart is warranted -- a rename or model-label edit
    must NOT bounce an otherwise-healthy MQTT connection."""
    return (printer.host, printer.serial, printer.access_code_enc)


class PrinterWorker:
    def __init__(
        self,
        settings: Settings,
        printer_id: int,
        adapter: PrinterAdapter,
        redis_client: redis.Redis,
    ) -> None:
        self.settings = settings
        self.printer_id = printer_id
        self.adapter = adapter
        self.redis = redis_client
        self._tap_until = 0.0
        self._tap_on = False
        self._merged: dict | None = None
        self._stop_requested = False
        self._tray_sig: tuple | None = None
        self._nozzle_seen: float | None = None
        self._prev_gcode: str | None = None
        self._report_prev: str | None = None  # gcode of the report before this one
        self._stale_terminal = False
        # job id -> (gcode_state, subtask_name) the printer showed when we first
        # saw that job in flight; ids that went through PREPARE/RUNNING since.
        self._live_baseline: dict[int, tuple] = {}
        self._live_errors: dict[int, int] = {}
        self._live_hms: dict[int, frozenset] = {}
        self._live_progressed: set[int] = set()
        self._idle_seen = False  # this IDLE spell has already been checked
        self._idle_timer: threading.Timer | None = None
        self.devmode = DevModeTracker()
        self._public: PrinterPublicState | None = None
        self._reply_evt = threading.Event()
        self._write_lock = threading.RLock()  # report + reply threads both write state
        self._report_lock = threading.RLock()  # push thread + startup both handle reports
        self._status_fp: str | None = None
        self._push_evt = threading.Event()
        self._push_stop = threading.Event()
        self._push_thread: threading.Thread | None = None
        self._last_reply: dict | None = None
        # Skips we sent that the printer's list has not shown yet: (job id,
        # object id) -> (when sent, did the printer answer). And, for an answer
        # that comes after the wait for it, sequence_id -> (job id, object ids).
        self._skips_sent: dict[tuple[int, int], tuple[float, bool]] = {}
        self._skip_answers: dict[str, tuple[int, list[int]]] = {}
        self._kp_evt = threading.Event()
        self._kp_results: dict[str, dict] = {}
        self._mark_data_gap()  # startup: nothing is known until the first report
        adapter.set_reply_handler(self.handle_reply)
        adapter.set_raw_tap(self.handle_raw)

        self._hms_seen: set[str] | None = None
        self._dev_mode_prev: bool | None = None

        self._pause_job_id: int | None = None
        self._pause_points: list[dict] = []
        self._pause_loaded_at = -1e9
        self._heads_up_min = pause_eta.DEFAULT_HEADS_UP_MIN
        self._heads_up_at = -1e9
        self._layer_job_id: int | None = None
        self._layer_on = False
        self._layer_loaded_at = -1e9
        self._layer_hold_at = -1e9
        self._sensor_next = 0.0
        self._sensor_last_report: str | None = None
        self._sensor_thread: threading.Thread | None = None

    def sensor_tick(self, now: float | None = None) -> bool:
        """Q8b: at most once per ``SENSOR_INTERVAL_S``, hand the in-memory
        snapshot to a Celery task (no DB here). Skips when the printer never
        reported or ``last_report_at`` hasn't advanced (offline/stale).
        Returns True when a sample was dispatched."""
        now = time.monotonic() if now is None else now
        if now < self._sensor_next:
            return False
        if self._sensor_thread is not None and self._sensor_thread.is_alive():
            return False  # previous enqueue still stuck (hung broker): don't pile up
        self._sensor_next = now + SENSOR_INTERVAL_S
        public = self._public
        if public is None or not public.last_report_at:
            return False
        if public.last_report_at == self._sensor_last_report:
            return False
        self._sensor_last_report = public.last_report_at
        t = threading.Thread(
            target=_enqueue_sensor_sample,
            args=(self.printer_id, _sensor_snapshot(public)),
            daemon=True,
            name=f"sensor-{self.printer_id}",
        )
        t.start()
        self._sensor_thread = t
        return True

    def start_push(self) -> None:
        """Wire the adapter's arrival signal to the coalescing write thread.
        Event-driven: the thread sleeps on an Event the MQTT callback sets."""
        self.adapter.set_push_signal(self._push_evt.set)
        t = threading.Thread(target=self._push_loop, daemon=True, name=f"push-{self.printer_id}")
        t.start()
        self._push_thread = t

    def stop_push(self) -> None:
        self._push_stop.set()
        self._cancel_idle_timer()
        self._push_evt.set()
        t = self._push_thread
        if t is not None and t.ident is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _push_loop(self) -> None:
        while True:
            self._push_evt.wait()
            if self._push_stop.is_set():
                return
            self._push_evt.clear()
            try:
                self.adapter.request_full_status()  # local read -> handle_report
            except Exception as exc:  # noqa: BLE001 -- type only: text could echo the access code
                log.error("printerd: state write failed: %s", type(exc).__name__)
            # Fold a burst of reports into one more write instead of one each.
            if self._push_stop.wait(PUSH_COALESCE_S):
                return

    def is_running(self) -> bool:
        return (self._merged or {}).get("gcode_state") == "RUNNING"

    def _mark_data_gap(self) -> None:
        """Publish 'no data right now' (epoch seconds) so the dispatcher can tell
        whether a job's start was watched without interruption."""
        with contextlib.suppress(Exception):
            self.redis.set(data_gap_key(self.printer_id), repr(time.time()), ex=86400)

    def _write_public(self, public: PrinterPublicState) -> None:
        with self._write_lock:
            self._write_public_locked(public)

    def _write_public_locked(self, public: PrinterPublicState) -> None:
        public.dev_mode = self.devmode.state
        public.dev_mode_reason = self.devmode.reason
        if not public.connected or public.gcode_state is None:
            self._mark_data_gap()
        self._pause_tick(public)
        self._layer_tick(public)
        self._notify_changes(public)
        self._public = public
        state = dataclasses.asdict(public)
        self.redis.set(state_key(self.printer_id), json.dumps(state), ex=STATE_TTL_S)
        try:
            fp = fingerprint(state)
        except Exception:  # noqa: BLE001 -- unfingerprintable: publish anyway
            fp = None
        if fp is None or fp != self._status_fp:
            self._status_fp = fp
            printer_events.notify(self.redis, self.printer_id)

    def _layer_tick(self, public: PrinterPublicState) -> None:
        """Layer timelapse: while a layer-timelapse printer is RUNNING, keep a
        camera viewer registered and capture one frame per new layer. Never
        raises."""
        try:
            now = time.monotonic()
            if public.gcode_state != "RUNNING":
                if self._layer_hold_at > -1e9:
                    layer_timelapse.release_camera(self.redis, self.printer_id)
                    self._layer_hold_at = -1e9
                self._layer_job_id = None
                self._layer_loaded_at = -1e9
                return
            if self._layer_job_id is None and now - self._layer_loaded_at > 2:
                self._layer_loaded_at = now
                with base.sync_session() as s:
                    job = self._active_job(s)
                    if job is not None:
                        # Decided once per job; a toggle applies to the next job.
                        printer = s.get(Printer, self.printer_id)
                        self._layer_on = layer_timelapse.enabled(
                            printer.options if printer else None
                        )
                        self._layer_job_id = job.id
            if not self._layer_on or self._layer_job_id is None:
                return
            if now - self._layer_hold_at > 3:
                self._layer_hold_at = now
                layer_timelapse.hold_camera(self.redis, self.printer_id)
            layer_timelapse.capture(
                self.redis, self.settings, self.printer_id, self._layer_job_id, public.layer_num
            )
        except Exception as exc:
            log.warning("printerd: layer tick failed: %s", type(exc).__name__)

    def _pause_tick(self, public: PrinterPublicState) -> None:
        """Expose ``next_pause`` and send the one-shot heads-up when the next
        slicer-inserted pause is within the configured lead. Never raises."""
        try:
            now = time.monotonic()
            if public.gcode_state != "RUNNING":
                self._pause_points = []
                self._pause_loaded_at = -1e9
                public.next_pause = None
                return
            if now - self._pause_loaded_at > 10:
                self._pause_loaded_at = now
                self._pause_job_id, self._pause_points = pause_eta.load_points(
                    self.redis, self.printer_id
                )
            nxt = pause_eta.next_pause(public, self._pause_points)
            public.next_pause = nxt
            if nxt is None or nxt["eta_s"] is None or self._pause_job_id is None:
                return
            if nxt["eta_s"] > pause_eta.MAX_HEADS_UP_MIN * 60:
                return
            if now - self._heads_up_at > 30:
                self._heads_up_at = now
                with base.sync_session() as s:
                    self._heads_up_min = pause_eta.heads_up_minutes(
                        get_queue_config_sync(s).pause_heads_up_min
                    )
            if nxt["eta_s"] > self._heads_up_min * 60:
                return
            if pause_eta.claim_warning(
                self.redis, self.printer_id, self._pause_job_id, nxt["layer"]
            ):
                emit_bg(
                    "pause_upcoming",
                    self.printer_id,
                    {
                        "job_id": self._pause_job_id,
                        "subtask_name": public.subtask_name,
                        "minutes": max(1, round(nxt["eta_s"] / 60)),
                        "layer": nxt["layer"],
                    },
                )
        except Exception as exc:
            log.warning("printerd: pause tick failed: %s", type(exc).__name__)

    def _notify_changes(self, public: PrinterPublicState) -> None:
        """Q6: dev mode flipped off, and HMS codes not in the previous report
        (the first report only seeds the baseline). Never raises."""
        try:
            if self._dev_mode_prev is True and public.dev_mode is False:
                emit_bg("dev_mode_off", self.printer_id, {"reason": public.dev_mode_reason})
            if public.dev_mode is not None:
                self._dev_mode_prev = public.dev_mode
            codes = {
                f"{int(e['attr']):08X}{int(e['code']):08X}"
                for e in public.hms or []
                if isinstance(e, dict) and "attr" in e and "code" in e
            }
            seen = self._hms_seen
            self._hms_seen = codes
            if seen is None:
                return
            for code in sorted(seen - codes):
                hms_dedup.mark_cleared(self.redis, self.printer_id, code)
            fresh = sorted(codes - seen)
            if fresh:
                with base.sync_session() as s:
                    cfg = hms_dedup.get_settings_sync(s)
                for code in fresh:
                    if hms_dedup.should_notify(self.redis, self.printer_id, code, cfg):
                        emit_bg("hms_error", self.printer_id, hms_payload(code))
        except Exception as exc:
            log.warning("printerd: notify diff failed: %s", type(exc).__name__)

    def _tap_wanted(self) -> bool:
        """Is an admin debug-feed viewer open? (flag key, cached ~1s)"""
        now = time.monotonic()
        if now >= self._tap_until:
            self._tap_until = now + 1.0
            try:
                self._tap_on = mqtt_debug.has_viewer_sync(self.redis, self.printer_id)
            except Exception:  # noqa: BLE001
                self._tap_on = False
        return self._tap_on

    def handle_raw(self, topic: str, payload: bytes) -> None:
        """Raw MQTT message (adapter's MQTT thread) -> admin debug feed, only
        while a viewer is open."""
        if not self._tap_wanted():
            return
        with contextlib.suppress(Exception):
            mqtt_debug.emit_sync(
                self.redis, self.printer_id, mqtt_debug.build_entry("in", topic, payload)
            )

    def _echo_command(self, command: str, args: dict, result: dict) -> None:
        if not self._tap_wanted():
            return
        with contextlib.suppress(Exception):
            mqtt_debug.emit_sync(
                self.redis,
                self.printer_id,
                mqtt_debug.build_entry(
                    "cmd", command, {"command": command, "args": args, "result": result}
                ),
            )

    def handle_reply(self, reply: dict) -> None:
        """A printer command reply (adapter's MQTT thread): feeds lazy
        Developer-Mode detection and wakes a command waiting on it."""
        if reply.get("command") == "extrusion_cali_get":
            self._on_kprofile_table(reply)
            return
        self.devmode.on_reply(reply, time.monotonic())
        if reply.get("command") == "skip_objects" and (
            late := self._skip_answers.pop(str(reply.get("sequence_id")), None)
        ):
            if _refused(reply):
                self._take_back_skip(*late)
            else:
                self._skip_answered(*late)
        self._last_reply = reply
        self._reply_evt.set()
        if self._public is not None:
            with contextlib.suppress(Exception):
                self._write_public(self._public)

    def handle_report(self, report: dict) -> None:
        with self._report_lock:
            self._handle_report(report)

    def _handle_report(self, report: dict) -> None:
        self._merged = self.adapter.merge_report(self._merged, report)
        probe = self.devmode.on_report(self._merged, time.monotonic())
        if probe is not None:
            try:
                self.adapter.send_devmode_probe(probe.slot, probe.seq)
            except Exception as exc:  # NotImplementedError / publish failure: stay unknown
                log.warning("printerd: dev-mode probe not sent: %s", type(exc).__name__)
        public = self.adapter.public_state(self._merged)
        # The printer still reports the SAME terminal state as before: while a
        # new job is STARTING that is the previous print's leftover, not its end.
        self._stale_terminal = (
            public.gcode_state in ("FINISH", "FAILED") and public.gcode_state == self._prev_gcode
        )
        prev_gcode = self._prev_gcode
        self._report_prev = prev_gcode
        self._prev_gcode = public.gcode_state
        self._track_failed_at(public.gcode_state, prev_gcode)
        # DB-side effects first, then ONE state write: the status publisher then
        # builds with the fresh DB overlay (paused_at, spools) in the same delta.
        # The printer's skip list, only from a message that carried it. Before
        # the transition, so a run that ends here already has it; after, for a
        # run this very report starts.
        listed = report.get("s_obj")
        try:
            kept = listed is not None and self._keep_printer_skips(public, listed)
            self._transition_active_job(public)
            if listed is not None and not kept:
                self._keep_printer_skips(public, listed)
            self._watch_interrupted(public)
            self._auto_assign_on_tray_change(public)
            self._persist_nozzle(public)
            self._reapply_on_idle(public)
        finally:
            self._write_public(public)

    def _track_failed_at(self, gcode: str | None, prev: str | None) -> None:
        """Stamp ``printers.failed_at`` when the printer enters FAILED and clear
        it when it leaves, so the dispatcher can tell whether a person confirmed
        the plate (``plate_cleared_at``) since. On the first report after a
        restart an existing stamp is kept (a prior acknowledgement survives)."""
        if gcode == prev and prev is not None:
            return
        # A new RUNNING print supersedes an unacknowledged failure.
        if gcode != "FAILED" and prev != "FAILED" and gcode != "RUNNING":
            return
        try:
            with base.sync_session() as session:
                printer = session.get(Printer, self.printer_id)
                if printer is None:
                    return
                if gcode == "FAILED":
                    if prev is not None or printer.failed_at is None:
                        printer.failed_at = datetime.now(UTC)
                elif printer.failed_at is not None:
                    acked = (
                        printer.plate_cleared_at is not None
                        and printer.plate_cleared_at >= printer.failed_at
                    )
                    # A failure stays held after leaving FAILED until a person
                    # acknowledges it; a new RUNNING print clears it.
                    if gcode == "RUNNING" or acked:
                        printer.failed_at = None
                session.commit()
        except Exception:
            log.exception("printerd: failed_at update failed for printer %s", self.printer_id)

    def _persist_nozzle(self, public: PrinterPublicState) -> None:
        """Remember the last-seen nozzle on the printer row (so the Profiles
        scope still has one while the printer is offline); DB only on change."""
        nozzle = public.nozzle_mm
        if not nozzle or nozzle <= 0 or nozzle == self._nozzle_seen:
            return
        try:
            with base.sync_session() as session:
                printer = session.get(Printer, self.printer_id)
                if printer is not None and printer.nozzle_mm != nozzle:
                    printer.nozzle_mm = nozzle
                    session.commit()
            self._nozzle_seen = nozzle
        except Exception:
            self._nozzle_seen = nozzle  # don't retry (and log) on every report
            log.exception("printerd: nozzle persist failed for printer %s", self.printer_id)

    def _auto_assign_on_tray_change(self, public: PrinterPublicState) -> None:
        """RFID auto-assign (P5 spool tray plan): only hits the DB when the
        tray signature (global slot, RFID uuid, material) actually changed
        since the last report -- a printer polled every few seconds would
        otherwise open a session on every tick for nothing."""
        sig = tuple((t.get("slot"), t.get("tray_uuid"), t.get("tray_type")) for t in public.trays)
        if sig == self._tray_sig:
            return
        self._tray_sig = sig
        # spool_inventory.auto_assign_from_trays takes the adapter's tray
        # dicts as-is -- its "slot" key is already the GLOBAL tray id.
        changed = False
        try:
            with base.sync_session() as session:
                changed = spool_inventory.auto_assign_from_trays(
                    session, self.printer_id, public.trays
                )
            if changed:
                printer_events.notify_spools_url(self.settings.redis_url, self.printer_id)
        except Exception:
            log.exception("printerd: RFID auto-assign failed for printer %s", self.printer_id)

    # -- T2 K-profiles ---------------------------------------------------
    def _on_kprofile_table(self, reply: dict) -> None:
        """An ``extrusion_cali_get`` table (solicited or broadcast): cache it
        per nozzle and wake a waiting ``kprofile_list``."""
        nozzle = kprofiles.norm_nozzle(reply.get("nozzle_diameter"))
        if nozzle is None:
            return
        profiles = kprofiles.parse_kprofiles(reply.get("filaments"), nozzle)
        with contextlib.suppress(Exception):
            self._kp_results[nozzle] = kprofiles.store_cache(
                self.redis, self.printer_id, nozzle, profiles
            )
        self._kp_evt.set()

    def _finish_kprofile_list(self, clean: dict) -> dict:
        nozzle = clean["nozzle_diameter"]
        start = time.monotonic()
        deadline = start + KPROFILE_WAIT_S
        resent = False
        while nozzle not in self._kp_results:
            if not resent and time.monotonic() - start >= KPROFILE_RETRY_S:
                resent = True
                with contextlib.suppress(Exception):
                    self.adapter.kprofile_list(nozzle, clean.get("extruder_id"))
            left = deadline - time.monotonic()
            if left <= 0:
                return {
                    "ok": False,
                    "code": "timeout",
                    "message": "the printer did not answer the K-profile request",
                }
            self._kp_evt.wait(min(left, 0.25))
            self._kp_evt.clear()
        return {"ok": True, "payload": self._kp_results[nozzle]}

    def _kprofile_post(self, command: str, clean: dict, reply: dict | None = None) -> dict | None:
        """After a K-profile write: surface a printer-side rejection, drop the
        stale table cache, and hand the (minted) ``setting_id`` back."""
        if command == "kprofile_select":
            ams, tray = clean["ams_id"], clean["tray_id"]
            with contextlib.suppress(Exception):
                if clean["cali_idx"] < 0:  # deliberate default K: the fixer must leave it
                    self.redis.set(
                        kprofiles.default_key(self.printer_id, ams, tray),
                        "1",
                        ex=kprofiles.DEFAULT_CHOSEN_TTL_S,
                    )
                else:
                    self.redis.delete(kprofiles.default_key(self.printer_id, ams, tray))
            return None
        if command not in ("kprofile_set", "kprofile_delete"):
            return None
        reply = reply or {}
        if reply.get("result") == "fail":
            return {
                "ok": False,
                "code": "error",
                "message": str(reply.get("reason") or "the printer rejected the K-profile"),
            }
        with contextlib.suppress(Exception):
            kprofiles.invalidate_cache(self.redis, self.printer_id, clean["nozzle_diameter"])
        if command == "kprofile_set":
            return {"ok": True, "payload": {"setting_id": clean["setting_id"]}}
        return None

    def _reapply(self, state: dict, *, debounce: bool) -> list[dict]:
        def send(ams_id: int, tray_id: int, cali_idx: int, filament_id: str, nozzle: str) -> None:
            self.adapter.kprofile_select(ams_id, tray_id, cali_idx, filament_id, nozzle)

        try:
            with base.sync_session() as session:
                return kprofiles.reapply_lost_kprofiles(
                    session,
                    self.printer_id,
                    state,
                    redis_client=self.redis,
                    send=send,
                    debounce=debounce,
                )
        except Exception as e:  # noqa: BLE001 -- type only
            log.warning("printerd: K-profile reapply failed: %s", type(e).__name__)
            return []

    def _reapply_on_idle(self, public: PrinterPublicState) -> None:
        """Drift fixer: on an idle push, re-select a stored K-profile on any
        tray whose selection the printer lost (cheap pre-check, no DB)."""
        if public.gcode_state not in kprofiles.IDLE_STATES:
            return
        trays = kprofiles.candidate_trays(self.redis, self.printer_id, public.trays)
        if not trays:  # nothing lost, or negatively cached: no DB work
            return
        self._reapply({"trays": trays, "nozzle_mm": public.nozzle_mm}, debounce=True)

    def _reapply_command(self) -> dict:
        """Internal ``kprofile_reapply`` (not in DISPATCH, so never reachable
        from the API): run the fixer now, before a queued job is sent."""
        public = self._public
        if public is None or public.gcode_state not in kprofiles.IDLE_STATES:
            return {"ok": True, "payload": {"reapplied": []}}
        done = self._reapply({"trays": public.trays, "nozzle_mm": public.nozzle_mm}, debounce=True)
        return {"ok": True, "payload": {"reapplied": done}}

    def _active_job(self, session) -> PrintJob | None:
        return (
            session.execute(
                select(PrintJob)
                .where(
                    PrintJob.printer_id == self.printer_id,
                    PrintJob.state.notin_([s.value for s in _TERMINAL]),
                )
                .order_by(PrintJob.id.desc())
            )
            .scalars()
            .first()
        )

    def _keep_skipped(self, object_ids: list[int], answer_due: str | None = None) -> None:
        """A skip we sent and the printer did not refuse: it counts on the
        running print until the printer's own list says otherwise.
        ``answer_due`` is the sequence_id of an answer still to come; a skip
        never answered nor listed is taken back when the print ends."""
        try:
            with self._report_lock, base.sync_session() as session:
                job = self._started_job(session) or self._active_job(session)
                if job is None:
                    return
                new = set(object_ids) - set(job.skipped_objects or ())
                now = time.monotonic()
                answered = answer_due is None
                self._skips_sent.update({(job.id, i): (now, answered) for i in new})
                if answer_due is not None:
                    self._skip_answers[answer_due] = (job.id, sorted(new))
                self._store_skipped(session, job, set(job.skipped_objects or ()) | new)
        except Exception:  # noqa: BLE001 -- the printer has skipped them either way
            log.exception("printerd: keeping skipped objects failed for %s", self.printer_id)

    def _skip_answered(self, job_id: int, object_ids: list[int]) -> None:
        with self._report_lock:
            for i in object_ids:
                if entry := self._skips_sent.get((job_id, i)):
                    self._skips_sent[job_id, i] = (entry[0], True)

    def _drop_unanswered_skips(self, job: PrintJob) -> None:
        """The print ended: what the printer neither answered nor listed was
        never more than our word for it."""
        keys = [k for k in self._skips_sent if k[0] == job.id]
        gone = {k[1] for k in keys if not self._skips_sent.pop(k)[1]}
        if gone:
            job.skipped_objects = sorted(set(job.skipped_objects or ()) - gone) or None

    def _take_back_skip(self, job_id: int, object_ids: list[int]) -> None:
        """The printer refused a skip after we stopped waiting for its answer.
        What its list has shown meanwhile stays."""
        try:
            with self._report_lock, base.sync_session() as session:
                job = session.get(PrintJob, job_id)
                gone = {i for i in object_ids if self._skips_sent.pop((job_id, i), None)}
                if job is not None:
                    self._store_skipped(session, job, set(job.skipped_objects or ()) - gone)
        except Exception:  # noqa: BLE001 -- the next list from the printer corrects it
            log.exception("printerd: taking back a skip failed for %s", self.printer_id)

    def _keep_printer_skips(self, public: PrinterPublicState, listed: list[int]) -> bool:
        """The printer's ``s_obj`` list, put on the run it is printing. It is
        the truth while the print is live, except for a skip we sent moments
        ago; once the print ended it only adds. True when there was a run."""
        gcode = public.gcode_state
        live = gcode in cmds.PRINTING_STATES
        if not live and gcode not in ("FINISH", "FAILED"):
            return False  # preparing or idle: not a list of a running print
        try:
            with base.sync_session() as session:
                job = self._started_job(session)
                if job is None:
                    return False
                names = (job.subtask_name, public.subtask_name)
                if all(names) and names[0] != names[1]:
                    return True  # another print's list
                ids = set(listed)
                if live:
                    now = time.monotonic()
                    for key, (sent, _answered) in list(self._skips_sent.items()):
                        if key[0] != job.id:
                            continue
                        if key[1] in ids or now - sent > SKIP_CONFIRM_S:
                            del self._skips_sent[key]
                        else:
                            ids.add(key[1])
                else:
                    ids |= set(job.skipped_objects or ())
                self._store_skipped(session, job, ids)
                return True
        except Exception:  # noqa: BLE001 -- must not stop the report's transition
            log.exception("printerd: reading skipped objects failed for %s", self.printer_id)
            return False

    def _store_skipped(self, session, job: PrintJob, ids: set[int]) -> None:
        if ids == set(job.skipped_objects or ()):
            return
        job.skipped_objects = sorted(ids) or None
        session.commit()
        _read_ids_later(session, job.file_id)
        publish_print_job_event_sync(
            self.settings.redis_url,
            print_job_id=job.id,
            printer_id=self.printer_id,
            state=job.state.value,
        )

    def _error_baseline(self, job, public: PrinterPublicState) -> int:
        """The printer's ``print_error`` when this job was sent (persisted, so it
        survives a printerd restart); first-seen value for legacy rows."""
        if job.print_error_at_send is not None:
            return int(job.print_error_at_send)
        return self._live_errors.setdefault(job.id, int(public.print_error or 0))

    def _stale_for_live_job(self, job, public: PrinterPublicState, new_state) -> bool:
        """True when a terminal printer state belongs to the PREVIOUS print: the
        job is still queued/uploading/starting (never started) and the printer
        shows the same state it did when we first saw the job, without having
        gone through PREPARE/RUNNING for it."""
        if job.started_at is not None or job.state not in _LIVE_JOB_STATES:
            self._live_baseline.pop(job.id, None)
            self._live_hms.pop(job.id, None)
            self._live_progressed.discard(job.id)
            return False
        # The IDLE signature ignores subtask_name (it changes on its own).
        sig = (public.gcode_state, None if public.gcode_state == "IDLE" else public.subtask_name)
        # Only fault-level HMS codes (>= 0x4000) count, like hms.decode_state.
        hms_now = frozenset(
            (h.get("attr"), h.get("code")) for h in (public.hms or []) if _hms_code(h) >= 0x4000
        )
        baseline = self._live_baseline.setdefault(job.id, sig)
        base_hms = self._live_hms.setdefault(job.id, hms_now)
        base_err = self._error_baseline(job, public)
        if new_state in (PrintJobState.STARTING, PrintJobState.PRINTING, PrintJobState.PAUSED):
            self._live_progressed.add(job.id)
            return False
        if new_state not in (PrintJobState.FINISHED, PrintJobState.FAILED):
            return False
        # An instant rejection: a NEW print_error / HMS entry that wasn't there
        # when the job was sent is a real failure even without PREPARE/RUNNING.
        err = int(public.print_error or 0)
        if (err != 0 and err != base_err) or (hms_now - base_hms):
            return False
        if self._stale_terminal and job.state == PrintJobState.STARTING.value:
            return True
        return job.id not in self._live_progressed and sig == baseline

    def _effective_state(self, job, public: PrinterPublicState, new_state):
        """A ``print_error`` equal to the one the printer held when this job was
        sent is a leftover of a previous print for the job's whole life: judge
        the job by gcode_state alone. A different non-zero error is real.

        Exception: a job the printer was preparing/running that drops to IDLE
        has ended even though only the stale code remains -- never let it sit
        in PRINTING/STARTING (and let the next item print onto the plate)."""
        base_err = self._error_baseline(job, public)  # seeds a legacy row at zero too
        err = int(public.print_error or 0)
        if not err or err != base_err:
            return new_state
        masked = self.adapter.job_state(dataclasses.replace(public, print_error=0))
        if (
            masked is None
            and public.gcode_state == "IDLE"
            and self._report_prev in ("PREPARE", "RUNNING", "PAUSE")
            and (job.started_at is not None or job.state == PrintJobState.STARTING.value)
        ):
            return PrintJobState.FAILED
        return masked

    def _adopt_unknown_timeout_job(
        self, session, public: PrinterPublicState, terminal: PrintJobState | None = None
    ) -> bool:
        """A print shows up for a job reconcile failed as "state unknown" (the
        link dropped across the start timeout): re-attach the job instead of
        recording an unrelated EXTERNAL one. Needs a matching subtask_name.
        ``terminal``: the link only came back after the print ended -- record
        the result and archive it; the printer stays held for a person."""
        if not public.subtask_name:
            return False
        job = (
            session.execute(
                select(PrintJob)
                .where(
                    PrintJob.printer_id == self.printer_id,
                    PrintJob.state == PrintJobState.FAILED.value,
                    PrintJob.started_at.is_(None),
                    PrintJob.printer_error == STATE_UNKNOWN_ERROR,
                    PrintJob.subtask_name == public.subtask_name,
                    PrintJob.finished_at > datetime.now(UTC) - timedelta(hours=6),
                )
                .order_by(PrintJob.id.desc())
            )
            .scalars()
            .first()
        )
        if job is None:
            return False
        now = datetime.now(UTC)
        result: ArchiveResult | None = None
        new_state = PrintJobState.PRINTING
        job.printer_error = None
        job.raw_status = self._merged
        job.started_at = now
        if terminal is None:
            job.finished_at = None
            job.tray_snapshot = {"start": _tray_pcts(public.trays)}
        else:
            stale = int(public.print_error or 0) == self._error_baseline(job, public)
            result = terminal_result(terminal, 0 if stale else public.print_error, False)
            new_state = (
                PrintJobState.CANCELED
                if result in (ArchiveResult.CANCELED, ArchiveResult.STOPPED)
                else terminal
            )
            job.finished_at = now
            if new_state != PrintJobState.FINISHED and public.print_error and not stale:
                job.printer_error = str(public.print_error)
            job.tray_snapshot = {"end": _tray_pcts(public.trays)}
        job.state = new_state.value
        for entry in session.scalars(
            select(PrintQueueEntry).where(
                PrintQueueEntry.print_job_id == job.id,
                PrintQueueEntry.state == QueueState.FAILED,
            )
        ).all():
            entry.state = QueueState.DISPATCHED
            entry.last_error = None
        printer_row = session.get(Printer, self.printer_id)
        if printer_row is not None:
            # Running: the plate is in use. Ended unseen: keep the hold (failed_at
            # from the timeout) and ask for a plate clear.
            printer_row.awaiting_plate_clear = terminal is not None
        job_id = job.id
        session.commit()
        publish_print_job_event_sync(
            self.settings.redis_url,
            print_job_id=job_id,
            printer_id=self.printer_id,
            state=new_state.value,
        )
        if result is not None:
            try:
                _enqueue_archive(job_id, result)
            except Exception as exc:
                log.error("printerd: archive enqueue failed: %s", type(exc).__name__)
        return True

    def _started_job(self, session) -> PrintJob | None:
        """The live job that really started printing (never one still waiting)."""
        return (
            session.execute(
                select(PrintJob)
                .where(
                    PrintJob.printer_id == self.printer_id,
                    PrintJob.state.notin_([s.value for s in _TERMINAL]),
                    or_(
                        PrintJob.started_at.is_not(None),
                        PrintJob.state.in_(
                            [PrintJobState.PRINTING.value, PrintJobState.PAUSED.value]
                        ),
                    ),
                )
                .order_by(PrintJob.id.desc())
            )
            .scalars()
            .first()
        )

    def _cancel_idle_timer(self) -> None:
        timer, self._idle_timer = self._idle_timer, None
        if timer is not None:
            timer.cancel()

    def _watch_interrupted(self, public: PrinterPublicState) -> None:
        """A power cycle brings the printer back IDLE with no end report. Arm a
        one-shot deadline on entering IDLE; any other state disarms it."""
        if public.gcode_state != "IDLE" or not public.connected:
            self._idle_seen = False
            self._cancel_idle_timer()
            return
        if self._idle_seen:
            return
        with base.sync_session() as session:
            started = self._started_job(session) is not None
        self._idle_seen = True
        if started:
            self._idle_timer = threading.Timer(INTERRUPTED_GRACE_S, self._end_interrupted)
            self._idle_timer.daemon = True
            self._idle_timer.start()

    def _end_interrupted(self) -> None:
        try:
            with self._report_lock:
                public = self._public
                if (
                    self._push_stop.is_set()
                    or public is None
                    or not public.connected
                    or public.gcode_state != "IDLE"
                ):
                    return
                self._idle_timer = None
                self._transition_active_job(public, interrupted=True)
            printer_events.notify(self.redis, self.printer_id)
        except Exception:
            self._idle_seen = False  # the next report re-arms the deadline
            log.exception("printerd: ending interrupted job failed for %s", self.printer_id)

    def _transition_active_job(
        self, public: PrinterPublicState, *, interrupted: bool = False
    ) -> None:
        new_state = PrintJobState.FAILED if interrupted else self.adapter.job_state(public)
        if new_state is None:
            return
        with base.sync_session() as session:
            job = self._started_job(session) if interrupted else self._active_job(session)
            if interrupted and job is None:
                return
            if job is None:
                if new_state in (PrintJobState.FINISHED, PrintJobState.FAILED):
                    self._adopt_unknown_timeout_job(session, public, new_state)
                    return
                if new_state != PrintJobState.PRINTING:
                    return
                if self._adopt_unknown_timeout_job(session, public):
                    return
                self._stop_requested = False
                with contextlib.suppress(Exception):
                    pause_eta.clear_points(self.redis, self.printer_id)
                energy_start_kwh = None
                with contextlib.suppress(Exception):
                    energy_start_kwh = ha_state.energy_acc(self.redis, self.printer_id)
                price_start = sample_energy_price(session, self.settings)
                job = PrintJob(
                    printer_id=self.printer_id,
                    file_id=None,
                    origin=PrintJobOrigin.EXTERNAL,
                    created_by_user_id=None,
                    # A code already showing on a running print is not its failure.
                    print_error_at_send=int(public.print_error or 0),
                    state=PrintJobState.PRINTING,
                    started_at=datetime.now(UTC),
                    subtask_name=public.subtask_name,
                    layer=public.layer_num,
                    total_layers=public.total_layer_num,
                    progress_pct=public.mc_percent,
                    remaining_min=public.mc_remaining_time,
                    raw_status=self._merged,
                    tray_snapshot={"start": _tray_pcts(public.trays)},
                    energy_start_kwh=energy_start_kwh,
                    energy_price_start=price_start,
                )
                session.add(job)
                session.commit()
                publish_print_job_event_sync(
                    self.settings.redis_url,
                    print_job_id=job.id,
                    printer_id=self.printer_id,
                    state=PrintJobState.PRINTING.value,
                )
                emit_bg(
                    "job_started",
                    self.printer_id,
                    {"job_id": job.id, "subtask_name": public.subtask_name},
                )
                return
            if not interrupted:
                new_state = self._effective_state(job, public, new_state)
                if new_state is None:
                    return
                if self._stale_for_live_job(job, public, new_state):
                    return
            if job.state == new_state.value:
                return
            if new_state in (PrintJobState.FINISHED, PrintJobState.FAILED):
                # T3: the plate needs clearing -- set before the CANCELED remap below.
                printer_row = session.get(Printer, self.printer_id)
                if printer_row is not None:
                    printer_row.awaiting_plate_clear = True
            prev_state = job.state
            result: ArchiveResult | None = None
            if new_state in _TERMINAL:
                # An error equal to the send-time one is a leftover, not a cancel.
                stale = interrupted or int(public.print_error or 0) == self._error_baseline(
                    job, public
                )
                result = terminal_result(
                    new_state, 0 if stale else public.print_error, self._stop_requested
                )
                if result in (ArchiveResult.CANCELED, ArchiveResult.STOPPED):
                    new_state = PrintJobState.CANCELED
                self._stop_requested = False
                printer_row = session.get(Printer, self.printer_id)
                if printer_row is not None:
                    if result == ArchiveResult.FAILED and public.gcode_state != "FAILED":
                        # A real failure reported as IDLE: hold the printer like
                        # a FAILED report until a person clears it.
                        printer_row.failed_at = datetime.now(UTC)
                    elif result in (ArchiveResult.CANCELED, ArchiveResult.STOPPED):
                        if job.started_at is None:
                            # Cancelled before anything was printed: bed is empty.
                            printer_row.failed_at = None
                        elif printer_row.failed_at is None:
                            # Cancelled mid-print: the partial print is still on the
                            # bed, so hold like a failure until clear-plate.
                            printer_row.failed_at = datetime.now(UTC)
            if new_state == PrintJobState.PRINTING:
                self._stop_requested = False
            job.state = new_state.value
            job.paused_at = datetime.now(UTC) if new_state == PrintJobState.PAUSED else None
            error = str(public.print_error) if public.print_error else None
            if interrupted:
                # A rebooted printer reports zeros: keep the last real progress.
                error = INTERRUPTED_ERROR if result == ArchiveResult.FAILED else None
            else:
                job.progress_pct = public.mc_percent
                job.remaining_min = public.mc_remaining_time
                job.layer = public.layer_num
                job.total_layers = public.total_layer_num
            job.printer_error = error
            job.raw_status = self._merged
            now = datetime.now(UTC)
            if new_state == PrintJobState.PRINTING and job.started_at is None:
                job.started_at = now
                with contextlib.suppress(Exception):
                    job.energy_start_kwh = ha_state.energy_acc(self.redis, self.printer_id)
                job.energy_price_start = sample_energy_price(session, self.settings)
            if new_state == PrintJobState.PRINTING and job.tray_snapshot is None:
                job.tray_snapshot = {"start": _tray_pcts(public.trays)}
            if new_state in _TERMINAL:
                self._drop_unanswered_skips(job)
                with contextlib.suppress(Exception):
                    pause_eta.clear_points(self.redis, self.printer_id)
                job.finished_at = now
                with contextlib.suppress(Exception):
                    job.energy_end_kwh = ha_state.energy_acc(self.redis, self.printer_id)
                job.energy_price_end = sample_energy_price(session, self.settings)
                job.tray_snapshot = {
                    **(job.tray_snapshot or {}),
                    "end": _tray_pcts(public.trays),
                }
            job_id = job.id
            subtask = job.subtask_name or public.subtask_name
            session.commit()
        publish_print_job_event_sync(
            self.settings.redis_url,
            print_job_id=job_id,
            printer_id=self.printer_id,
            state=new_state.value,
        )
        info = {"job_id": job_id, "subtask_name": subtask}
        if new_state == PrintJobState.PRINTING and prev_state != PrintJobState.PAUSED.value:
            emit_bg("job_started", self.printer_id, info)
        elif new_state == PrintJobState.PAUSED:
            emit_bg("job_paused", self.printer_id, info)
        if result is not None:
            with contextlib.suppress(Exception):
                camera_state.keep_job_frame(self.redis, self.printer_id, job_id)
            if result == ArchiveResult.COMPLETED:
                emit_bg("job_finished", self.printer_id, info)
            elif result in (ArchiveResult.FAILED, ArchiveResult.CANCELED):
                emit_bg(
                    "job_failed",
                    self.printer_id,
                    {
                        **info,
                        "error": error,
                        "result": result.value,
                    },
                )
            try:
                _enqueue_archive(job_id, result)
            except Exception as exc:
                log.error("printerd: archive enqueue failed: %s", type(exc).__name__)

    def handle_command(
        self, command: str, args: dict | None = None, request_id: str | None = None
    ) -> dict:
        """Run one command from the dispatch table and (when the caller sent
        a ``request_id``) publish the result to ``cmd_result_key``."""
        result = self._execute(command, args or {})
        self._echo_command(command, args or {}, result)
        if request_id:
            with contextlib.suppress(Exception):
                self.redis.set(
                    cmd_result_key(self.printer_id, request_id),
                    json.dumps(result),
                    ex=CMD_RESULT_TTL_S,
                )
            with contextlib.suppress(Exception):
                self.redis.publish(
                    cmd_reply_channel(self.printer_id, request_id), json.dumps(result)
                )
        return result

    def _consume_seq(self) -> str | None:
        fn = getattr(self.adapter, "consume_sequence_id", None)
        return fn() if callable(fn) else None

    def _wait_reply(self, expected: str | None) -> dict | None:
        """Wait up to ``REPLY_WAIT_S`` for the reply to THIS command and
        return it (callers use the returned value, not ``_last_reply``, which
        the paho thread may overwrite). Replies echo the command's
        ``sequence_id``; one that doesn't match is ignored. With no id to
        match (non-stamped adapters) any reply wakes us. ``None`` on timeout."""
        deadline = time.monotonic() + REPLY_WAIT_S
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._reply_evt.wait(remaining):
                self._last_reply = None
                return None
            reply = self._last_reply
            if reply is not None and (
                expected is None or str(reply.get("sequence_id")) == expected
            ):
                return reply
            self._reply_evt.clear()

    def _execute(self, command: str, args: dict) -> dict:
        if command == "kprofile_reapply":
            return self._reapply_command()
        spec = cmds.DISPATCH.get(command) or cmds.INTERNAL.get(command)
        if spec is None:
            log.warning("printerd: unknown command %r for printer %s", command, self.printer_id)
            return {"ok": False, "code": "unsupported", "message": f"unknown command {command}"}
        try:
            clean = spec.validate(args)
            merged = self._merged or {}
            printing = merged.get("gcode_state") in cmds.PRINTING_STATES
            if spec.refuse_printing and printing:
                raise cmds.CommandError("printing", f"{command} refused while printing")
            if spec.needs_printing and not printing:
                raise cmds.CommandError("not_printing", f"{command} requires an active print")
            if spec.cold_check:
                nozzle = merged.get("nozzle_temper")
                if not isinstance(nozzle, int | float) or nozzle < cmds.COLD_EXTRUDE_C:
                    raise cmds.CommandError("cold_extrude", "nozzle below 170 C")
            if spec.preflight is not None:
                spec.preflight(clean, merged)
            if command == "stop":
                self._stop_requested = True
            self._reply_evt.clear()
            self._last_reply = None
            self._kp_results.clear()
            self._kp_evt.clear()
            self._consume_seq()  # drop a stale id from an earlier command
            spec.run(self.adapter, clean)
            expected = self._consume_seq()
            if command == "kprofile_list":
                return self._finish_kprofile_list(clean)
            # Adapters that don't emit async replies may still answer synchronously.
            if spec.no_reply:
                return {"ok": True}  # fire-and-forget: no reply will ever come
            reply = self._wait_reply(expected) if self.adapter.emits_replies else self._last_reply
            if is_verify_failed_reply(reply):
                return {
                    "ok": False,
                    "code": "dev_mode_off",
                    "message": str((reply or {}).get("reason", "")),
                }
            if command == "skip_objects" and not _refused(reply):
                # "" when there is no sequence_id to match a late answer on.
                due = str(expected or "") if reply is None else None
                self._keep_skipped(clean["object_ids"], due)
            if (post := self._kprofile_post(command, clean, reply)) is not None:
                return post
            return {"ok": True}
        except cmds.CommandError as e:
            return {"ok": False, "code": e.code, "message": e.message, **e.extra}
        except NotImplementedError:
            return {"ok": False, "code": "unsupported", "message": f"{command} not supported"}
        except ValueError as e:
            return {"ok": False, "code": "invalid", "message": str(e)}
        except Exception as e:  # noqa: BLE001 -- type only: text could echo the access code
            log.error("printerd: command %r failed: %s", command, type(e).__name__)
            return {"ok": False, "code": "error", "message": type(e).__name__}


class PrinterDaemon:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.redis = get_sync_redis(settings.redis_url)
        self._workers: dict[int, PrinterWorker] = {}
        self._pubsubs: dict[int, redis.client.PubSub] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._cmd_stops: dict[int, threading.Event] = {}
        self._start_failures: dict[int, int] = {}
        self._start_retry_at: dict[int, float] = {}
        # The connection signature (host/serial/access_code_enc) each running
        # worker was started with (Round 8 T2) -- reconcile() diffs this
        # against the printer row's current signature every tick to catch a
        # connection-settings edit that a presence-only diff would otherwise
        # miss (the printer stays enabled the whole time, so it never leaves
        # ``_workers``).
        self._signatures: dict[int, tuple[str, str, str]] = {}
        self._stop = threading.Event()
        self.camera = CameraSupervisor(self.redis)
        self.obico = ObicoSupervisor(self.redis, settings)
        self.ha = HaBridge(self.redis, self.settings, active_ids=lambda: set(self._workers))
        self.relay = MqttRelay(self.redis, self.settings, active_ids=lambda: set(self._workers))
        self.publisher = StatusPublisher(settings)

    def enabled_printers(self) -> list[Printer]:
        """Every `enabled` Printer row -- but only when the `printer_enabled`
        flag is on (Round 10 T3: read live off the DB-backed `AppConfig`,
        same session, on every call); flag off returns `[]` unconditionally,
        so `reconcile()`'s ordinary presence diff tears every running worker
        down exactly as it would for a disabled `Printer` row, and no
        adapter is ever built -- `bambulabs_api`/`paho` stay unimported."""
        with base.sync_session() as session:
            config = get_app_config_sync(session, self.settings)
            if not config.printer_enabled:
                return []
            return list(session.execute(select(Printer).where(Printer.enabled.is_(True))).scalars())

    def start_printer(self, printer: Printer) -> PrinterWorker:
        conn = connection_from_printer(self.settings, printer)
        adapter = build_adapter(printer.kind, conn)
        try:
            worker = PrinterWorker(self.settings, printer.id, adapter, self.redis)
            adapter.set_report_handler(worker.handle_report)
            worker.start_push()
            adapter.connect()
            adapter.request_full_status()
            # Publish to ``_workers`` only once the cmd thread is running, so
            # observers (and stop_printer) never see a worker without its thread.
            self._subscribe_commands(printer.id, worker)
            self._workers[printer.id] = worker
            self._signatures[printer.id] = _signature(printer)
            self.camera.add(printer.id, adapter)
            self.obico.add(printer.id, worker.is_running)
        except Exception:
            # Don't leak the half-built adapter's MQTT/threads on every retry.
            self.stop_printer(printer.id)
            with contextlib.suppress(Exception):
                adapter.close()
            raise
        return worker

    def _safe_start(self, printer: Printer) -> None:
        """``start_printer``, swallowing a failure so one bad printer can't
        stall ``reconcile()`` for the rest. Exception TEXT could echo the
        plaintext access code (e.g. an MQTT/FTPS auth-failure string) -- log
        only the type, never the full exception body."""
        now = time.monotonic()
        if now < self._start_retry_at.get(printer.id, 0.0):
            return
        try:
            self.start_printer(printer)
            self._start_failures.pop(printer.id, None)
            self._start_retry_at.pop(printer.id, None)
        except Exception as exc:
            n = self._start_failures.get(printer.id, 0) + 1
            self._start_failures[printer.id] = n
            delay = min(START_BACKOFF_MAX_S, START_BACKOFF_BASE_S * 2 ** (n - 1))
            self._start_retry_at[printer.id] = now + delay
            log.error(
                "printerd: failed to start printer %s: %s (retry in %.0fs)",
                printer.id,
                type(exc).__name__,
                delay,
            )

    def _handle_cmd_message(self, worker: PrinterWorker, msg: dict) -> None:
        if msg["type"] != "message":
            return
        try:
            body = json.loads(msg["data"])
            command = body.get("command")
            args = body.get("args")
            request_id = body.get("request_id")
        except (ValueError, TypeError, AttributeError):
            return
        if command:
            try:
                worker.handle_command(command, args if isinstance(args, dict) else None, request_id)
            except Exception:
                log.exception("printerd: command %r failed", command)

    def _subscribe_commands(self, printer_id: int, worker: PrinterWorker) -> None:
        pubsub = self.redis.pubsub()
        pubsub.subscribe(command_channel(printer_id))
        stop = threading.Event()

        def _loop() -> None:
            ps = pubsub
            failures = 0
            while not (self._stop.is_set() or stop.is_set()):
                try:
                    for msg in ps.listen():
                        if self._stop.is_set() or stop.is_set():
                            break
                        failures = 0
                        self._handle_cmd_message(worker, msg)
                except Exception:
                    pass  # dropped connection (or stop_printer closed it)
                with contextlib.suppress(Exception):
                    ps.close()
                if self._stop.is_set() or stop.is_set():
                    break
                # Redis blip: back off, then resubscribe on a fresh pubsub
                # instead of leaving the printer deaf to commands forever.
                failures += 1
                delay = min(CMD_RECONNECT_MAX_S, CMD_RECONNECT_BASE_S * 2 ** (failures - 1))
                if stop.wait(delay):
                    break
                try:
                    ps = self.redis.pubsub()
                    ps.subscribe(command_channel(printer_id))
                    if stop.is_set():  # stop_printer ran while we were resubscribing
                        break
                    self._pubsubs[printer_id] = ps
                except Exception:
                    log.error("printerd: command resubscribe failed for printer %s", printer_id)
            with contextlib.suppress(Exception):
                ps.close()

        t = threading.Thread(target=_loop, daemon=True, name=f"cmd-{printer_id}")
        t.start()
        self._pubsubs[printer_id] = pubsub
        self._threads[printer_id] = t
        self._cmd_stops[printer_id] = stop

    def stop_printer(self, printer_id: int) -> None:
        self._signatures.pop(printer_id, None)
        self.camera.remove(printer_id)
        self.obico.remove(printer_id)
        stop = self._cmd_stops.pop(printer_id, None)
        if stop is not None:
            stop.set()
        pubsub = self._pubsubs.pop(printer_id, None)
        if pubsub is not None:
            # Wake the cmd thread with an UNSUBSCRIBE (its listen() loop then
            # ends on its own) and let THAT thread close the pubsub. Closing
            # from here races its blocked read: redis-py's reset() releases the
            # connection to the shared pool while the cmd thread may still
            # reconnect/read on it, which stalls other pool users (the redis
            # calls below) and can leave the thread parked forever.
            try:
                pubsub.unsubscribe()
            except Exception:
                with contextlib.suppress(Exception):
                    pubsub.close()  # dead connection: nothing is reading it
        worker = self._workers.pop(printer_id, None)
        if worker is not None:
            worker.stop_push()
            with contextlib.suppress(Exception):
                worker.adapter.close()
            # Disabled / removed / restarting: no live state any more -> offline now.
            with contextlib.suppress(Exception):
                self.redis.delete(state_key(printer_id))
            printer_events.notify(self.redis, printer_id)
        thread = self._threads.pop(printer_id, None)
        if thread is not None and thread.ident is not None:
            thread.join(timeout=2.0)

    def reconcile(self) -> None:
        enabled = {p.id: p for p in self.enabled_printers()}
        for printer_id in list(self._workers):
            if printer_id not in enabled:
                self.stop_printer(printer_id)
        for gone in [i for i in self._start_retry_at if i not in enabled]:
            self._start_failures.pop(gone, None)
            self._start_retry_at.pop(gone, None)
        for printer_id, printer in enabled.items():
            if printer_id not in self._workers:
                self._safe_start(printer)
            elif self._signatures.get(printer_id) != _signature(printer):
                # host/serial/access_code changed under a still-enabled
                # printer (Round 8 T2) -- the running worker's MQTT session
                # was built from the OLD values, so it must be torn down and
                # rebuilt rather than left connected to the wrong printer (or
                # authenticating with a stale code). A name/model-only edit
                # leaves the signature unchanged and never reaches here.
                self.stop_printer(printer_id)
                self._safe_start(printer)

    def run(self) -> None:
        self.reconcile()  # initial start (replaces the old one-shot start loop)
        self.camera.start()
        self.obico.start()
        self.ha.start()
        self.relay.start()
        self._enable_expiry_events()
        self.publisher.start()
        level_poller = LevelPoller(ttl_s=30)
        while not self._stop.wait(_HOUSEKEEPING_S):
            with contextlib.suppress(Exception):  # liveness for Settings -> Server status
                self.redis.set(
                    PRINTERD_HEARTBEAT_KEY,
                    json.dumps({"ts": time.time(), "workers": len(self._workers)}),
                    ex=60,
                )
            level_poller.maybe_apply_sync(base.sync_session)
            try:
                self.reconcile()
            except Exception as exc:
                # I1: reconcile() now also does a Setting read (enabled_printers())
                # on top of its existing Printer select -- a transient DB blip
                # must not propagate out of run() (that would exit main() and
                # let `restart: unless-stopped` tear down every live printer's
                # MQTT session over a momentary hiccup). Same access-code leak
                # concern as the poll-failure log below -- type only, never the
                # full exception body. Existing workers are left running as-is;
                # the next tick re-reconciles.
                log.error("printerd: reconcile failed: %s", type(exc).__name__)
            for worker in list(self._workers.values()):
                with contextlib.suppress(Exception):
                    # Lease renewal (not a state read): keeps "key expired" == "printerd died".
                    self.redis.expire(state_key(worker.printer_id), STATE_TTL_S)
                with contextlib.suppress(Exception):
                    worker.sensor_tick()

    def _enable_expiry_events(self) -> None:
        """Key-expiry notifications ("Ex") let the API push an offline status when
        a state lease lapses (printerd died). Refused -> logged; offline then only
        shows once printerd is back."""
        try:
            cur = str(
                self.redis.config_get("notify-keyspace-events").get("notify-keyspace-events", "")
            )
            want = cur + "".join(c for c in "Ex" if c not in cur and "A" not in cur)
            if want != cur:
                self.redis.config_set("notify-keyspace-events", want)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "printerd: cannot enable redis expiry notifications (%s); set "
                "notify-keyspace-events=Ex to get an offline push if printerd dies",
                type(exc).__name__,
            )

    def stop(self) -> None:
        self._stop.set()
        for printer_id in list(self._workers):
            self.stop_printer(printer_id)
        self.camera.stop()
        self.obico.stop()
        self.ha.stop()
        self.relay.stop()
        self.publisher.stop()


def main() -> None:
    """Always constructs and runs the daemon (Round 10 T3) -- `printer_enabled`
    is no longer checked here at process start; it's read live, every
    `reconcile()` tick, in `enabled_printers()` above. With the flag off the
    daemon simply runs with zero workers instead of idling via
    `signal.pause()`, and picks printers up the moment the flag flips on
    without a restart."""
    configure_logging(service="printerd")
    seed_all_sync_safe()
    settings = get_settings()
    daemon = PrinterDaemon(settings)
    signal.signal(signal.SIGTERM, lambda *_: daemon.stop())
    signal.signal(signal.SIGINT, lambda *_: daemon.stop())
    daemon.run()


if __name__ == "__main__":
    main()
