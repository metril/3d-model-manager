"""Archive a finished print job (P2): locate its sliced 3MF (local library
file or the printer's FTPS storage), store the 3MF + plate thumbnail as
content-addressed blobs, and upsert the ``print_archives`` row plus the auto
``prints`` run with its cost."""

from __future__ import annotations

import ftplib
import hashlib
import logging
import tempfile
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import File, Model, Print, PrintArchive, Printer, PrintJob, Revision
from app.models.auth import PrinterAccess
from app.models.enums import (
    ArchiveFetchState,
    ArchiveResult,
    BlobFormat,
    BlobKind,
    PrintResult,
    PrintSource,
)
from app.models.library import Blob
from app.pipeline.slicedmeta import parse_gcode_3mf
from app.printers.connection import connection_from_printer
from app.printers.gcode3mf import NotSendableError, plates_in_gcode_3mf
from app.printers.registry import build_adapter
from app.services import archive_confirm, billing, printer_events, spool_inventory, spoolman
from app.services.app_config import get_app_config_sync
from app.services.archive_lookup import archive_for_job
from app.services.costing import (
    CostRates,
    charged_grams,
    effective_energy_price,
    filament_cost,
    job_energy_kwh,
    price_run,
)
from app.services.derivatives import (
    fetch_blob_to_temp,
    publish_bytes,
    publish_path,
    sha256_file,
)
from app.services.slicer_intake import _find_model_by_name_ci_sync
from app.services.slicer_naming import _safe_basename, model_name_from_filename

logger = logging.getLogger(__name__)

RESULT_TO_PRINT_RESULT = {
    ArchiveResult.COMPLETED: PrintResult.SUCCESS,
    ArchiveResult.FAILED: PrintResult.FAIL,
    ArchiveResult.CANCELED: PrintResult.PARTIAL,
    ArchiveResult.STOPPED: PrintResult.PARTIAL,
}


class ArchiveFetchError(RuntimeError):
    """Transient FTPS failure; raised after the archive row is committed with
    ``fetch_state=error`` so the caller can retry."""


def archive_path(settings: Settings, sha: str, ext: str) -> Path:
    return settings.data_dir / "archives" / sha[:2] / f"{sha}.{ext}"


def _ensure_blob(session: Session, sha: str, size: int, kind: BlobKind, fmt: BlobFormat) -> None:
    from app.services.archive_blobs import lock_existing_blob

    if lock_existing_blob(session, sha) is None:
        session.add(Blob(hash=sha, size=size, kind=kind, format=fmt))
        session.flush()


def _candidate_names(job: PrintJob) -> list[tuple[str, str]]:
    """Ordered (dirs, names) probes for the FTPS search."""
    probes: list[tuple[str, str]] = []
    if job.file_id is not None:
        probes.append(("/cache", f"tdmm-{job.id}.gcode.3mf"))
        return probes
    if job.subtask_name:
        try:
            name = _safe_basename(job.subtask_name)
        except ValueError:
            return probes
        for d in ("/cache", "/"):
            for n in (f"{name}.gcode.3mf", f"{name}.3mf"):
                probes.append((d, n))
    return probes


def _fetch_ftps(settings: Settings, printer: Printer, job: PrintJob, tmp: Path) -> Path | None:
    probes = _candidate_names(job)
    if not probes:
        return None
    conn = connection_from_printer(settings, printer)
    adapter = build_adapter(printer.kind, conn)
    try:
        listings: dict[str, list[str]] = {}
        for d, n in probes:
            if d not in listings:
                listings[d] = adapter.list_dir(d)
            if n in listings[d]:
                dest = tmp / "remote.gcode.3mf"
                remote = f"{d.rstrip('/')}/{n}"
                try:
                    adapter.download_file(remote, dest)
                except FileNotFoundError:
                    continue
                return dest
        return None
    except (OSError, ftplib.Error, NotImplementedError) as e:
        raise OSError(str(e).replace(conn.access_code, "***") or type(e).__name__) from e
    finally:
        adapter.close()


def _locate(
    session: Session, settings: Settings, printer: Printer | None, job: PrintJob, tmp: Path
) -> Path | None:
    if job.file_id is not None:
        f = session.get(File, job.file_id)
        if f is not None:
            try:
                return fetch_blob_to_temp(session, settings, f.blob_hash, tmp, ".gcode.3mf")
            except LookupError:
                pass
    if printer is None:
        return None
    return _fetch_ftps(settings, printer, job, tmp)


def _resolve_model(
    session: Session, job: PrintJob, sha: str | None
) -> tuple[int | None, int | None]:
    file: File | None = None
    if job.file_id is not None:
        file = session.get(File, job.file_id)
    elif sha is not None:
        file = session.scalars(
            select(File).where(File.blob_hash == sha).order_by(File.id).limit(1)
        ).first()
    if file is not None:
        rev = session.get(Revision, file.revision_id)
        if rev is not None:
            return rev.model_id, rev.id
    if job.file_id is None and job.subtask_name:
        try:
            name = model_name_from_filename(job.subtask_name)
        except ValueError:
            return None, None
        if name:
            model = _find_model_by_name_ci_sync(session, name)
            if model is not None:
                return model.id, None
    return None, None


def _printer_groups(session: Session, printer_id: int) -> frozenset[int]:
    return frozenset(
        session.scalars(
            select(PrinterAccess.group_id).where(PrinterAccess.printer_id == printer_id)
        )
    )


def _find_same_print(
    session: Session,
    sha: str,
    plate: int | None,
    job_id: int,
    owner_id: int | None,
    printer_id: int,
) -> PrintArchive | None:
    """The archive already holding this exact file (3MF content hash) + plate,
    owned by the same user on a printer the same groups can see (anything else
    gets its own archive). The row is locked so concurrent same-file archiving
    serializes on the run_count / photos rollover."""
    stmt = select(PrintArchive).where(
        PrintArchive.archive_blob == sha, PrintArchive.print_job_id != job_id
    )
    stmt = stmt.where(
        PrintArchive.plate.is_(None) if plate is None else PrintArchive.plate == plate
    )
    stmt = stmt.where(
        PrintArchive.created_by_user_id.is_(None)
        if owner_id is None
        else PrintArchive.created_by_user_id == owner_id
    )
    if printer_id is None:
        return None
    acl = _printer_groups(session, printer_id)
    for cand in session.scalars(
        stmt.order_by(PrintArchive.id).with_for_update(of=PrintArchive)
    ).all():
        cj = session.get(PrintJob, cand.print_job_id)
        if (
            cj is not None
            and cj.printer_id is not None  # a deleted printer matches no other
            and _printer_groups(session, cj.printer_id) == acl
        ):
            return cand
    return None


def _is_newer(session: Session, job_id: int, than: PrintJob) -> bool:
    other = session.get(PrintJob, job_id)
    if other is None:
        return False
    return (other.created_at, other.id) > (than.created_at, than.id)


def _keep_as_photos(
    session: Session, arc: PrintArchive, snapshot: str | None, timelapse: str | None, stamp: str
) -> None:
    """Keep one run's snapshot/timelapse reachable among the archive photos."""
    kept = list(arc.photos or [])
    for blob, kind, ext in ((snapshot, "photo", "jpg"), (timelapse, "timelapse", None)):
        if not blob:
            continue
        if ext is None:
            row = session.get(Blob, blob)
            ext = "avi" if row is not None and row.format == BlobFormat.AVI else "mp4"
        kept.append(
            {
                "filename": f"run{arc.run_count}-{kind}.{ext}",
                "blob": blob,
                "kind": kind,
                "uploaded_by": None,
                "at": stamp,
            }
        )
    arc.photos = kept


def _append_run(session: Session, arc: PrintArchive, job: PrintJob) -> None:
    """Make ``job`` the latest run of ``arc``. The per-run archive columns
    (print job, result, media, verdict) roll over to the new run; the previous
    run's snapshot/timelapse stay reachable as archive photos."""
    prev = session.scalars(select(Print).where(Print.print_job_id == arc.print_job_id)).first()
    if prev is not None and prev.archive_id is None:
        prev.archive_id = arc.id
    stamp = (arc.verdict_at or datetime.now(UTC)).isoformat()
    _keep_as_photos(session, arc, arc.snapshot_blob, arc.timelapse_blob, stamp)
    arc.print_job_id = job.id
    arc.run_count += 1
    arc.snapshot_blob = None
    arc.timelapse_blob = None
    arc.timelapse_frames = None
    arc.timelapse_layers = None
    arc.media_note = None
    arc.fetch_error = None
    arc.confirm_requested = False
    arc.confirm_token = None
    arc.confirm_token_used_at = None
    arc.confirm_expires_at = None
    arc.user_verdict = None
    arc.user_verdict_source = None
    arc.verdict_at = None
    arc.verdict_by_user_id = None
    arc.result_override = None
    session.flush()


def archive_job(
    session: Session, settings: Settings, print_job_id: int, result: ArchiveResult
) -> PrintArchive:
    # The fetched 3MF stays on disk (never read whole) for the function's life.
    with tempfile.TemporaryDirectory(prefix="tdmm-arc-") as td:
        return _archive_job(session, settings, print_job_id, result, Path(td))


def _archive_job(
    session: Session,
    settings: Settings,
    print_job_id: int,
    result: ArchiveResult,
    workdir: Path,
) -> PrintArchive:
    job = session.get(PrintJob, print_job_id)
    if job is None:
        raise LookupError(f"print job {print_job_id} not found")
    if job.archive_dismissed_at is not None:
        raise LookupError(f"print job {print_job_id} was deleted")
    # None = deleted since the print ended: archive what the library holds.
    printer = None
    if job.printer_id is not None:
        printer = session.get(Printer, job.printer_id)
        if printer is None:
            raise LookupError(f"printer {job.printer_id} not found")
    printer_name = printer.name if printer else job.printer_name

    arc = session.scalars(select(PrintArchive).where(PrintArchive.print_job_id == job.id)).first()
    if arc is not None and printer is None:
        # Nothing left to refetch, and redoing it would drop the spool charges
        # (the slot assignments went with the printer).
        return arc
    if arc is None:
        # Redelivery of a job whose archive was already repointed at a later
        # reprint: its run exists, nothing more to do.
        folded = archive_for_job(session, job.id)
        if folded is not None:
            return folded
    is_new = arc is None
    # The archive of a later run of the same file, which this older job joins
    # without becoming its latest result.
    newer: PrintArchive | None = None
    if arc is None:
        # Added to the session only once we know no existing archive of the
        # same file+plate absorbs this job as a new run.
        arc = PrintArchive(
            print_job_id=job.id, result=result, fetch_state=ArchiveFetchState.PENDING
        )
    arc.result = result
    arc.created_by_user_id = job.created_by_user_id

    data: Path | None = None
    fetch_exc: OSError | None = None
    try:
        data = _locate(session, settings, printer, job, workdir)
    except OSError as e:
        fetch_exc = e

    est: list[dict] = []
    sha: str | None = None
    plate_no = job.plate
    if fetch_exc is not None:
        arc.fetch_state = ArchiveFetchState.ERROR
        arc.fetch_error = str(fetch_exc)
    elif data is None:
        arc.fetch_state = ArchiveFetchState.MISSING
        arc.fetch_error = None
    else:
        sha = sha256_file(data)
        try:
            meta = parse_gcode_3mf(data)
            if plate_no is None:
                plate_no = plates_in_gcode_3mf(data)[0]
        except (zipfile.BadZipFile, NotSendableError) as e:
            # Permanent: the file will never parse, so record and don't retry.
            sha = None
            arc.fetch_state = ArchiveFetchState.ERROR
            arc.fetch_error = f"unreadable 3MF: {e}"[:500]
        else:
            retried_first = (
                not is_new
                and arc.run_count == 1
                and arc.fetch_state == ArchiveFetchState.ERROR
                and arc.archive_blob is None
            )
            if is_new or retried_first:
                existing = _find_same_print(
                    session, sha, plate_no, job.id, job.created_by_user_id, job.printer_id
                )
                if existing is not None:
                    carried = (arc.snapshot_blob, arc.timelapse_blob)
                    if not is_new:
                        # The earlier failed-fetch sibling folds into `existing`.
                        session.delete(arc)
                        session.flush()
                    if _is_newer(session, existing.print_job_id, job):
                        newer = existing
                        newer.run_count += 1
                        _keep_as_photos(session, newer, *carried, datetime.now(UTC).isoformat())
                        # Scratch row for this run's figures; never stored.
                        arc = PrintArchive(print_job_id=job.id, result=result)
                        is_new = False
                    else:
                        _append_run(session, existing, job)
                        existing.snapshot_blob, existing.timelapse_blob = carried
                        arc, is_new = existing, False
                    arc.result = result
                    arc.created_by_user_id = job.created_by_user_id
            publish_path(data, archive_path(settings, sha, "gcode.3mf"))
            _ensure_blob(session, sha, data.stat().st_size, BlobKind.SLICED, BlobFormat.GCODE_3MF)
            arc.archive_blob = sha
            plate = next((x for x in meta.plates if x["index"] == plate_no), None)
            if plate is not None:
                mapping = job.ams_mapping
                for i, f in enumerate(plate["filaments"]):
                    # Pre-P5 meta parsed before `filament_id` existed carries
                    # none -- fall back to the 1-based plate position, same
                    # convention `print_plan`'s `needs`/`by_filament_id` use.
                    fid = f["filament_id"] if f.get("filament_id") is not None else i + 1
                    row = {
                        "slot": i,
                        "filament_id": fid,
                        "type": f["type"],
                        "color": f["color"],
                        "grams": f["used_g"],
                        "meters": f["used_m"],
                    }
                    tray_val: int | None = None
                    if isinstance(mapping, list):
                        if 0 <= fid - 1 < len(mapping):
                            tray_val = mapping[fid - 1]
                        elif i < len(mapping):
                            tray_val = mapping[i]
                    if tray_val is not None and tray_val != -1:
                        row["tray"] = tray_val
                    est.append(row)
                thumb = plate.get("thumbnail_file")
                if thumb:
                    with zipfile.ZipFile(data) as zf:
                        if thumb in zf.namelist():
                            tb = zf.read(thumb)
                            tsha = hashlib.sha256(tb).hexdigest()
                            publish_bytes(tb, archive_path(settings, tsha, "png"))
                            _ensure_blob(session, tsha, len(tb), BlobKind.IMAGE, BlobFormat.PNG)
                            arc.thumbnail_blob = tsha
            meta_dict = asdict(meta)
            meta_dict.pop("plates", None)
            arc.slicer_meta = meta_dict
            arc.fetch_state = ArchiveFetchState.DONE
            arc.fetch_error = None

    if is_new:
        session.add(arc)
    arc.plate = plate_no
    arc.est_filament = est
    model_id, revision_id = _resolve_model(session, job, sha)
    if model_id is None and arc.model_id is not None:
        # Keep a manual link across a same-file merge or a fetch retry.
        model_id, revision_id = arc.model_id, arc.revision_id
    arc.model_id = model_id
    arc.revision_id = revision_id
    if model_id is not None and newer is None:
        from app.services import archive_sources

        try:
            with session.begin_nested():
                archive_sources.link_from_model(session, settings, arc)
        except Exception:
            logger.exception("source link failed for job %s", job.id)
    duration_s: int | None = None
    if job.started_at and job.finished_at:
        duration_s = int((job.finished_at - job.started_at).total_seconds())
    arc.duration_s = duration_s

    cfg = get_app_config_sync(session, settings)
    usages = spool_inventory.record_job_usage(session, job, est, result)

    grams = [e["grams"] for e in est if e["grams"] is not None]
    est_g = sum(grams) if grams else None
    filament_g = charged_grams(
        est_g,
        result,
        layer=job.layer,
        total_layers=job.total_layers,
        progress_pct=job.progress_pct,
    )
    types = list(dict.fromkeys(e["type"] for e in est if e["type"]))
    run = session.scalars(select(Print).where(Print.print_job_id == job.id)).first()
    inserting = run is None
    if run is None:
        run = Print(print_job_id=job.id, source=PrintSource.AUTO)
        session.add(run)
    # Redelivery must not clobber user edits: only write the auto fields when
    # inserting or while they still hold their auto defaults.
    if inserting:
        run.result = RESULT_TO_PRINT_RESULT[result]
    if inserting or run.filament_g is None:
        run.filament_g = filament_g
    if inserting or run.energy_kwh is None:
        run.energy_kwh = job_energy_kwh(job.energy_start_kwh, job.energy_end_kwh)
    energy_price = effective_energy_price(
        cfg.energy_cost_per_kwh, job.energy_price_start, job.energy_price_end
    )
    energy_cost = None if run.energy_kwh is None else round(run.energy_kwh * energy_price, 4)
    cost = price_run(
        filament_g,
        duration_s,
        CostRates.from_config(cfg),
        energy_cost=energy_cost,
        filament_cost=filament_cost(usages, cfg.filament_cost_per_kg),
        wear_per_hour=printer.wear_cost_per_hour if printer else None,
    )
    stored = arc if newer is None else newer
    session.flush()  # `stored.id` for the run link
    run.archive_id = stored.id
    run.printer_id = job.printer_id
    run.started_at = job.started_at
    run.finished_at = job.finished_at
    run.model_id = model_id
    run.created_by_user_id = job.created_by_user_id
    run.printer_name = printer_name
    run.filament = ", ".join(types) or None
    run.duration_min = round(duration_s / 60) if duration_s is not None else None
    run.printed_at = job.finished_at or datetime.now(UTC)
    if inserting or run.total_cost is None:
        run.filament_cost = cost.filament_cost
        run.machine_cost = cost.machine_cost
        run.energy_cost = cost.energy_cost
        run.wear_cost = cost.wear_cost
        run.total_cost = cost.total_cost
    if inserting and model_id is not None:
        model = session.get(Model, model_id)
        if model is not None:
            model.print_count += 1
    session.flush()  # so `run.id` exists for `settle_job`'s `charge(print_id=run.id)`
    billing.settle_job(session, job, run)
    if newer is None:
        try:
            archive_confirm.request_confirm(session, settings, arc, job, printer_name or "Printer")
        except Exception:
            logger.exception("confirm request failed for job %s", job.id)
    session.commit()
    if job.printer_id is not None:
        printer_events.notify_url(settings.redis_url, job.printer_id)  # spool usage / low_stock
    # Q9: after the commit; push_usages sends only the delta vs. what was
    # already pushed for this job, so a redelivery can't double-debit.
    spoolman.push_usages(session, job.id, usages)
    _notify_low_stock(job.printer_id, usages)
    if fetch_exc is not None:
        raise ArchiveFetchError(str(fetch_exc)) from fetch_exc
    return stored


def mark_archive_error(
    session: Session, print_job_id: int, result: ArchiveResult, message: str
) -> None:
    """Record a non-retried failure (e.g. task time limit) on the archive row."""
    session.rollback()
    job = session.get(PrintJob, print_job_id)
    if job is None or job.archive_dismissed_at is not None:
        return  # the run was deleted on purpose: don't re-create its archive
    arc = session.scalars(
        select(PrintArchive).where(PrintArchive.print_job_id == print_job_id)
    ).first()
    if arc is None:
        arc = PrintArchive(print_job_id=print_job_id, result=result)
        session.add(arc)
    arc.fetch_state = ArchiveFetchState.ERROR
    arc.fetch_error = message
    session.commit()


def _notify_low_stock(printer_id: int | None, usages: list) -> None:
    """Q6: emit ``filament_low`` for each spool this job pushed under its
    low-stock threshold (crossing only, so a redelivery doesn't re-notify)."""
    try:
        from app.services.notify.events import emit

        for spool, grams in usages:
            if spool is None or not spool_inventory.is_low_stock(spool):
                continue
            if spool_inventory.remaining_g(spool) + grams < spool.low_stock_g:
                continue  # was already low before this job
            emit(
                "filament_low",
                printer_id,
                {
                    "spool_id": spool.id,
                    "spool_name": " ".join(
                        x for x in (spool.brand, spool.material_type, spool.color_name) if x
                    ),
                    "remaining_g": round(max(spool_inventory.remaining_g(spool), 0)),
                },
            )
    except Exception:
        pass
