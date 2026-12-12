"""The maintenance scheduler: one beat gate + one run task (see
``app.services.schedules`` for the rules). Internal ticks (queue dispatch,
notification delivery, pollers, reapers) are NOT jobs here; they stay fixed."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.config import get_settings
from app.services import schedules
from app.services.redis_pool import get_sync_redis
from app.tasks import base
from app.tasks.celery_app import celery_app

log = logging.getLogger(__name__)
GATE_INTERVAL_S = 30
GATE_TASK = "app.tasks.schedules.gate"
RUN_TASK = "app.tasks.schedules.run_job"


def _blob_sweep(s, settings) -> str:
    from app.services import blob_sweep

    res = blob_sweep.run_locked(s, settings)
    return "already running" if res is None else f"removed {res.deleted}"


def _call(path: str, name: str):
    def run(s, settings) -> str:
        import importlib

        out = getattr(importlib.import_module(path), name)()
        return "" if out is None else str(out)[:300]

    return run


def _updates(s, settings) -> str:
    from app.services import updates

    return str(updates.check(s, settings))[:300]


def _spoolman(s, settings) -> str:
    from app.services import spoolman

    return str(spoolman.reconcile(s))[:300]


RUNNERS = {
    "blob_sweep": _blob_sweep,
    "trash_purge": _call("app.tasks.trash", "purge_expired"),
    "archive_purge": _call("app.tasks.archive", "purge"),
    "sensors_prune": _call("app.tasks.sensors", "prune"),
    "obico_prune": _call("app.tasks.obico", "prune"),
    "billing_recompute": _call("app.tasks.billing", "recompute_balances"),
    "updates_check": _updates,
    "firmware_check": _call("app.tasks.firmware", "check_firmware"),
    "stock_forecast": _call("app.tasks.stock_forecast", "check_alerts"),
    "spoolman_reconcile": _spoolman,
}
RETRY_DELAY_S = 15
MAX_BUSY_RETRIES = 240  # about an hour of waiting for a busy lock


def limits(job_id: str) -> dict:
    j = schedules.BY_ID[job_id]
    return {"soft_time_limit": j.soft_s, "time_limit": j.hard_s}


def send_run(job_id: str, slot: str, manual: bool, attempt: int = 0, **kw) -> None:
    celery_app.send_task(RUN_TASK, args=[job_id, slot, manual, attempt], **limits(job_id), **kw)


def _publish(job_id: str):
    def send(slot: str) -> None:
        send_run(job_id, slot, False, expires=24 * 3600)

    return send


@celery_app.task(name=GATE_TASK, soft_time_limit=25, time_limit=28)
def gate() -> str | None:
    """Claim and publish the most overdue due job (at most one per tick)."""
    settings = get_settings()
    now = datetime.now(UTC)
    with base.sync_session() as s:
        try:
            schedules.ensure_rows(s, now)
        except Exception:  # noqa: BLE001
            log.exception("schedules: could not arm rows")
            s.rollback()
        schedules.keep_armed(s, settings, now)
        for _, job in schedules.most_overdue(s, settings, now, is_running):
            try:
                if schedules.claim(s, settings, job, now, _publish(job.id), is_running):
                    return job.id
            except Exception:  # noqa: BLE001 -- e.g. broker down: slot stays due
                log.exception("schedules: could not start %s", job.id)
                s.rollback()
    return None


def lock_key(job_id: str) -> str:
    return schedules.RUN_LOCK_PREFIX + job_id


def is_running(job_id: str) -> bool:
    try:
        return bool(get_sync_redis(get_settings().redis_url).exists(lock_key(job_id)))
    except Exception:  # noqa: BLE001
        return False


@celery_app.task(name=RUN_TASK)
def run_job(job_id: str, slot: str = "", manual: bool = False, attempt: int = 0) -> str | None:
    job = schedules.BY_ID.get(job_id)
    runner = RUNNERS.get(job_id)
    if job is None or runner is None:
        log.error("schedules: unknown job %s", job_id)
        return None
    settings = get_settings()
    scheduled = not manual
    try:
        with schedules.job_lock(settings, job_id):
            return _run_locked(job, runner, settings, slot, scheduled)
    except schedules.JobBusy:
        if manual:  # the API already answered 409; a race just drops the request
            return None
        # Never consume the slot just because the lock is busy: wait and retry.
        # A real duplicate of a finished slot still stops at ``done_slot``.
        with base.sync_session() as s:
            if schedules.read_row(s, job).get("done_slot") == slot:
                return None
            if attempt >= MAX_BUSY_RETRIES:
                msg = "still running; this scheduled run could not start"
                schedules.finish_run(
                    s,
                    job,
                    slot,
                    datetime.now(UTC),
                    "error",
                    msg,
                    scheduled=True,
                    consume=False,
                    clear_running=False,  # the run that is still active keeps its marker
                )
                return None
        send_run(job_id, slot, False, attempt + 1, countdown=RETRY_DELAY_S)
        return None


def _run_locked(job, runner, settings, slot: str, scheduled: bool) -> str | None:
    now = datetime.now(UTC)
    kind = "scheduled" if scheduled else "manual"
    log.info("schedules: starting %s (%s, slot %s)", job.id, kind, slot)
    with base.sync_session() as s:
        if scheduled and not schedules.begin_run(s, job, slot, now):
            return None
        if not scheduled:
            schedules.begin_run(s, job, "", now)
        cfg = schedules.parse_cfg(job, schedules.read_row(s, job), s, settings)
    status, result = "ok", ""
    if job.deleting and cfg.problems:
        # Never delete on settings that cannot be read as written.
        status, result = "error", "invalid settings, nothing was run: " + "; ".join(cfg.problems)
    elif scheduled and not cfg.enabled:
        status, result = "skipped", "turned off"
    else:
        try:
            with base.sync_session() as s:
                result = runner(s, settings)
        except Exception as e:  # noqa: BLE001 -- recorded, never blocks other jobs
            log.exception("schedules: %s failed", job.id)
            status, result = "error", f"{type(e).__name__}: {e}"
    with base.sync_session() as s:
        schedules.finish_run(s, job, slot, datetime.now(UTC), status, result, scheduled=scheduled)
    log.info("schedules: finished %s status=%s result=%s", job.id, status, result[:120])
    return result if status != "skipped" else None
