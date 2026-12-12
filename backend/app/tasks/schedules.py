"""The maintenance scheduler: one beat gate + one run task (see
``app.services.schedules`` for the rules). Internal ticks (queue dispatch,
notification delivery, pollers, reapers) are NOT jobs here; they stay fixed."""

from __future__ import annotations

import contextlib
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


RUNNERS = {
    "blob_sweep": _blob_sweep,
    "trash_purge": _call("app.tasks.trash", "purge_expired"),
    "archive_purge": _call("app.tasks.archive", "purge"),
    "sensors_prune": _call("app.tasks.sensors", "prune"),
    "obico_prune": _call("app.tasks.obico", "prune"),
    "billing_recompute": _call("app.tasks.billing", "recompute_balances"),
    "updates_check": _call("app.tasks.ops", "updates_check"),
    "firmware_check": _call("app.tasks.firmware", "check_firmware"),
    "stock_forecast": _call("app.tasks.stock_forecast", "check_alerts"),
    "spoolman_reconcile": _call("app.tasks.spoolman", "reconcile"),
}


def _publish(job_id: str):
    def send(slot: str) -> None:
        celery_app.send_task(RUN_TASK, args=[job_id, slot, False], expires=24 * 3600)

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
        for _, job in schedules.most_overdue(s, settings, now):
            try:
                if schedules.claim(s, settings, job, now, _publish(job.id)):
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


@celery_app.task(name=RUN_TASK, soft_time_limit=schedules.BY_ID["backups"].max_run_s + 600)
def run_job(job_id: str, slot: str = "", manual: bool = False) -> str | None:
    job = schedules.BY_ID.get(job_id)
    runner = RUNNERS.get(job_id)
    if job is None or runner is None:
        log.error("schedules: unknown job %s", job_id)
        return None
    settings = get_settings()
    scheduled = not manual
    lock = get_sync_redis(settings.redis_url).lock(lock_key(job_id), timeout=job.max_run_s + 300)
    if not lock.acquire(blocking=False):  # another run (manual or scheduled) is active
        if scheduled:
            with base.sync_session() as s:
                schedules.mark_slot_done(s, job, slot)
        return None
    try:
        with base.sync_session() as s:
            if scheduled and not schedules.begin_run(s, job, slot, datetime.now(UTC)):
                return None
            if manual:
                schedules.begin_run(s, job, "", datetime.now(UTC))
        status, result = "ok", ""
        try:
            with base.sync_session() as s:
                result = runner(s, settings)
        except Exception as e:  # noqa: BLE001 -- recorded, never blocks other jobs
            log.exception("schedules: %s failed", job_id)
            status, result = "error", f"{type(e).__name__}: {e}"
        with base.sync_session() as s:
            schedules.finish_run(
                s, job, slot, datetime.now(UTC), status, result, scheduled=scheduled
            )
        return result
    finally:
        with contextlib.suppress(Exception):
            lock.release()
