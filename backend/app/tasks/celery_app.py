"""The Celery application (SPEC "Processing pipeline"; Task 6 interface
decisions).

Broker + result backend are both ``REDIS_URL``. ``task_acks_late=True``
so a worker that dies mid-task redelivers the message rather than losing it.
Queue ``io`` carries M1's ``store_to_backend`` plus everything else under
``app.tasks``; ``cpu`` (memory-recycled worker pool, per SPEC "Architecture")
is routed by name ahead of time for the CPU-heavy extraction/render tasks
``app.tasks.pipeline`` registers -- Task 2 adds the driver/runner but no real
step bodies yet, so nothing dispatches to ``cpu`` in practice until Tasks 3-6
land.

Worker entrypoint: ``celery -A app.tasks.celery_app worker``.

Tests never hit the broker at all: a session-scoped autouse fixture
(``tests/conftest.py::_celery_eager_mode``) flips ``task_always_eager`` on
this same module-level ``celery_app`` object before any test runs, so
``.delay()``/``.apply_async()`` just run the task body inline.
"""

from celery import Celery
from celery.schedules import crontab
from kombu import Queue

from app.config import get_settings
from app.services.tz import server_tz_name

_settings = get_settings()

celery_app = Celery("tdmm", broker=_settings.redis_url, backend=_settings.redis_url)

# Redelivery window for unacked (acks_late) messages: must exceed the longest
# task or the broker re-queues a still-running task and it runs twice. The
# longest tasks (library scan, bulk relocate/migrate, collection sync) get
# LONG_* limits below the window; everything else is capped much lower.
VISIBILITY_TIMEOUT_S = 6 * 3600
DEFAULT_SOFT_TIME_LIMIT_S = 3600
DEFAULT_TIME_LIMIT_S = 3900
LONG_SOFT_TIME_LIMIT_S = 5 * 3600
LONG_TIME_LIMIT_S = 5 * 3600 + 900

celery_app.conf.update(
    # Crontab entries fire on the server's wall clock (``TZ``). enable_utc stays
    # on so task timestamps, ETA and countdown remain absolute UTC instants.
    timezone=server_tz_name(),
    enable_utc=True,
    broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT_S},
    worker_prefetch_multiplier=1,
    task_soft_time_limit=DEFAULT_SOFT_TIME_LIMIT_S,
    task_time_limit=DEFAULT_TIME_LIMIT_S,
    task_acks_late=True,
    task_default_queue="io",
    task_queues=(Queue("io"), Queue("cpu")),
    # Dict order matters: Celery's router checks patterns in insertion order
    # and takes the first match, so the more specific `pipeline.*` entry
    # (M2's CPU-heavy extraction/render tasks) must come before the general
    # `app.tasks.*` catch-all or every task -- pipeline included -- would
    # always match the catch-all first and land on `io`.
    task_routes={
        "app.tasks.pipeline.*": {"queue": "cpu"},
        # P4 camera plan Task 7: ffmpeg transcode is CPU-heavy like pipeline's
        # extraction/render steps, same reason it needs its own entry ahead
        # of the general catch-all below.
        "app.tasks.media.*": {"queue": "cpu"},
        # P6 Task 5: slicing is CPU-heavy like the two entries above, same
        # reason it needs its own entry ahead of the general catch-all.
        "app.tasks.slicing.*": {"queue": "cpu"},
        "app.tasks.*": {"queue": "io"},
    },
    imports=(
        "app.tasks.ingest",
        "app.tasks.pipeline",
        "app.tasks.scan",
        "app.tasks.migrate",
        "app.tasks.relocate",
        "app.tasks.printing",
        "app.tasks.archive",
        "app.tasks.media",
        "app.tasks.importing",
        "app.tasks.sync_collections",
        "app.tasks.slicer_watch",
        "app.tasks.orcaslicer_exchange",
        "app.tasks.scheduler",
        "app.tasks.slicing",
        "app.tasks.dispatch",
        "app.tasks.billing",
        "app.tasks.home_assistant",
        "app.tasks.spoolman",
        "app.tasks.stock_forecast",
        "app.tasks.sensors",
        "app.tasks.firmware",
        "app.tasks.ops",
        "app.tasks.notify",
        "app.tasks.obico",
        "app.tasks.location_sensors",
        "app.tasks.mail",
        "app.tasks.auth",
        "app.tasks.blobs",
    ),
)

# Round 10 Task 2: scheduled work used to be three independent, OPT-IN beat
# entries -- one per feature -- each gated on its own interval setting being
# read from `Settings` (env) exactly once, here, at process import time.
# Flipping an interval via the new `PUT /settings/app` (DB-backed
# `app.services.app_config`) had no effect until every celery process --
# api, worker, AND beat -- was restarted, since beat's schedule was baked in
# at import.
#
# A single UNCONDITIONAL entry replaces all three: `dispatch_scheduled`
# ticks every `scheduler._CADENCE_S` seconds and, on each tick, re-reads the
# DB-backed `AppConfig` fresh and decides itself which of scan/sync/watch is
# actually due (see `app.tasks.scheduler` for the full arm-and-skip
# rationale). This import must follow `celery_app`'s own creation above --
# `scheduler`'s `@celery_app.task` decorator needs it to already exist.
from app.tasks import scheduler  # noqa: E402

celery_app.conf.beat_schedule = {
    "dispatch-scheduled": {
        "task": "app.tasks.scheduler.dispatch_scheduled",
        "schedule": scheduler._CADENCE_S,
    }
}

# Additive: recovers terminal jobs whose archive enqueue was lost (P2).
celery_app.conf.beat_schedule["archive-sweep"] = {
    "task": "app.tasks.archive.archive_sweep",
    "schedule": 300,
}

# Additive: P6 Task 7's slice-and-dispatch queue, ticked independently of
# the scan/sync/watch cadence above (`dispatch.dispatch_queue` is its own
# no-op-when-disabled + lock-guarded task, same posture as `scheduler
# .dispatch_scheduled`).
from app.tasks import dispatch  # noqa: E402

celery_app.conf.beat_schedule["dispatch-queue"] = {
    "task": "app.tasks.dispatch.dispatch_queue",
    "schedule": dispatch.DISPATCH_INTERVAL_S,
}

from app.tasks import slicing as _slicing  # noqa: E402

celery_app.conf.beat_schedule["slice-job-sweep"] = {
    "task": "app.tasks.slicing.sweep_stuck_slice_jobs",
    "schedule": _slicing.SLICE_SWEEP_INTERVAL_S,
}

# Additive: P7 Task 7's nightly balance recompute -- reconciles
# cost_centers.balance against the ledger and retries any over_budget
# hold (the monthly-cap rollover unhold).
celery_app.conf.beat_schedule["billing-recompute"] = {
    "task": "app.tasks.billing.recompute_balances",
    "schedule": crontab(hour=0, minute=5),
}

# Additive: P8 Task 4's HA REST poller -- writes `ha:alert:*`/`ha:energy:*`
# Redis keys every tick (no-op when HA isn't configured/no links exist).
from app.tasks import home_assistant as _home_assistant  # noqa: E402

celery_app.conf.beat_schedule["ha-poll"] = {
    "task": "app.tasks.home_assistant.poll_ha",
    "schedule": _home_assistant.POLL_INTERVAL_S,
}

# Additive: Q9 Spoolman reconcile (the task itself skips when mode=off).
from app.tasks import spoolman as _spoolman  # noqa: E402

celery_app.conf.beat_schedule["spoolman-reconcile"] = {
    "task": "app.tasks.spoolman.reconcile",
    "schedule": _spoolman.RECONCILE_INTERVAL_S,
}

# Additive: Q8b sensor history -- daily prune of printer_sensor_samples.
from app.tasks import sensors as _sensors  # noqa: E402,F401

celery_app.conf.beat_schedule["sensors-prune"] = {
    "task": "app.tasks.sensors.prune",
    "schedule": crontab(hour=3, minute=15),
}

# Additive: stock forecast reorder / stock-break alerts.
from app.tasks import stock_forecast as _stock_forecast  # noqa: E402,F401

celery_app.conf.beat_schedule["stock-forecast"] = {
    "task": "app.tasks.stock_forecast.check_alerts",
    "schedule": 6 * 3600,
}

from app.tasks import pipeline as _pipeline  # noqa: E402

celery_app.conf.beat_schedule["pipeline-reap-stuck"] = {
    "task": "app.tasks.pipeline.reap_stuck_jobs",
    "schedule": _pipeline.PIPELINE_REAP_INTERVAL_S,
}

# plates / glb-orientation backfills are NOT on beat: they run once per worker
# start (see `app.tasks.startup_backfills`) and self-chain until drained.

# Additive: library trash retention -- daily purge of expired trashed models.
from app.tasks import trash as _trash  # noqa: E402,F401

celery_app.conf.beat_schedule["trash-purge"] = {
    "task": "app.tasks.trash.purge_expired",
    "schedule": crontab(hour=3, minute=45),
}
celery_app.conf.beat_schedule["blob-sweep"] = {
    "task": "app.tasks.blobs.sweep_leftover_blobs",
    "schedule": crontab(hour=4, minute=10),
}
celery_app.conf.beat_schedule["reap-unverified-files"] = {
    "task": "app.tasks.trash.reap_unverified_files",
    "schedule": 600,
}

# Additive: Q5 daily Bambu firmware feed refresh.
from app.tasks import firmware as _firmware  # noqa: E402

celery_app.conf.beat_schedule["firmware-check"] = {
    "task": "app.tasks.firmware.check_firmware",
    "schedule": _firmware.CHECK_INTERVAL_S,
}

# Additive: Q6 notifications -- drain the event queue and flush digests.
from app.tasks import notify as _notify  # noqa: E402

celery_app.conf.beat_schedule["notify-deliver"] = {
    "task": "app.tasks.notify.deliver_pending",
    "schedule": _notify.DRAIN_INTERVAL_S,
}
celery_app.conf.beat_schedule["notify-digest"] = {
    "task": "app.tasks.notify.digest",
    "schedule": 60,
}

# Additive: Q7 ops -- plug poll/auto-off, scheduled-backup gate (the task
# re-reads settings each tick), daily update check.
from app.tasks import ops as _ops  # noqa: E402

celery_app.conf.beat_schedule["beat-tick"] = {
    "task": _ops.BEAT_TICK_TASK,
    "schedule": _ops.BEAT_TICK_INTERVAL_S,
}
celery_app.conf.beat_schedule["plugs-tick"] = {
    "task": "app.tasks.plugs.tick",
    "schedule": _ops.PLUG_INTERVAL_S,
}
celery_app.conf.beat_schedule["drying-tick"] = {
    "task": "app.tasks.drying.tick",
    "schedule": _ops.DRYING_INTERVAL_S,
}
celery_app.conf.beat_schedule["backup-scheduled"] = {
    "task": "app.tasks.backup.scheduled",
    "schedule": _ops.BACKUP_GATE_INTERVAL_S,
}
celery_app.conf.beat_schedule["updates-check"] = {
    "task": "app.tasks.updates.check",
    "schedule": crontab(hour=4, minute=17),
}

# Additive: Q10 Obico -- daily prune of failure_detections (30 days).
from app.tasks import obico as _obico  # noqa: E402,F401

celery_app.conf.beat_schedule["obico-prune"] = {
    "task": "app.tasks.obico.prune",
    "schedule": crontab(hour=3, minute=30),
}

# Additive: T7 archive retention purge (03:30) + hourly confirm-default sweep.
celery_app.conf.beat_schedule["archive-purge"] = {
    "task": "app.tasks.archive.purge",
    "schedule": crontab(hour=3, minute=30),
}
celery_app.conf.beat_schedule["archive-confirm-defaults"] = {
    "task": "app.tasks.archive.confirm_defaults",
    "schedule": crontab(minute=7),
}

# Additive: T6 hourly sweep of expired 2FA ephemeral tokens / email OTP codes.
from app.tasks import auth as _auth  # noqa: E402,F401

celery_app.conf.beat_schedule["auth-sweep-ephemeral"] = {
    "task": "app.tasks.auth.sweep_ephemeral",
    "schedule": 3600,
}


# Server settings (spec "Seed / precedence"): every long-lived process seeds
# the DB-backed `server` + `obico` rows at start (idempotent, ON CONFLICT DO
# NOTHING) and follows `server.log_level` at runtime. Imports are lazy: this
# module is imported by the api process too.
from celery.signals import (  # noqa: E402
    after_setup_logger,
    after_setup_task_logger,
    beat_init,
    task_prerun,
    worker_process_init,
    worker_ready,
)

_level_poller = None


@after_setup_logger.connect
@after_setup_task_logger.connect
def _ship_logs(logger=None, **_: object) -> None:
    """Celery resets the root handlers; re-attach the admin log-viewer feed."""
    from app.logging_config import attach_redis_handler

    attach_redis_handler(None, logger)


def _apply_log_level_now() -> None:
    from app.logging_config import LevelPoller
    from app.tasks import base

    global _level_poller
    _level_poller = LevelPoller(ttl_s=30)
    _level_poller.maybe_apply_sync(base.sync_session)


@worker_process_init.connect
def _on_worker_process_init(**_: object) -> None:
    from app.services.server_config import seed_all_sync_safe

    seed_all_sync_safe()
    _apply_log_level_now()


def _enqueue_update_check() -> None:
    """Refresh the release cache once per deploy (Redis lock), never raises."""
    try:
        from app.services import updates
        from app.services.redis_pool import get_sync_redis

        if updates.claim_check(get_sync_redis(get_settings().redis_url), ttl_s=600):
            celery_app.send_task("app.tasks.updates.check")
    except Exception:
        pass


@worker_ready.connect
def _on_worker_ready(**_: object) -> None:
    from app.tasks.startup_backfills import enqueue_startup_backfills

    enqueue_startup_backfills()
    _enqueue_update_check()


@beat_init.connect
def _on_beat_init(**_: object) -> None:
    # Beat logs little; the level is applied once at start (documented).
    from app.services.server_config import seed_all_sync_safe

    seed_all_sync_safe()
    _apply_log_level_now()


@task_prerun.connect
def _on_task_prerun(**_: object) -> None:
    from app.logging_config import LevelPoller
    from app.tasks import base

    global _level_poller
    if _level_poller is None:
        _level_poller = LevelPoller(ttl_s=30)
    _level_poller.maybe_apply_sync(base.sync_session)


# Additive: T5 storage-location HA sensor poll (no-op without HA/sensors).
from app.tasks import location_sensors as _location_sensors  # noqa: E402

celery_app.conf.beat_schedule["location-sensors-poll"] = {
    "task": "location_sensors.poll",
    "schedule": _location_sensors.POLL_INTERVAL_S,
}

# Beat re-fires every interval whether or not a worker is up: without an
# expiry a backlog of stale ticks floods the queue after an outage. A tick
# older than its own interval is superseded by the next one, so drop it.
for _entry in celery_app.conf.beat_schedule.values():
    _every = _entry.get("schedule")
    if isinstance(_every, int | float) and not isinstance(_every, bool):
        _entry.setdefault("options", {})["expires"] = _every
