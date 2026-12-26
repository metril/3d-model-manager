"""Send-to-printer flow (SPEC "Printer integration"; RESEARCH §4). io queue.
Validate .gcode.3mf -> preflight state ∈ {IDLE,FINISH,FAILED} -> FTPS upload
-> project_file. Decrypts the access code HERE (worker) only; every failure
marks the print_jobs row FAILED with an actionable message.

Both CRITICAL invariants are re-checked HERE, authoritatively, regardless of
what the API's fast pre-checks already found (closing the TOCTOU between the
API request and this task actually running):

- bare-``.gcode``/no-plate-gcode reject: ``gcode3mf.assert_plate_available``
  opens the REAL archive bytes fetched from storage and requires the
  requested plate's ``Metadata/plate_N.gcode`` to be physically present --
  it never trusts the blob's ``format`` label.
- preflight gate: ``read_state_sync``/``preflight_ok`` are re-read at the
  moment of sending, not carried over from the API's own read.

In both cases the failure happens BEFORE ``build_adapter``/
``upload_file`` are ever reached, so a rejected job never touches the
printer.
"""

from __future__ import annotations

import contextlib
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import redis
from sqlalchemy import func, select, update

from app.config import Settings, get_settings
from app.models import Blob, File, Model, Printer, PrintJob, PrintQueueEntry, Revision
from app.models.enums import TRASH_HOLD, PrintJobState, QueueState
from app.printers import gcode3mf, pause_eta
from app.printers.bambu import safe_subtask_name
from app.printers.base import PrinterConnection, PrintSpec, request_command_sync
from app.printers.connection import connection_from_printer
from app.printers.registry import build_adapter
from app.services import derivatives, kprofiles
from app.services.events import publish_print_job_event_sync
from app.services.library import get_live_file_sync
from app.services.printer_state import preflight_ok, read_state_sync
from app.services.redis_pool import get_sync_redis
from app.tasks import base
from app.tasks.celery_app import celery_app


class SendError(RuntimeError):
    """Actionable send-flow failure surfaced on the print_jobs row."""


START_WAIT_S = 15.0  # printerd's reply wait (REPLY_WAIT_S) plus headroom


def _start_via_printerd(client, printer_id: int, spec: PrintSpec) -> None:
    """Ask printerd (which holds the live MQTT session) to publish the
    ``project_file`` start for the file just uploaded."""
    res = request_command_sync(
        client,
        printer_id,
        "project_start",
        {
            "remote_name": spec.remote_name,
            "subtask_name": spec.subtask_name,
            "plate": spec.plate,
            "use_ams": spec.use_ams,
            "ams_mapping": list(spec.ams_mapping),
            "bed_levelling": spec.bed_levelling,
            "flow_cali": spec.flow_cali,
            "timelapse": spec.timelapse,
        },
        START_WAIT_S,
    )
    if res.get("code") == "no_printerd":
        raise SendError("printerd is not running for this printer")
    if not res.get("ok"):
        raise SendError(str(res.get("message") or res.get("code") or "printer start failed"))


def _scrub(exc: Exception, conn: PrinterConnection | None) -> str:
    """``job.printer_error`` is exposed verbatim over the API (``PrintJobOut``)
    -- an adapter exception (bambulabs_api/ftplib/paho) could echo the
    plaintext access code back in its message (e.g. an FTPS auth-failure
    string). Defensively redact any occurrence of the decrypted code before
    it's ever persisted, without touching the rest of the actionable detail.
    ``conn`` is ``None`` when the failure happened while decrypting the
    access code itself (see ``connection_from_printer`` below) -- there is no
    plaintext code to redact in that case.
    """
    message = str(exc)
    if conn is not None and conn.access_code and conn.access_code in message:
        return message.replace(conn.access_code, "***")
    return message


_LIVE_STATES = (PrintJobState.QUEUED, PrintJobState.UPLOADING, PrintJobState.STARTING)


def _set_job_state(
    settings: Settings,
    print_job_id: int,
    state: PrintJobState,
    *,
    error: str | None = None,
    expect: tuple[PrintJobState, ...] = _LIVE_STATES,
    print_error_at_send: int | None = None,
    subtask_name: str | None = None,
) -> bool:
    """Forward-only compare-and-set: the row moves to ``state`` only while it
    is still in one of ``expect`` (default: the not-yet-printing states), so a
    concurrent cancel/finish is never overwritten. Returns whether it moved."""
    values: dict = {"state": state.value}
    if error is not None:
        values["printer_error"] = error
    if state in (PrintJobState.FAILED, PrintJobState.CANCELED):
        values["finished_at"] = datetime.now(UTC)
    if state == PrintJobState.STARTING:
        # printerd may already have moved the row to STARTING (a PREPARE poll
        # during the reply wait): fill the send-time facts only where missing.
        values["starting_at"] = func.coalesce(PrintJob.starting_at, datetime.now(UTC))
        if print_error_at_send is not None:
            values["print_error_at_send"] = func.coalesce(
                PrintJob.print_error_at_send, print_error_at_send
            )
        if subtask_name:
            values["subtask_name"] = subtask_name
    with base.sync_session() as s:
        printer_id = s.execute(
            update(PrintJob)
            .where(PrintJob.id == print_job_id, PrintJob.state.in_([e.value for e in expect]))
            .values(**values)
            .returning(PrintJob.printer_id)
        ).scalar_one_or_none()
        s.commit()
    if printer_id is None:
        return False
    publish_print_job_event_sync(
        settings.redis_url, print_job_id=print_job_id, printer_id=printer_id, state=state.value
    )
    return True


@celery_app.task(name="app.tasks.printing.send_to_printer", soft_time_limit=900, time_limit=960)
def send_to_printer(print_job_id: int, options: dict) -> None:
    settings = get_settings()
    client = get_sync_redis(settings.redis_url)
    try:
        _send_to_printer(settings, client, print_job_id, options)
    finally:
        client.close()


def _send_to_printer(
    settings: Settings, client: redis.Redis, print_job_id: int, options: dict
) -> None:
    # Claim the job (acks_late redelivery / a cancel that landed first -> no-op).
    if not _set_job_state(
        settings, print_job_id, PrintJobState.UPLOADING, expect=(PrintJobState.QUEUED,)
    ):
        return
    with base.sync_session() as s:
        job = s.get(PrintJob, print_job_id)
        if job is None:
            return
        printer = s.get(Printer, job.printer_id)
        file = s.get(File, job.file_id)
        if printer is None or file is None:
            _set_job_state(
                settings, print_job_id, PrintJobState.FAILED, error="printer or file missing"
            )
            return
        if get_live_file_sync(s, file.id) is None:
            # The model was trashed after this job was queued/dispatched:
            # never send it. Hold the originating queue entry for the user.
            for entry in s.scalars(
                select(PrintQueueEntry).where(PrintQueueEntry.print_job_id == print_job_id)
            ):
                entry.state = QueueState.HELD
                entry.hold_reason = TRASH_HOLD
                entry.last_error = "model in trash"
            s.commit()
            _set_job_state(settings, print_job_id, PrintJobState.FAILED, error="model in trash")
            return
        blob = s.get(Blob, file.blob_hash)
        printer_id, kind = printer.id, printer.kind
        blob_hash = blob.hash
        model_name = s.scalar(
            select(Model.name)
            .join(Revision, Revision.model_id == Model.id)
            .where(Revision.id == file.revision_id)
        )
        job_subtask_set = bool(job.subtask_name)
        subtask = job.subtask_name or model_name or file.rel_path
    conn: PrinterConnection | None = None
    try:
        # Decrypt HERE, inside the try: a rotated/corrupted Fernet key raises
        # cryptography.fernet.InvalidToken, which must mark the job FAILED
        # like every other send-flow failure rather than escape and leave the
        # row stuck in QUEUED/UPLOADING forever. `conn` stays None on failure
        # so `_scrub` below has nothing to redact (there is no plaintext code
        # to leak -- decrypting it is exactly what failed).
        try:
            conn = connection_from_printer(settings, printer)  # decrypt (worker)
        except Exception as e:
            raise SendError(
                "printer access code could not be decrypted (was the printer key rotated?)"
            ) from e
        state = read_state_sync(client, printer_id)
        if not preflight_ok(state):
            gs = state.get("gcode_state") if state else "unknown"
            raise SendError(
                f"printer not ready (state={gs}); must be IDLE/FINISH/FAILED. "
                "Is printerd running and the printer online and idle?"
            )
        with tempfile.TemporaryDirectory() as tmp, base.sync_session() as s2:
            # Workstream C task C2: resolves the specific verified File's own
            # backend internally (a blob can have verified copies on more
            # than one backend) rather than a caller-supplied default.
            path = derivatives.fetch_blob_to_temp(s2, settings, blob_hash, Path(tmp), ".gcode.3mf")
            try:
                gcode3mf.assert_plate_available(path, options["plate"])
                pause_points = pause_eta.pause_points_from_3mf(path, options["plate"])
                plates = gcode3mf.plates_in_gcode_3mf(path)
            except gcode3mf.NotSendableError as e:
                raise SendError(str(e)) from e
            spec_remote = f"tdmm-{print_job_id}.gcode.3mf"
            multi = not job_subtask_set and len(plates) > 1
            # Always capped: a long model name must not be rejected by printerd.
            subtask = safe_subtask_name(
                subtask, spec_remote, f" \u2013 plate {options['plate']}" if multi else ""
            )
            spec = PrintSpec(
                source_path=path,
                remote_name=f"tdmm-{print_job_id}.gcode.3mf",
                plate=options["plate"],
                subtask_name=subtask,
                use_ams=options["use_ams"],
                ams_mapping=tuple(options["ams_mapping"]),
                bed_levelling=options["bed_levelling"],
                flow_cali=options["flow_cali"],
                timelapse=options["timelapse"],
            )
            # T2: put a lost K-profile selection back before the job starts.
            if kprofiles.has_lost_trays((state or {}).get("trays") or []):
                kprofiles.request_reapply_sync(client, printer_id)
            adapter = build_adapter(kind, conn)
            try:
                # FTPS only: this worker has no MQTT session (never connect()ed).
                adapter.upload_file(spec.remote_name, spec.source_path)
            finally:
                with contextlib.suppress(Exception):
                    adapter.close()
            _start_via_printerd(client, printer_id, spec)
            with contextlib.suppress(Exception):
                pause_eta.store_points(client, printer_id, print_job_id, pause_points)
        _set_job_state(
            settings,
            print_job_id,
            PrintJobState.STARTING,
            expect=(PrintJobState.UPLOADING, PrintJobState.STARTING),
            # The name the printer will report, so a late-appearing print can
            # be matched back to this job.
            subtask_name=safe_subtask_name(spec.subtask_name, spec.remote_name),
            # The printer's error word from the preflight read (before the
            # start command): the same word later is a leftover, not a failure.
            print_error_at_send=int(state.get("print_error") or 0) if state else None,
        )
    except Exception as exc:
        _set_job_state(settings, print_job_id, PrintJobState.FAILED, error=_scrub(exc, conn))
        raise
