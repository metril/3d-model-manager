"""The P6 slicer/dispatch plan's dispatcher (Task 7): every ``_dispatch_tick``
worth of work -- eligibility, compatibility, fanout, copies-split, retry and
reconcile -- in one place, driven by the beat task ``app.tasks.dispatch
.dispatch_queue`` every ``DISPATCH_INTERVAL_S`` seconds.

Entirely worker-side (SYNC world, ``app.tasks.base``), same reasoning as
every other task module.

**State machine** (``PrintQueueEntry.state``, ``app.models.library``):
``waiting`` (has a recipe, not sliced yet) -> ``slicing`` (``slice_file``
running) -> ``ready`` (has a ``sliced_file_id``, as-sliced items start here
directly) -> ``dispatched`` (a ``PrintJob`` sent) -> ``done``/``failed``/
``held``. ``eligible_queue_items`` is the ONE filter P7 (adds
``review_state``) and P8 (adds ``printer_hold_reason`` -- already a slot
here, always ``None`` in P6) extend; nothing else in this module should
duplicate its WHERE clause.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis import Redis
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models.enums import Fanout, PrintJobState, QueueState, ReviewState
from app.models.library import File, Model, PrintQueueEntry
from app.models.printing import PlateReference, Printer, PrintJob
from app.models.processing import BlobMeta
from app.models.projects import ProjectEvent
from app.models.slicing import PrintRecipe
from app.schemas.printers import PrintRequest
from app.services import billing, drying_tick, ha_state, hms, printer_events, queue_schedule
from app.services import camera_state as cs
from app.services import plate_detection as pd
from app.services import spool_inventory as sinv
from app.services.ams_match import FilamentNeed, TrayInfo
from app.services.library import hold_live_file_sync
from app.services.notify import events
from app.services.permissions import PrinterAcl, printer_acl_sync
from app.services.plates import resolve_plate
from app.services.print_plan import NotSendableError, create_job_sync, model_matches, plan_mapping
from app.services.printer_state import (
    CANCEL_ERROR_CODES,
    DISPATCH_IDLE_STATES,
    START_TIMEOUT_ERROR,
    STATE_UNKNOWN_ERROR,
    data_gap_key,
    failed_hold_reason,
    read_state_sync,
)
from app.services.queue_position import append_position_sync
from app.services.queue_preheat import get_preheat_config_sync
from app.services.queue_settings import get_queue_config_sync
from app.services.server_config import get_server_config_sync

# 3 attempts total (slicing + dispatch share the one `attempts` counter) --
# a sidecar-down slicer failure doesn't consume one (`app.tasks.slicing`'s
# own `SlicerUnavailable` branch), but every dispatch-side failure does.
QUEUE_MAX_ATTEMPTS = 3
# |sliced-for nozzle - printer's reported nozzle| beyond this (mm) is a
# compatibility rejection; skipped entirely when either side is unknown.
NOZZLE_TOL_MM = 0.05
# At most this many `waiting` items get handed to `slice_file.delay` per
# tick -- slicing is CPU-heavy (its own `cpu` queue), so a long backlog
# fills the worker pool gradually rather than all at once.
SLICES_PER_TICK = 3
# A `slicing` entry whose `slicing_started_at` is older than this (seconds)
# never got a result back (worker crash/kill mid-slice) -- `_reconcile`
# bounces it back to `waiting` rather than leaving it stuck forever. A slice
# timeout configured above this raises the cutoff with it.
SLICING_STALE_S = 900
# Time on top of the slice timeout to fetch the model and store the result.
SLICING_STALE_GRACE_S = 300

# ``slice_options`` marker on a "print all plates" batch's recipe entries: the
# whole project is sliced once (plate=None) and every plate entry reuses it.
ALL_PLATES_KEY = "all_plates"
# ``slice_options`` / slice-job options flag: slice with the 3MF's own process
# settings instead of the recipe's process profile.
FILE_SETTINGS_KEY = "file_settings"


def slices_from_file(item: PrintQueueEntry) -> bool:
    """Whether the entry slices the 3MF's own settings (``base="file"``) -- which
    needs no recipe."""
    opts = item.slice_options or {}
    return bool(opts.get(FILE_SETTINGS_KEY)) or opts.get("base") == "file"


def needs_slice(item: PrintQueueEntry) -> bool:
    return item.recipe_id is not None or slices_from_file(item)


def slice_siblings(session: Session, item: PrintQueueEntry) -> list[PrintQueueEntry]:
    """Other entries sharing this all-plates entry's one slice (same batch,
    source file and recipe); empty for any ordinary entry."""
    if item.batch_id is None or not (item.slice_options or {}).get(ALL_PLATES_KEY):
        return []
    rows = session.scalars(
        select(PrintQueueEntry).where(
            PrintQueueEntry.batch_id == item.batch_id,
            PrintQueueEntry.file_id == item.file_id,
            PrintQueueEntry.recipe_id == item.recipe_id,
            PrintQueueEntry.id != item.id,
        )
    ).all()
    mine = slices_from_file(item)
    my_overrides = (item.slice_options or {}).get("overrides")
    return [
        r
        for r in rows
        if (r.slice_options or {}).get(ALL_PLATES_KEY)
        and slices_from_file(r) == mine
        and (r.slice_options or {}).get("overrides") == my_overrides
    ]


# A job claimed into UPLOADING that never reached the printer (`started_at IS
# NULL`) for this long lost its worker (OOM / redeploy between claim and
# upload); `_reconcile` fails it so the printer unblocks and the item retries.
UPLOADING_STALE_S = 900
# A job sent to the printer that never reports SLICING/PREPARE/RUNNING/PAUSE in this long.
STARTING_STALE_S = 300


@dataclass(frozen=True)
class Candidate:
    id: int
    idle: bool


@dataclass(frozen=True)
class Needs:
    """What a queued item's sliced plate (or, pre-slice, its recipe's
    profiles -- not used in P6, reserved for a later plan) requires of the
    printer it lands on."""

    printer_model: str | None
    nozzle_mm: float | None
    filaments: list[FilamentNeed]


def select_printers(
    fanout: Fanout, n: int | None, candidates: Sequence[Candidate], copies: int
) -> list[int]:
    """``candidates`` = compatible + permitted printers in stable
    (name, id) order; one copy per returned id."""
    pool = list(candidates)
    if fanout == Fanout.FIRST_N:
        pool = pool[: max(1, n or 1)]
    idle = [c.id for c in pool if c.idle]
    if copies < 1 or not idle:
        return []
    if fanout == Fanout.SINGLE:
        return idle[:1]
    return idle[:copies]


def compatibility_reason(printer: Printer, state: dict | None, need: Needs) -> str | None:
    """``None`` means compatible. Checks, in order: sliced-for printer
    model (substring, shared with ``build_plan``), nozzle size (skipped
    when either side is unknown), then whether every sliced filament has
    SOME compatible tray (``plan_mapping``'s per-filament status, rejecting
    "type"/"none" -- a mere color mismatch, "color", is fine)."""
    if not model_matches(need.printer_model, printer.model, printer.serial):
        return f"sliced for {need.printer_model}"

    printer_nozzle = (state or {}).get("nozzle_mm")
    if (
        need.nozzle_mm is not None
        and printer_nozzle is not None
        and abs(need.nozzle_mm - printer_nozzle) > NOZZLE_TOL_MM
    ):
        return f"nozzle mismatch: needs {need.nozzle_mm}mm, printer has {printer_nozzle}mm"

    if need.filaments and not (state or {}).get("trays"):
        return "printer has not reported its filament trays yet (offline?)"

    if need.filaments:
        trays = [
            TrayInfo(tray=t["slot"], type=t.get("tray_type"), color=t.get("color"))
            for t in (state or {}).get("trays") or []
        ]
        matches, _, _ = plan_mapping(need.filaments, trays, None)
        for m in matches:
            if m.status in ("type", "none"):
                return f"no compatible filament slot for filament {m.filament_id}"
    return None


def printer_hold_reason(client: Redis, printer_id: int) -> str | None:
    """A printer-level hold (an HA alert link with ``hold_queue=true``
    currently firing) that keeps the dispatcher off it regardless of
    idle/compatible. Delegates to ``app.services.ha_state.hold_reason`` --
    the alert key's own 60s TTL (``ha_state.ALERT_TTL_S``) means a dead
    poller fails open within one cycle rather than holding forever."""
    return ha_state.hold_reason(client, printer_id)


def plate_hold_reason(printer: Printer, gate_on: bool) -> str | None:
    """T3: the printer finished/failed a print and nobody confirmed the plate
    is clear yet. Only a hold while ``queue.require_plate_clear`` is on."""
    if gate_on and printer.awaiting_plate_clear:
        return "awaiting_plate_clear"
    return None


PLATE_NO_FRAME = "plate check: waiting for camera frame"
PLATE_NEEDS_CALIBRATION = "plate check: capture empty-plate references first"
# The dispatcher ticks every 10 s while a camera viewer registration lasts
# VIEWER_TTL_S (10 s) and a frame 5 s, so the plate-check viewer is renewed
# with extra lifetime to keep the stream (and a cached frame) alive between ticks.
PLATE_VIEWER_EXTRA_S = 20.0
_NO_FRAME = object()
_NEEDS_CAL = object()
# A fail-closed hold with no camera frame for this long is a stuck printer, not
# a warm-up: notify once per entry and flag the printer (key lives 60 s, so it
# lapses on its own once the hold clears).
PLATE_STALL_S = 600.0


def plate_stall_key(entry_id: int) -> str:
    return f"plate:stall:{entry_id}"


def plate_stalled_key(printer_id: int) -> str:
    return f"plate:stalled:{printer_id}"


def _plate_stall_check(
    session: Session, client: Redis, item: PrintQueueEntry, printer: Printer
) -> None:
    now = time.time()
    client.set(plate_stall_key(item.id), now, nx=True, ex=86400)
    raw = client.get(plate_stall_key(item.id))
    since = float(raw) if raw else now
    if now - since < PLATE_STALL_S:
        return
    client.set(plate_stalled_key(printer.id), "1", ex=60)
    if client.set(f"plate:stall:notified:{item.id}", "1", nx=True, ex=86400):
        model = session.get(Model, item.model_id) if item.model_id is not None else None
        events.emit(
            "plate_check_stalled",
            printer.id,
            {
                "name": model.name if model is not None else "print",
                "printer_name": printer.name,
                "queue_id": item.id,
                "minutes": int(PLATE_STALL_S // 60),
            },
        )


def plate_gate(
    session: Session,
    client: Redis,
    item: PrintQueueEntry,
    printer: Printer,
    cache: dict,
) -> bool:
    """V4: ``True`` = the entry may dispatch. With ``options.plate_check``
    enabled and references captured, the CACHED camera frame is compared to
    them (never a blocking wait: one stalled camera must not freeze the
    tick); a non-empty plate parks the entry in ``waiting`` with
    ``last_error='plate not empty'`` (no attempt consumed; re-checked every
    tick) and emits ``plate_not_empty`` once per hold. With no frame yet the
    entry is held (fails closed -- never prints blind) with a reason while the
    camera is warmed asynchronously by a renewed viewer registration."""
    cfg = pd.config_from_options(printer.options)
    if not cfg.enabled:
        return True
    if printer.id not in cache:
        cache[printer.id] = None
        refs = list(
            session.scalars(
                select(PlateReference.jpeg).where(
                    PlateReference.printer_id == printer.id,
                    PlateReference.plate_type == cfg.plate_type,
                )
            )
        )
        if not refs:
            cache[printer.id] = _NEEDS_CAL  # enabled but uncalibrated: hold, never print blind
        else:
            try:
                cs.add_viewer(
                    client,
                    printer.id,
                    f"plate:{printer.id}",
                    now=time.time() + PLATE_VIEWER_EXTRA_S,
                )
                frame = cs.get_frame(client, printer.id)
                cache[printer.id] = pd.analyze(frame, refs, cfg.threshold) if frame else _NO_FRAME
            except Exception:  # noqa: BLE001 - analysis error: treat as no frame
                cache[printer.id] = _NO_FRAME
    res = cache[printer.id]
    if res is not None and res is not _NO_FRAME and res is not _NEEDS_CAL and res.needs_calibration:
        res = cache[printer.id] = _NEEDS_CAL  # no usable references
    if res is _NO_FRAME:
        if item.last_error != PLATE_NO_FRAME:
            item.last_error = PLATE_NO_FRAME
            session.commit()
        _plate_stall_check(session, client, item, printer)
        return False
    if res is _NEEDS_CAL:
        if item.last_error != PLATE_NEEDS_CALIBRATION:
            item.last_error = PLATE_NEEDS_CALIBRATION
            session.commit()
        _plate_stall_check(session, client, item, printer)  # notifies once if it persists
        return False
    client.delete(plate_stall_key(item.id), f"plate:stall:notified:{item.id}")
    res = cache[printer.id]
    if res is None or res.needs_calibration or res.empty:
        if item.last_error in (pd.PLATE_NOT_EMPTY, PLATE_NO_FRAME, PLATE_NEEDS_CALIBRATION):
            item.last_error = None
            session.commit()
        return True
    first = item.last_error != pd.PLATE_NOT_EMPTY
    item.state = QueueState.WAITING
    item.last_error = pd.PLATE_NOT_EMPTY
    session.commit()
    if first:
        model = session.get(Model, item.model_id) if item.model_id is not None else None
        events.emit(
            "plate_not_empty",
            printer.id,
            {
                "name": model.name if model is not None else "print",
                "printer_name": printer.name,
                "queue_id": item.id,
                "score": res.score,
            },
        )
    return False


def eligible_queue_items(
    session: Session, *, include_deferred: bool = False, include_manual: bool = False
) -> list[PrintQueueEntry]:
    """THE single filter P7/P8 extend (module docstring). P6: a per-file
    entry (``file_id`` set -- bare legacy entries never dispatch),
    ``waiting``/``ready``, under the shared attempt cap, oldest position
    first. P7 adds ``review_state IN (none, approved) AND hold_reason IS
    NULL`` here ONLY; P8 consults ``printer_hold_reason`` per-printer
    below, not here (a hold can clear without touching the item itself).
    T4: excludes ``scheduled_at`` in the future and unreleased ``manual_start``
    entries unless ``include_deferred`` (used to ask "is more work queued?").
    ``include_manual`` keeps unreleased ``manual_start`` entries (so they can
    slice) while still dropping future-scheduled ones; the dispatch loop never
    sends them.
    """
    stmt = (
        select(PrintQueueEntry)
        .join(Model, Model.id == PrintQueueEntry.model_id)
        .where(
            Model.deleted_at.is_(None),
            PrintQueueEntry.file_id.is_not(None),
            PrintQueueEntry.state.in_((QueueState.WAITING, QueueState.READY)),
            PrintQueueEntry.attempts < QUEUE_MAX_ATTEMPTS,
            PrintQueueEntry.review_state.in_((ReviewState.NONE, ReviewState.APPROVED)),
            PrintQueueEntry.hold_reason.is_(None),
        )
        .order_by(PrintQueueEntry.position)
    )
    if not include_deferred:
        stmt = stmt.where(
            or_(PrintQueueEntry.scheduled_at.is_(None), PrintQueueEntry.scheduled_at <= func.now()),
        )
        if not include_manual:
            stmt = stmt.where(
                or_(
                    PrintQueueEntry.manual_start.is_(False),
                    PrintQueueEntry.released_at.is_not(None),
                )
            )
    return list(session.scalars(stmt).all())


def _send_failure_payload(
    session: Session, item: PrintQueueEntry, job: PrintJob | None
) -> tuple[int | None, dict]:
    """``job_failed`` event args for a queued print that is given up on."""
    model = session.get(Model, item.model_id)
    payload = {
        "subtask_name": (job.subtask_name if job else None) or (model.name if model else "print"),
        "error": item.last_error,
        "result": "failed",
    }
    if job is not None:
        payload["job_id"] = job.id
    printer_id = job.printer_id if job else item.printer_id
    return printer_id, payload


def _bump_attempt(item: PrintQueueEntry, error: str) -> None:
    item.attempts += 1
    item.last_error = " ".join(error.split())[:200]
    item.assigned_printer_id = None
    item.print_job_id = None
    item.state = QueueState.FAILED if item.attempts >= QUEUE_MAX_ATTEMPTS else QueueState.READY


def _printer_rejected(job: PrintJob) -> bool:
    """A never-started job the printer itself failed: ``printer_error`` is the
    numeric ``print_error`` word (upload/start-timeout errors are text)."""
    return job.started_at is None and (
        (job.printer_error or "").isdigit()
        or job.printer_error == STATE_UNKNOWN_ERROR
        or (job.raw_status or {}).get("gcode_state") == "FAILED"
    )


def _printer_error_text(code: str | None) -> str:
    if not (code or "").isdigit():
        return code or "printer reported the print failed"
    entry = hms.decode_print_error(int(code))
    text = entry.get("description")
    return f"printer error {entry['code']}" + (f": {text}" if text else "")[:180]


def _wake_status(client: Redis | None, printer_id: int) -> None:
    if client is not None:
        printer_events.notify(client, printer_id)
    else:
        printer_events.notify_url(get_settings().redis_url, printer_id)


def _reconcile(session: Session, counts: dict, client: Redis | None = None) -> None:
    """Step 1 (I5): a `dispatched` item's job now tells the whole story --
    FINISHED means the print actually completed (-> `done`, the item's
    terminal state, hidden from the default queue listing); CANCELED, or
    FAILED after it ever started (`started_at IS NOT NULL`, i.e. the
    printer picked it up and it failed mid-print) both mean the one attempt
    that happened is final -- no retry, straight to `failed`; FAILED before
    it ever started (`started_at IS NULL`) never got picked up by a running
    print at all -- apply the normal retry rule instead of giving up on the
    first try.

    Step 2: a `slicing` item whose `slicing_started_at` is older than
    `SLICING_STALE_S` never got a result back (worker crash/kill mid-slice)
    -- bounced back to `waiting` so the next tick re-slices it. This does
    NOT consume an attempt, same as `SlicerUnavailable` -- the slice itself
    never ran to completion either way.

    Step 0: a job stuck in UPLOADING (`started_at IS NULL`) for over
    `UPLOADING_STALE_S` is failed first, so step 1 retries its item.
    """
    touched: set[int] = set()  # printers whose status overlay changed
    failed_here: set[int] = set()  # jobs failed below: printerd never saw them fail
    notices: list[tuple[int | None, dict]] = []
    upload_cutoff = datetime.now(UTC) - timedelta(seconds=UPLOADING_STALE_S)
    for stuck in session.scalars(
        select(PrintJob).where(
            PrintJob.state == PrintJobState.UPLOADING,
            PrintJob.started_at.is_(None),
            PrintJob.created_at < upload_cutoff,
        )
    ).all():
        touched.add(stuck.printer_id)
        stuck.state = PrintJobState.FAILED
        stuck.printer_error = stuck.printer_error or "upload interrupted (worker lost)"
        stuck.finished_at = datetime.now(UTC)
        failed_here.add(stuck.id)
    start_cutoff = datetime.now(UTC) - timedelta(seconds=STARTING_STALE_S)
    for unstarted in session.scalars(
        select(PrintJob).where(
            PrintJob.state == PrintJobState.STARTING,
            PrintJob.started_at.is_(None),
            func.coalesce(PrintJob.starting_at, PrintJob.created_at) < start_cutoff,
        )
    ).all():
        touched.add(unstarted.printer_id)
        state = read_state_sync(client, unstarted.printer_id) if client is not None else None
        gcode = (state or {}).get("gcode_state")
        if gcode in ("SLICING", "PREPARE", "RUNNING", "PAUSE"):
            continue  # the printer is visibly working on it
        err = int((state or {}).get("print_error") or 0)
        at_send = unstarted.print_error_at_send
        sent_at = unstarted.starting_at or unstarted.created_at
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=UTC)
        gap_raw = client.get(data_gap_key(unstarted.printer_id)) if client is not None else None
        # Status continuously available since the job was sent? Missing key =
        # printerd's start time unknown -> assume not.
        continuous = gap_raw is not None and float(gap_raw) <= sent_at.timestamp()
        printer = session.get(Printer, unstarted.printer_id)
        if gcode not in ("IDLE", "FINISH", "FAILED"):
            # Unknown state (MQTT drop, printerd restart, expired key): the
            # printer may still be printing this file. Never re-send it; hold.
            unstarted.printer_error = STATE_UNKNOWN_ERROR
            if printer is not None:
                printer.awaiting_plate_clear = True
                printer.failed_at = datetime.now(UTC)
        elif (
            err
            and at_send is not None
            and err != at_send
            and err not in CANCEL_ERROR_CODES
            and printer is not None
        ):
            # The printer took the job and dropped it with a new error that
            # printerd never saw as a transition: final, and hold the printer.
            unstarted.printer_error = str(err)
            printer.awaiting_plate_clear = True
            printer.failed_at = datetime.now(UTC)
        elif not continuous:
            # A gap in the status since the send: the print may have run unseen.
            unstarted.printer_error = STATE_UNKNOWN_ERROR
            if printer is not None:
                printer.awaiting_plate_clear = True
                printer.failed_at = datetime.now(UTC)
        else:
            unstarted.printer_error = START_TIMEOUT_ERROR
        failed_here.add(unstarted.id)
        unstarted.state = PrintJobState.FAILED
        unstarted.finished_at = datetime.now(UTC)
    session.flush()

    items = session.scalars(
        select(PrintQueueEntry).where(
            PrintQueueEntry.state == QueueState.DISPATCHED,
            PrintQueueEntry.print_job_id.is_not(None),
        )
    ).all()
    for item in items:
        job = session.get(PrintJob, item.print_job_id)
        if job is None:
            continue
        if job.state == PrintJobState.FINISHED:
            item.state = QueueState.DONE
            counts["done"] += 1
            queue_schedule.note_finished(client, item, session)
        elif job.state == PrintJobState.CANCELED or (
            job.state == PrintJobState.FAILED and job.started_at is not None
        ):
            item.state = QueueState.FAILED
            item.last_error = job.printer_error or (
                "canceled" if job.state == PrintJobState.CANCELED else "print failed"
            )
            queue_schedule.note_finished(client, item, session)
        elif job.state == PrintJobState.FAILED and _printer_rejected(job):
            # The printer took the job and failed it with an error code
            # (e.g. IDLE + print_error): retrying onto the same machine would
            # loop. Final; the printer is held until a person clears the plate.
            item.state = QueueState.FAILED
            item.last_error = _printer_error_text(job.printer_error)
            queue_schedule.note_finished(client, item, session)
            if job.id in failed_here:
                notices.append(_send_failure_payload(session, item, job))
        elif job.state == PrintJobState.FAILED and job.started_at is None:
            _bump_attempt(item, job.printer_error or "send failed")
            counts["retried"] += 1
            # printerd reports a failure it saw itself (the start command went out).
            if item.state == QueueState.FAILED and (
                job.id in failed_here or job.starting_at is None
            ):
                notices.append(_send_failure_payload(session, item, job))

    slice_timeout = get_server_config_sync(session, get_settings()).slice_timeout_s
    stale_after = max(SLICING_STALE_S, slice_timeout + SLICING_STALE_GRACE_S)
    stale_cutoff = datetime.now(UTC) - timedelta(seconds=stale_after)
    stale_items = session.scalars(
        select(PrintQueueEntry).where(
            PrintQueueEntry.state == QueueState.SLICING,
            PrintQueueEntry.slicing_started_at.is_not(None),
            PrintQueueEntry.slicing_started_at < stale_cutoff,
        )
    ).all()
    for item in stale_items:
        item.state = QueueState.WAITING
        item.last_error = "slicing timed out"
        item.slicing_started_at = None

    session.commit()
    for printer_id, payload in notices:
        events.emit("job_failed", printer_id, payload)
    for pid in touched:  # FAILED / awaiting_plate_clear / failed_at show in the status
        _wake_status(client, pid)


def _busy_printer_ids(session: Session, client: Redis) -> set[int]:
    """Step 2: a printer with a live app-origin job in flight, a non-idle
    (or absent) Redis state, a P8 hold, or simply disabled -- never a
    dispatch target this tick."""
    busy: set[int] = set(
        session.scalars(
            select(PrintJob.printer_id).where(
                PrintJob.state.in_(
                    (PrintJobState.QUEUED, PrintJobState.UPLOADING, PrintJobState.STARTING)
                )
            )
        ).all()
    )
    gate_plate = get_queue_config_sync(session).require_plate_clear
    for p in session.scalars(select(Printer)).all():
        if (
            not p.enabled
            or p.maintenance_mode
            or printer_hold_reason(client, p.id) is not None
            or drying_tick.hold_reason(client, p.id) is not None
            or plate_hold_reason(p, gate_plate) is not None
        ):
            busy.add(p.id)
            continue
        state = read_state_sync(client, p.id)
        if _still_booting(client, p.id, state):
            busy.add(p.id)
            continue
        gcode = (state or {}).get("gcode_state")
        if gcode == "FAILED" or gcode in DISPATCH_IDLE_STATES:
            if failed_hold_reason(p, gcode) is not None:
                busy.add(p.id)
        else:
            busy.add(p.id)
    return busy


def _still_booting(client: Redis, printer_id: int, state: dict | None) -> bool:
    """Q7: after a plug wake-up the Redis state is stale until the printer
    reports again. Busy until ``last_report_at`` is newer than the wake time
    (capped at ``BOOT_WAIT_S``), then the marker is cleared."""
    from app.services.smart_plugs.manager import BOOT_WAIT_S, woken_key

    raw = client.get(woken_key(printer_id))
    if raw is None:
        return False
    woken = float(raw)
    reported = None
    with contextlib.suppress(ValueError):
        reported = datetime.fromisoformat(str((state or {}).get("last_report_at"))).timestamp()
    if (reported is not None and reported > woken) or datetime.now(
        UTC
    ).timestamp() - woken > BOOT_WAIT_S:
        client.delete(woken_key(printer_id))
        return False
    return True


def _needs_for_item(session: Session, item: PrintQueueEntry) -> Needs | None:
    """``None`` means "not ready to evaluate yet" (no sliced file, or its
    metadata hasn't been extracted) -- the caller leaves the item `ready`
    and tries again next tick, same as a slow pipeline extraction step."""
    if item.sliced_file_id is None:
        return None
    file = session.get(File, item.sliced_file_id)
    if file is None:
        return None
    meta = session.get(BlobMeta, file.blob_hash)
    if meta is None:
        return None
    plates = (meta.raw or {}).get("plates") or []
    plate_no = resolve_plate(meta, item.plate)
    plate = next((p for p in plates if p["index"] == plate_no), None)
    filaments = (plate or {}).get("filaments") or []
    needs = [
        FilamentNeed(
            filament_id=f["filament_id"] if f.get("filament_id") is not None else i + 1,
            type=f.get("type"),
            color=f.get("color"),
            grams=f.get("used_g"),
        )
        for i, f in enumerate(filaments)
    ]
    return Needs(printer_model=meta.printer_model, nozzle_mm=meta.nozzle, filaments=needs)


def _candidate_printers(
    session: Session,
    client: Redis,
    item: PrintQueueEntry,
    recipe: PrintRecipe | None,
    need: Needs,
    busy: set[int],
    used_this_tick: set[int],
    acl_cache: dict[int | None, dict[int, PrinterAcl]] | None = None,
) -> tuple[list[Candidate], bool, str | None]:
    """Returns ``(candidates, had_any_permitted, reason)``. An empty
    candidate list with ``had_any_permitted=False`` means "hold" (no
    printer this item's creator may send to at all -- revoked access, or a
    null/inactive creator); with ``had_any_permitted=True`` it means either
    nothing matched the item/recipe's own printer target at all (M1: stays
    `ready` with ``reason="no matching printer"`` rather than held -- not an
    access problem), or every permitted printer failed
    ``compatibility_reason`` (``reason`` is the last one seen) -- same
    `ready`-for-retry outcome.
    """
    stmt = (
        select(Printer)
        .where(Printer.maintenance_mode.is_(False))
        .order_by(Printer.name, Printer.id)
    )
    if item.printer_id is not None:
        stmt = stmt.where(Printer.id == item.printer_id)
    elif recipe is not None and recipe.target_printer_id is not None:
        stmt = stmt.where(Printer.id == recipe.target_printer_id)
    printers = list(session.scalars(stmt).all())
    if (
        item.printer_id is None
        and recipe is not None
        and recipe.target_printer_id is None
        and recipe.target_printer_model is not None
    ):
        printers = [
            p for p in printers if model_matches(recipe.target_printer_model, p.model, p.serial)
        ]

    if not printers:
        # M1: nothing matches this item's own printer target at all -- not
        # a permission problem, so never `held`.
        return [], True, "no matching printer"

    uid = item.created_by_user_id
    if acl_cache is None:
        acl = printer_acl_sync(session, uid)
    else:
        if uid not in acl_cache:
            acl_cache[uid] = printer_acl_sync(session, uid)
        acl = acl_cache[uid]
    permitted = [p for p in printers if p.id in acl and acl[p.id].can_print]
    if not permitted:
        return [], False, None

    reason: str | None = None
    compatible: list[Printer] = []
    for p in permitted:
        state = read_state_sync(client, p.id)
        r = compatibility_reason(p, state, need)
        if r is None:
            compatible.append(p)
        else:
            reason = r
    if not compatible:
        return [], True, reason

    candidates = [
        Candidate(id=p.id, idle=(p.id not in busy and p.id not in used_this_tick))
        for p in compatible
    ]
    return candidates, True, None


# Every ``PrintQueueEntry`` column is in exactly one of these (a test enforces
# it): carried to a clone, or left for the clone / caller to set.
CLONE_COPIED = (
    "created_by_user_id",
    "model_id",
    "added_at",
    "printer_id",
    "recipe_id",
    "file_id",
    "sliced_file_id",
    "plate",
    "slice_options",
    "ams_mapping",
    "source",
    "slots",
    "print_options",
    "cost_center_id",
    "review_state",
    "reviewed_by",
    "reviewed_at",
    "review_note",
    "scheduled_at",
    "manual_start",
    "require_previous_success",
    "auto_off_after",
    "preheat_override",
    "preheat_chamber_target",
    "batch_id",
    "released_at",
    "released_by_user_id",
)
CLONE_RESET = (
    "id",
    "position",
    "copies",
    "state",
    "slicing_started_at",
    "assigned_printer_id",
    "print_job_id",
    "attempts",
    "last_error",
    "last_log",
    "slice_task_id",
    "reserved_cost",  # moved by ``billing.transfer`` / re-reserved
    "hold_reason",
    "stage",
)


def clone_values(item: PrintQueueEntry) -> dict:
    return {name: getattr(item, name) for name in CLONE_COPIED}


def link_clone_to_project(session: Session, source_id: int, clone_id: int) -> None:
    """A clone of an entry a project queued still belongs to that project."""
    for event in session.scalars(
        select(ProjectEvent).where(
            ProjectEvent.kind == "queue", ProjectEvent.payload["entries"].contains([source_id])
        )
    ):
        payload = event.payload or {}
        event.payload = {**payload, "entries": [*payload["entries"], clone_id]}


def _clone_entry(
    session: Session,
    item: PrintQueueEntry,
    *,
    copies: int,
    state: QueueState,
    position: int | None = None,
) -> PrintQueueEntry:
    """``position=None`` (the extra-printer clones a spread/first_n fanout
    sends to) appends at the end of the queue -- order among those doesn't
    matter, they're dispatched this very tick. ``position`` given (I6: the
    one leftover-copies clone) instead takes exactly ``item``'s own slot,
    densely shifting every entry from there on back by one -- so it keeps
    running ahead of whatever was queued after ``item``, rather than
    getting appended behind it."""
    if position is None:
        position = append_position_sync(session)
    else:
        session.execute(
            update(PrintQueueEntry)
            .where(PrintQueueEntry.position >= position, PrintQueueEntry.id != item.id)
            .values(position=PrintQueueEntry.position + 1)
        )
    clone = PrintQueueEntry(**clone_values(item), copies=copies, state=state, position=position)
    session.add(clone)
    session.flush()
    link_clone_to_project(session, item.id, clone.id)
    return clone


def _resolve_mapping(
    client: Redis, item: PrintQueueEntry, printer_id: int, need: Needs
) -> tuple[list[int], bool]:
    """Stored ``ams_mapping`` if we're sending to the item's ORIGINALLY
    requested printer (the one it was set up against), else a fresh
    ``plan_mapping`` against the printer the dispatcher actually picked."""
    if item.printer_id == printer_id and item.ams_mapping:
        mapping = list(item.ams_mapping)
    else:
        state = read_state_sync(client, printer_id)
        trays = [
            TrayInfo(tray=t["slot"], type=t.get("tray_type"), color=t.get("color"))
            for t in (state or {}).get("trays") or []
        ]
        _, mapping, _ = plan_mapping(need.filaments, trays, None)
    use_ams = any(v not in (sinv.UNMAPPED, sinv.EXTERNAL_SLOT) for v in mapping)
    return mapping, use_ams


def _send_one(
    session: Session,
    settings: Settings,
    client: Redis,
    target: PrintQueueEntry,
    printer_id: int,
    mapping: list[int],
    use_ams: bool,
) -> None:
    target.copies = 1
    opts = target.print_options or {}
    sliced = session.get(File, target.sliced_file_id)
    meta = session.get(BlobMeta, sliced.blob_hash) if sliced is not None else None
    req = PrintRequest(
        file_id=target.sliced_file_id,
        plate=resolve_plate(meta, target.plate or None, 1),
        use_ams=use_ams,
        ams_mapping=mapping,
        bed_levelling=opts.get("bed_levelling", True),
        flow_cali=opts.get("flow_cali", True),
        timelapse=opts.get("timelapse", False),
    )
    try:
        job = create_job_sync(session, settings, client, printer_id, req, target.created_by_user_id)
        target.state = QueueState.DISPATCHED
        target.assigned_printer_id = printer_id
        target.print_job_id = job.id
    except (ValueError, NotSendableError) as exc:
        _bump_attempt(target, str(exc))
    notice = None
    if target.state == QueueState.FAILED:
        notice = _send_failure_payload(session, target, None)
    session.commit()
    if notice is not None:
        events.emit("job_failed", printer_id, notice[1])


def _dispatch(
    session: Session,
    settings: Settings,
    client: Redis,
    item: PrintQueueEntry,
    selected: list[int],
    fanout: Fanout,
    need: Needs,
) -> bool:
    """Copies-split (module docstring): the "sent row" (``item`` itself,
    mutated in place) carries exactly 1 copy on ``selected[0]``; any FURTHER
    selected printers (spread/first_n landing on more than one idle
    printer this tick) each get their own extra dispatched clone; whatever
    copies are left over (not enough idle candidates this tick) become ONE
    more `ready` clone -- pinned back to the SAME printer when ``fanout``
    is SINGLE (it always serializes copies onto one printer), left
    unpinned otherwise so the next tick can spread further.

    M2: nothing is split off unless the PRIMARY send actually succeeded --
    a failed primary send means nothing was sent to any printer yet, so
    ``item`` keeps every one of its original copies for its own retry
    instead of a leftover clone (which would have inherited an arbitrary,
    none-sent copy count) appearing alongside it.
    """

    def hold_model() -> None:
        # Before any queue row: trash and purge lock the model first, then those.
        hold_live_file_sync(session, item.sliced_file_id)

    # What the tick left unflushed goes first, or the lock's autoflush would
    # hold the entry's row while waiting for the model's.
    session.commit()
    hold_model()
    # Re-select under a row lock: the item was read at the top of the tick and
    # may since have been canceled/claimed. Whoever holds the lock sends; the
    # loser skips (the lock is released by _send_one's commit).
    fresh = session.scalars(
        select(PrintQueueEntry)
        .where(PrintQueueEntry.id == item.id, PrintQueueEntry.state == QueueState.READY)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).first()
    if fresh is None:
        session.rollback()
        return False
    original_copies = item.copies
    # P7: the whole reservation posted at enqueue/slice time covers
    # `original_copies` copies -- each clone's own share (`unit *
    # clone.copies`) is handed off via `billing.transfer`, a brand-new
    # reservation against the SAME center rather than carving the amount
    # out of `item`'s own (unchanged) reservation -- conservative
    # double-counting until the original settles (module docstring of
    # `app.services.billing.transfer`).
    unit = item.reserved_cost / original_copies if item.reserved_cost is not None else None
    primary = selected[0]
    mapping, use_ams = _resolve_mapping(client, item, primary, need)
    _send_one(session, settings, client, item, primary, mapping, use_ams)

    if item.state != QueueState.DISPATCHED:
        item.copies = original_copies
        session.commit()
        return False  # failed primary send: nothing was sent

    for printer_id in selected[1:]:
        hold_model()  # the send before committed
        clone = _clone_entry(session, item, copies=1, state=QueueState.READY)
        if unit is not None:
            billing.transfer(session, item, clone, unit * clone.copies)
        m, ua = _resolve_mapping(client, item, printer_id, need)
        _send_one(session, settings, client, clone, printer_id, m, ua)

    remaining = original_copies - len(selected)
    if remaining > 0:
        hold_model()
        # I6: takes `item`'s own slot (densely renumbered), not appended
        # behind whatever else is already queued.
        rest = _clone_entry(
            session, item, copies=remaining, state=QueueState.READY, position=item.position
        )
        if unit is not None:
            billing.transfer(session, item, rest, unit * rest.copies)
        if fanout == Fanout.SINGLE:
            rest.printer_id = primary
        session.commit()
    return True


def queue_target_ids(
    session: Session,
    client: Redis,
    items: Sequence[PrintQueueEntry],
    acl_cache: dict[int | None, dict[int, PrinterAcl]] | None = None,
    memo: dict[int, tuple[set[int], set[int]]] | None = None,
) -> tuple[set[int], set[int]]:
    """``(ready_ids, any_ids)``: printers a READY item could be placed on
    (ignoring busy/idle, via ``_candidate_printers``) and, additionally, the
    printers any WAITING item (not yet sliced -- compatibility unknown) may
    land on. Drives plug wake-up and the auto-off guard."""
    ready: set[int] = set()
    waiting: set[int] = set()
    for item in items:
        if memo is not None and item.id in memo:
            r_ids, w_ids = memo[item.id]
        else:
            r_ids, w_ids = set(), set()
            if item.state == QueueState.READY:
                need = _needs_for_item(session, item)
                if need is not None:
                    recipe = (
                        session.get(PrintRecipe, item.recipe_id)
                        if item.recipe_id is not None
                        else None
                    )
                    cands, _, _ = _candidate_printers(
                        session, client, item, recipe, need, set(), set(), acl_cache
                    )
                    r_ids = {c.id for c in cands}
            elif item.state == QueueState.WAITING:
                stmt = select(Printer.id).where(Printer.maintenance_mode.is_(False))
                if item.printer_id is not None:
                    stmt = stmt.where(Printer.id == item.printer_id)
                w_ids = set(session.scalars(stmt).all())
            if memo is not None:
                memo[item.id] = (r_ids, w_ids)
        ready.update(r_ids)
        waiting.update(w_ids)
    return ready, ready | waiting


def _wake_plugs(
    session: Session,
    settings: Settings,
    client: Redis,
    items: Sequence[PrintQueueEntry],
    acl_cache: dict | None = None,
    memo: dict | None = None,
) -> None:
    """Q7: power on ``auto_on_before_print`` plugs, only for printers a READY
    item may actually be placed on (a powered-off printer never reports idle
    otherwise)."""
    if not any(i.state == QueueState.READY for i in items):
        return
    from app.services.smart_plugs.manager import wake_for_queue

    try:
        ready, _ = queue_target_ids(session, client, items, acl_cache, memo)
        if ready:
            wake_for_queue(session, settings, client, ready)
    except Exception:  # noqa: BLE001 -- a plug failure must never stall dispatch
        session.rollback()


def _housekeeping(
    session: Session,
    settings: Settings,
    client: Redis,
    cfg,
    acl_cache: dict | None = None,
    memo: dict | None = None,
) -> None:
    """T4: bed keep-warm + auto power-off. Both ask "is more work queued for
    this printer?" over the deferred-inclusive queue; a failure here must
    never stall dispatch."""
    if not (cfg.keep_warm_enabled or queue_schedule.has_housekeeping_work(client)):
        return
    try:
        horizon = datetime.now(UTC) + timedelta(minutes=cfg.keep_warm_max_min)
        queued = eligible_queue_items(session, include_deferred=True)
        _, wanted = queue_target_ids(session, client, queued, acl_cache, memo)
        soon = [i for i in queued if i.scheduled_at is None or i.scheduled_at <= horizon]
        _, pending = queue_target_ids(session, client, soon, acl_cache, memo)
        queue_schedule.run_keep_warm(session, client, cfg, pending)
        queue_schedule.process_auto_off(session, settings, client, wanted)
        queue_schedule.prune_housekeeping_set(client)
    except Exception:  # noqa: BLE001
        session.rollback()


def dispatch_once(
    session: Session,
    client: Redis,
    settings: Settings,
    keepalive: Callable[[], bool] | None = None,
) -> dict:
    counts = {"sliced": 0, "sent": 0, "held": 0, "retried": 0, "done": 0, "skipped": 0}
    _reconcile(session, counts, client)
    all_items = eligible_queue_items(session, include_manual=True)
    # Unreleased manual-start entries may slice (so the G-code can be reviewed)
    # but are never sent, woken for, or preheated for.
    manual_held = {i.id for i in all_items if i.manual_start and i.released_at is None}
    items = [i for i in all_items if i.id not in manual_held]
    acl_cache: dict = {}
    memo: dict = {}
    _wake_plugs(session, settings, client, items, acl_cache, memo)
    preheat_cfg = get_preheat_config_sync(session)
    queue_schedule.release_abandoned_preheats(session, client, preheat_cfg, {i.id for i in items})
    _housekeeping(session, settings, client, preheat_cfg, acl_cache, memo)
    busy = _busy_printer_ids(session, client)
    used_this_tick: set[int] = set()

    plate_cache: dict = {}
    for item in all_items:
        if keepalive is not None and not keepalive():
            break  # lost the dispatch lock: stop, another tick owns the queue
        plate_held = (
            item.state == QueueState.WAITING
            and item.last_error == pd.PLATE_NOT_EMPTY
            and item.sliced_file_id is not None
        )
        if item.state == QueueState.WAITING and not plate_held:
            if (
                needs_slice(item)
                and item.sliced_file_id is None
                and counts["sliced"] < SLICES_PER_TICK
                # A sibling plate is already slicing the shared project: wait
                # for it and adopt its result instead of slicing again.
                and not any(
                    sib.state == QueueState.SLICING and sib.sliced_file_id is None
                    for sib in slice_siblings(session, item)
                )
            ):
                from app.tasks.slicing import slice_file

                item.state = QueueState.SLICING
                item.slicing_started_at = datetime.now(UTC)
                session.commit()
                slice_file.delay(item.id)
                counts["sliced"] += 1
            continue

        if item.id in manual_held:
            continue

        if plate_held:
            item.state = QueueState.READY  # plate_gate re-parks it if still occupied
        elif item.state != QueueState.READY:
            continue

        need = _needs_for_item(session, item)
        if need is None:
            continue

        recipe = session.get(PrintRecipe, item.recipe_id) if item.recipe_id is not None else None
        candidates, had_permitted, reason = _candidate_printers(
            session, client, item, recipe, need, busy, used_this_tick, acl_cache
        )
        if not had_permitted:
            item.state = QueueState.HELD
            item.last_error = "no printer access for this item's creator"
            session.commit()
            counts["held"] += 1
            continue
        if not candidates:
            item.last_error = reason
            session.commit()
            continue

        fanout = recipe.fanout if recipe is not None else Fanout.SINGLE
        n = recipe.n if recipe is not None else None
        selected = select_printers(fanout, n, candidates, item.copies)
        if not selected:
            continue

        if queue_schedule.previous_failed(session, item, selected[0]):
            queue_schedule.skip_previous_failed(session, item, selected[0])
            counts["skipped"] += 1
            continue
        printer = session.get(Printer, selected[0])
        if printer is not None and not queue_schedule.preheat_gate(
            session, client, preheat_cfg, item, printer, [f.type for f in need.filaments]
        ):
            used_this_tick.add(selected[0])  # one preheating entry per printer
            continue

        if printer is not None and not plate_gate(session, client, item, printer, plate_cache):
            used_this_tick.add(selected[0])
            continue

        if not _dispatch(session, settings, client, item, selected, fanout, need):
            continue
        used_this_tick.update(selected)
        counts["sent"] += 1

    return counts
