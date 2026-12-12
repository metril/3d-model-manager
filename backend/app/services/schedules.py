"""Maintenance-job schedules: one registry, one row per job (``sched:<id>``) in
the ``settings`` store, one beat gate (``app.tasks.schedules``).

Row fields. User-set: ``enabled``, ``days`` (0=Monday..6=Sunday), ``time``
(HH:MM in the app time zone, see ``app.services.tz``), ``every_min``,
``extra`` (own-stored fields such as keep times). Server-managed: ``armed_at``
(last timing change or first sight), ``anchor`` (interval jobs: when the last
run was claimed), ``last_slot`` (the slot handed out), ``done_slot`` (the slot
that finished), ``running`` and ``last_run_at/last_status/last_result``.

Due rules. Daily/weekly: the newest slot at or before now (app zone) is due iff
it is newer than ``last_slot`` and ``armed_at`` -- a missed slot runs once,
however late, never a backlog; saving a timing change, re-enabling, or a zone
change re-arms so an already-past slot never fires. Interval: due once
``max(anchor, armed_at) + every`` has passed. The gate claims the most overdue
job, one per tick, under a row lock and publishes the run before committing
the claim; ``run_job`` skips a slot that already finished, so a lost commit or
a duplicate delivery never runs a slot twice and a failed publish never
consumes one."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Setting
from app.services import archive_settings, ops_settings
from app.services import settings_store as store
from app.services.app_config import get_app_config_sync, set_app_config_sync
from app.services.tz import effective_tz

log = logging.getLogger(__name__)

ALL_DAYS = list(range(7))
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
RUN_LOCK_PREFIX = "tdmm:sched:run:"


def row_key(job_id: str) -> str:
    return f"sched:{job_id}"


@dataclass(frozen=True)
class Field:
    """A retention/keep knob. ``get``/``set`` adapt an existing setting (the
    single source of truth); with none, the value lives in the job's own row."""

    key: str
    unit: str  # days | hours
    lo: int
    hi: int
    default: int
    get: Callable[[Session, Settings], int] | None = None
    set: Callable[[Session, Settings, int], None] | None = None


@dataclass(frozen=True)
class Job:
    id: str
    kind: str  # daily | interval
    time: str = "00:00"
    days: tuple[int, ...] = tuple(ALL_DAYS)
    every_min: int = 0
    min_every: int = 1
    max_every: int = 10080
    always_on: bool = False  # turning it off would break correctness
    fields: tuple[Field, ...] = ()
    enabled_get: Callable[[Session, Settings], bool] | None = None
    enabled_set: Callable[[Session, Settings, bool], None] | None = None
    external: bool = False  # scheduled by its own feature gate (backups)
    max_run_s: int = 3600


# --- adapters to existing settings -------------------------------------------


def _app_field(name: str) -> tuple[Callable, Callable]:
    def get(s: Session, st: Settings) -> int:
        return int(getattr(get_app_config_sync(s, st), name))

    def set_(s: Session, st: Settings, v: int) -> None:
        set_app_config_sync(s, st, get_app_config_sync(s, st).model_copy(update={name: v}))

    return get, set_


def _row_field(key: str, name: str, fallback: dict) -> tuple[Callable, Callable]:
    def get(s: Session, st: Settings) -> int:
        return int({**fallback, **(store.get_value_sync(s, key) or {})}[name])

    def set_(s: Session, st: Settings, v: int) -> None:
        store.put_value_sync(s, key, {**(store.get_value_sync(s, key) or {}), name: v})

    return get, set_


_purge_fb = archive_settings.PurgeConfig().model_dump()
_ops_fb = {
    "backup_enabled": False,
    "backup_interval_hours": 24,
    "backup_retention": 7,
    "update_check_enabled": True,
}
_trash_get, _trash_set = _app_field("trash_retention_days")
_sens_get, _sens_set = _app_field("sensor_history_days")
_purge_age_get, _purge_age_set = _row_field(
    archive_settings.PURGE_KEY, "older_than_days", _purge_fb
)
_purge_on_get, _purge_on_set = _row_field(archive_settings.PURGE_KEY, "enabled", _purge_fb)
_upd_get, _upd_set = _row_field(ops_settings.OPS_KEY, "update_check_enabled", _ops_fb)
_bk_on_get, _bk_on_set = _row_field(ops_settings.OPS_KEY, "backup_enabled", _ops_fb)
_bk_keep_get, _bk_keep_set = _row_field(ops_settings.OPS_KEY, "backup_retention", _ops_fb)
_bk_hours_get, _bk_hours_set = _row_field(ops_settings.OPS_KEY, "backup_interval_hours", _ops_fb)

# Every default equals the former hard-coded beat entry.
JOBS: tuple[Job, ...] = (
    Job("billing_recompute", "daily", "00:05", always_on=True),
    Job(
        "sensors_prune",
        "daily",
        "03:15",
        fields=(Field("days", "days", 1, 3650, 30, _sens_get, _sens_set),),
    ),
    Job(
        "archive_purge",
        "daily",
        "03:30",
        enabled_get=_purge_on_get,
        enabled_set=_purge_on_set,
        fields=(Field("days", "days", 1, 3650, 365, _purge_age_get, _purge_age_set),),
    ),
    Job("obico_prune", "daily", "03:30", fields=(Field("days", "days", 1, 365, 30),)),
    Job(
        "trash_purge",
        "daily",
        "03:45",
        fields=(Field("days", "days", 0, 3650, 30, _trash_get, _trash_set),),
    ),
    Job("blob_sweep", "daily", "04:10", fields=(Field("keep_hours", "hours", 12, 24 * 90, 24),)),
    Job("updates_check", "daily", "04:17", enabled_get=_upd_get, enabled_set=_upd_set),
    Job("firmware_check", "interval", every_min=24 * 60, min_every=60, max_every=7 * 24 * 60),
    Job("stock_forecast", "interval", every_min=6 * 60, min_every=15, max_every=7 * 24 * 60),
    Job("spoolman_reconcile", "interval", every_min=5, min_every=1, max_every=24 * 60),
    Job(
        "backups",
        "interval",
        every_min=24 * 60,
        min_every=60,
        max_every=90 * 24 * 60,
        external=True,
        enabled_get=_bk_on_get,
        enabled_set=_bk_on_set,
        fields=(Field("keep", "days", 1, 365, 7, _bk_keep_get, _bk_keep_set),),
    ),
)
BY_ID = {j.id: j for j in JOBS}


# --- config / state ------------------------------------------------------------


@dataclass
class JobCfg:
    enabled: bool
    days: list[int]
    time: str
    every_min: int
    extra: dict = field(default_factory=dict)


def _int(v, lo: int, hi: int, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default


def parse_cfg(
    job: Job, v: dict | None, s: Session | None = None, st: Settings | None = None
) -> JobCfg:
    """Row -> effective config; any invalid stored value falls back to the job
    default (logged) so maintenance never stops on a bad row."""
    v = v or {}
    days = v.get("days")
    if not (
        isinstance(days, list) and days and all(isinstance(d, int) and 0 <= d <= 6 for d in days)
    ):
        if "days" in v:
            log.warning("schedule %s: invalid days %r, using default", job.id, days)
        days = list(job.days)
    t = v.get("time")
    if not (isinstance(t, str) and _TIME.match(t)):
        if "time" in v:
            log.warning("schedule %s: invalid time %r, using default", job.id, t)
        t = job.time
    if job.kind == "interval":
        if job.external and s is not None:
            every = _bk_hours_get(s, st) * 60
        else:
            every = _int(v.get("every_min"), job.min_every, job.max_every, job.every_min)
    else:
        every = 0
    enabled = v.get("enabled")
    enabled = True if not isinstance(enabled, bool) else enabled
    if job.always_on:
        enabled = True
    extra = {}
    own = v.get("extra") if isinstance(v.get("extra"), dict) else {}
    for f in job.fields:
        if f.get and s is not None:
            try:
                extra[f.key] = f.get(s, st)
                continue
            except Exception:  # noqa: BLE001
                log.warning("schedule %s: cannot read %s", job.id, f.key, exc_info=True)
        extra[f.key] = _int(own.get(f.key), f.lo, f.hi, f.default)
    if job.enabled_get and s is not None:
        try:
            enabled = bool(job.enabled_get(s, st))
        except Exception:  # noqa: BLE001
            log.warning("schedule %s: cannot read enabled", job.id, exc_info=True)
    return JobCfg(enabled, sorted(set(days)), t, every, extra)


def _dt(x) -> datetime | None:
    if not x or not isinstance(x, str):
        return None
    try:
        d = datetime.fromisoformat(x)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _slot_on(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    """Slot instant on a local date: a wall time skipped by spring-forward lands
    just after the gap; a repeated one (fall-back) is the first pass."""
    return datetime(
        day.year, day.month, day.day, int(hhmm[:2]), int(hhmm[3:]), tzinfo=tz
    ).astimezone(UTC)


def latest_slot(cfg: JobCfg, now: datetime, tz: ZoneInfo) -> datetime | None:
    today = now.astimezone(tz).date()
    for back in range(9):
        d = today - timedelta(days=back)
        if d.weekday() in cfg.days:
            slot = _slot_on(d, cfg.time, tz)
            if slot <= now:
                return slot
    return None


def next_slot(cfg: JobCfg, now: datetime, tz: ZoneInfo) -> datetime | None:
    today = now.astimezone(tz).date()
    for fwd in range(9):
        d = today + timedelta(days=fwd)
        if d.weekday() in cfg.days:
            slot = _slot_on(d, cfg.time, tz)
            if slot > now:
                return slot
    return None


def due_info(job: Job, cfg: JobCfg, v: dict, now: datetime, tz: ZoneInfo) -> datetime | None:
    """The instant a pending run was due (also its slot id), or ``None``."""
    if not cfg.enabled or job.external:
        return None
    armed = _dt(v.get("armed_at"))
    if armed is None:
        return None
    if job.kind == "interval":
        base = max(armed, _dt(v.get("anchor")) or armed)
        due = base + timedelta(minutes=cfg.every_min)
        return due if due <= now else None
    slot = latest_slot(cfg, now, tz)
    last = _dt(v.get("last_slot"))
    if slot is None or slot <= armed or (last and slot <= last):
        return None
    return slot


def next_run(
    job: Job, cfg: JobCfg, v: dict, now: datetime, tz: ZoneInfo, s: Session | None = None
) -> datetime | None:
    if not cfg.enabled:
        return None
    if job.external:  # backups: last run + interval (the feature's own gate decides)
        if s is None:
            return None
        from app.models import BackupRun

        last = s.scalar(
            select(BackupRun.created_at)
            .where(BackupRun.status.in_(("running", "ok", "pruned")))
            .order_by(BackupRun.id.desc())
            .limit(1)
        )
        if last is None:
            return now
        last = last if last.tzinfo else last.replace(tzinfo=UTC)
        return max(now, last + timedelta(minutes=cfg.every_min))
    pending = due_info(job, cfg, v, now, tz)
    if pending:
        return pending
    if job.kind == "interval":
        armed = _dt(v.get("armed_at")) or now
        return max(armed, _dt(v.get("anchor")) or armed) + timedelta(minutes=cfg.every_min)
    return next_slot(cfg, now, tz)


# --- persistence ------------------------------------------------------------------


def _fresh(job: Job, now: datetime) -> dict:
    return {"armed_at": now.isoformat()}


def read_row(s: Session, job: Job) -> dict:
    row = s.get(Setting, row_key(job.id))
    return dict(row.value or {}) if row else {}


def ensure_rows(s: Session, now: datetime) -> None:
    """Arm every job seen for the first time (never fires an already-past slot)."""
    have = set(s.scalars(select(Setting.key).where(Setting.key.like("sched:%"))))
    added = False
    for job in JOBS:
        if row_key(job.id) not in have:
            s.add(Setting(key=row_key(job.id), value=_fresh(job, now)))
            added = True
    if added:
        try:
            s.commit()
        except IntegrityError:  # another gate armed them first
            s.rollback()


def _locked(s: Session, job: Job) -> Setting:
    row = s.scalar(select(Setting).where(Setting.key == row_key(job.id)).with_for_update())
    if row is None:
        row = Setting(key=row_key(job.id), value={})
        s.add(row)
        s.flush()
    return row


def most_overdue(s: Session, settings: Settings, now: datetime) -> list[tuple[datetime, Job]]:
    tz = effective_tz(s)
    out = []
    for job in JOBS:
        try:
            v = read_row(s, job)
            due = due_info(job, parse_cfg(job, v, s, settings), v, now, tz)
        except Exception:  # noqa: BLE001 -- one bad job must not block the others
            log.exception("schedule %s: could not evaluate", job.id)
            continue
        if due:
            out.append((due, job))
    return sorted(out, key=lambda x: x[0])


def claim(
    s: Session, settings: Settings, job: Job, now: datetime, publish: Callable[[str], None]
) -> bool:
    """Claim the job's due slot under its row lock. ``publish(slot)`` runs BEFORE
    the commit: if it raises the claim rolls back and the slot stays due."""
    tz = effective_tz(s)
    row = _locked(s, job)
    v = dict(row.value or {})
    cfg = parse_cfg(job, v, s, settings)
    due = due_info(job, cfg, v, now, tz)
    if due is None:
        s.rollback()
        return False
    nv = {**v, "last_slot": due.isoformat()}
    if job.kind == "interval":
        nv["anchor"] = now.isoformat()
    row.value = nv
    try:
        publish(due.isoformat())
        s.commit()
    except Exception:
        s.rollback()
        raise
    return True


def begin_run(s: Session, job: Job, slot: str, now: datetime) -> bool:
    """Mark a run started; ``False`` when this slot already finished."""
    row = _locked(s, job)
    v = dict(row.value or {})
    if slot and v.get("done_slot") == slot:
        s.rollback()
        return False
    row.value = {**v, "running": {"slot": slot, "started_at": now.isoformat()}}
    s.commit()
    return True


def finish_run(
    s: Session, job: Job, slot: str, now: datetime, status: str, result: str, *, scheduled: bool
) -> None:
    row = _locked(s, job)
    v = dict(row.value or {})
    v.pop("running", None)
    v.update(last_run_at=now.isoformat(), last_status=status, last_result=result[:300])
    if scheduled:
        v["done_slot"] = slot
    row.value = v
    s.commit()


def mark_slot_done(s: Session, job: Job, slot: str) -> None:
    row = _locked(s, job)
    row.value = {**(row.value or {}), "done_slot": slot}
    s.commit()


def record_manual(s: Session, job_id: str, status: str, result: str) -> None:
    finish_run(s, BY_ID[job_id], "", datetime.now(UTC), status, result, scheduled=False)


class InvalidSchedule(ValueError):
    pass


def apply_update(
    s: Session, settings: Settings, job: Job, body: dict, now: datetime | None = None
) -> None:
    """Validate and save a partial update (caller commits nothing; we commit).
    Timing changes (enabled off->on, days, time, interval) re-arm the job;
    other edits (keep times) never drop a pending slot."""
    now = now or datetime.now(UTC)
    row = _locked(s, job)
    v = dict(row.value or {})
    old = parse_cfg(job, v, s, settings)
    new = JobCfg(old.enabled, list(old.days), old.time, old.every_min, dict(old.extra))
    if "enabled" in body and body["enabled"] is not None:
        if not isinstance(body["enabled"], bool):
            raise InvalidSchedule("enabled must be true or false")
        if job.always_on and not body["enabled"]:
            raise InvalidSchedule("this job cannot be turned off")
        new.enabled = body["enabled"]
    if body.get("days") is not None:
        d = body["days"]
        if (
            job.kind != "daily"
            or not isinstance(d, list)
            or not d
            or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 6 for x in d)
        ):
            raise InvalidSchedule("days must be a non-empty list of 0 (Monday) to 6 (Sunday)")
        new.days = sorted(set(d))
    if body.get("time") is not None:
        if (
            job.kind != "daily"
            or not isinstance(body["time"], str)
            or not _TIME.match(body["time"])
        ):
            raise InvalidSchedule("time must be HH:MM (24 h)")
        new.time = body["time"]
    if body.get("every_min") is not None:
        e = body["every_min"]
        if (
            job.kind != "interval"
            or not isinstance(e, int)
            or isinstance(e, bool)
            or not job.min_every <= e <= job.max_every
        ):
            raise InvalidSchedule(f"every_min must be {job.min_every} to {job.max_every}")
        new.every_min = e
    fields = {f.key: f for f in job.fields}
    for k, val in (body.get("extra") or {}).items():
        f = fields.get(k)
        if (
            f is None
            or not isinstance(val, int)
            or isinstance(val, bool)
            or not f.lo <= val <= f.hi
        ):
            raise InvalidSchedule(f"{k} is out of range")
        new.extra[k] = val
    own = dict(v.get("extra") or {})
    for k, f in fields.items():
        if k in (body.get("extra") or {}):
            if f.set:
                f.set(s, settings, new.extra[k])
            else:
                own[k] = new.extra[k]
    if job.enabled_set and new.enabled != old.enabled:
        job.enabled_set(s, settings, new.enabled)
    if job.external and new.every_min != old.every_min:
        _bk_hours_set(s, settings, max(1, new.every_min // 60))
    nv = {
        **v,
        "enabled": new.enabled,
        "days": new.days,
        "time": new.time,
        "every_min": new.every_min,
        "extra": own,
    }
    timing_changed = (
        (new.enabled and not old.enabled)
        or new.days != old.days
        or new.time != old.time
        or new.every_min != old.every_min
    )
    if timing_changed:
        nv["armed_at"] = now.isoformat()
        nv.pop("anchor", None)
    row.value = nv
    s.commit()


def rearm_all(s: Session, now: datetime | None = None) -> None:
    """A time-zone change re-arms every job (no already-past slot fires)."""
    now = (now or datetime.now(UTC)).isoformat()
    for row in s.scalars(
        select(Setting)
        .where(Setting.key.like("sched:%"), Setting.key != "sched:tz")
        .with_for_update()
    ):
        row.value = {**(row.value or {}), "armed_at": now}


def keep_hours(s: Session, settings: Settings) -> int:
    job = BY_ID["blob_sweep"]
    return parse_cfg(job, read_row(s, job), s, settings).extra["keep_hours"]


def retention_days(s: Session, settings: Settings, job_id: str) -> int:
    job = BY_ID[job_id]
    return parse_cfg(job, read_row(s, job), s, settings).extra["days"]
