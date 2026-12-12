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

import contextlib
import logging
import re
from collections.abc import Callable, Iterator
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
from app.services import tz as tzmod
from app.services.app_config import AppConfig
from app.services.redis_pool import get_sync_redis
from app.services.tz import effective_tz

log = logging.getLogger(__name__)

ALL_DAYS = list(range(7))
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
RUN_LOCK_PREFIX = "tdmm:sched:run:"
MAX_ATTEMPTS = 3  # publishes per slot when a run is lost before it finishes
LOCK_MARGIN_S = 300
LOST_GRACE_S = 60  # past the hard limit before a never-finished run counts as lost
# Written by the scheduler, never accepted from the API or a restored backup.
SERVER_FIELDS = (
    "armed_at", "anchor", "last_slot", "done_slot", "claimed_at", "attempts",
    "running", "last_run_at", "last_status", "last_result",
)  # fmt: skip


def row_key(job_id: str) -> str:
    return f"sched:{job_id}"


@dataclass(frozen=True)
class Field:
    """A retention/keep knob. ``get``/``set`` adapt an existing setting (the
    single source of truth); with none, the value lives in the job's own row."""

    key: str
    unit: str  # days | hours | count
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
    # A job that deletes data never runs on settings it cannot read as written.
    deleting: bool = False
    # Extra validity checks of values the job depends on (problems, [] = fine).
    check: Callable[[Session, Settings], list[str]] | None = None
    # Task limits (the pre-scheduler per-task values); soft < hard < lock TTL.
    soft_s: int = 3600
    hard_s: int = 3900

    @property
    def lock_ttl(self) -> int:
        return self.hard_s + LOCK_MARGIN_S


# --- adapters to existing settings -------------------------------------------


def _app_field(name: str) -> tuple[Callable, Callable]:
    """Adapter onto the ``app`` row. Reads the RAW stored value (never the
    validated ``AppConfig``) so an invalid value is seen, not defaulted."""
    default = AppConfig.model_fields[name].default

    def get(s: Session, st: Settings):
        v = store.get_value_sync(s, "app") or {}
        return v.get(name, default)

    def set_(s: Session, st: Settings, v: int) -> None:
        # Locked, patches only this key; the caller commits.
        store.patch_value_sync(s, "app", {name: v})

    return get, set_


def _row_field(key: str, name: str, fallback: dict) -> tuple[Callable, Callable]:
    def get(s: Session, st: Settings):
        v = store.get_value_sync(s, key) or {}
        # Older ops rows may hold null for "not set". Elsewhere null is invalid, so
        # a purge never runs on a guessed value.
        if key == "ops" and v.get(name) is None:
            return fallback[name]
        return v.get(name, fallback[name])

    def set_(s: Session, st: Settings, v) -> None:
        store.patch_value_sync(s, key, {name: v})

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
        deleting=True,
        fields=(Field("days", "days", 1, 3650, 30, _sens_get, _sens_set),),
    ),
    Job(
        "archive_purge",
        "daily",
        "03:30",
        deleting=True,
        check=lambda s, st: [
            f"{k} {v[k]!r} is invalid"
            for v in [store.get_value_sync(s, archive_settings.PURGE_KEY) or {}]
            for k in ("keep_failed", "keep_with_verdict")
            if k in v and not isinstance(v[k], bool)
        ],
        enabled_get=_purge_on_get,
        enabled_set=_purge_on_set,
        fields=(Field("days", "days", 1, 3650, 365, _purge_age_get, _purge_age_set),),
    ),
    Job(
        "obico_prune",
        "daily",
        "03:30",
        deleting=True,
        fields=(Field("days", "days", 1, 365, 30),),
    ),
    Job(
        "trash_purge",
        "daily",
        "03:45",
        deleting=True,
        fields=(Field("days", "days", 0, 3650, 30, _trash_get, _trash_set),),
    ),
    Job(
        "blob_sweep",
        "daily",
        "04:10",
        deleting=True,
        fields=(Field("keep_hours", "hours", 12, 24 * 90, 24),),
    ),
    Job(
        "updates_check",
        "daily",
        "04:17",
        enabled_get=_upd_get,
        enabled_set=_upd_set,
        soft_s=30,
        hard_s=40,
    ),
    Job(
        "firmware_check",
        "interval",
        every_min=24 * 60,
        min_every=60,
        max_every=7 * 24 * 60,
        soft_s=300,
        hard_s=330,
    ),
    Job(
        "stock_forecast",
        "interval",
        every_min=6 * 60,
        min_every=15,
        max_every=7 * 24 * 60,
        soft_s=120,
        hard_s=150,
    ),
    Job(
        "spoolman_reconcile",
        "interval",
        every_min=5,
        min_every=1,
        max_every=24 * 60,
        soft_s=120,
        hard_s=150,
    ),
    Job(
        "backups",
        "interval",
        every_min=24 * 60,
        min_every=60,
        max_every=90 * 24 * 60,
        external=True,
        enabled_get=_bk_on_get,
        enabled_set=_bk_on_set,
        fields=(Field("keep", "count", 1, 365, 7, _bk_keep_get, _bk_keep_set),),
    ),
)
BY_ID = {j.id: j for j in JOBS}
assert all(j.soft_s < j.hard_s < j.lock_ttl for j in JOBS)


# --- config / state ------------------------------------------------------------


@dataclass
class JobCfg:
    enabled: bool
    days: list[int]
    time: str
    every_min: int
    extra: dict = field(default_factory=dict)
    # Values that are present but invalid (a missing value just uses the default).
    problems: list[str] = field(default_factory=list)


def _int_ok(v, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def parse_cfg(
    job: Job, v: dict | None, s: Session | None = None, st: Settings | None = None
) -> JobCfg:
    """Row -> effective config. Missing values use the job default. A value that
    is present but invalid also shows the default but is recorded in
    ``problems``: a deleting job must not run on it (see ``run_job``)."""
    v = v or {}
    problems: list[str] = []
    days = v.get("days")
    if "days" in v and not (
        isinstance(days, list) and days and all(_int_ok(d, 0, 6) for d in days)
    ):
        problems.append(f"days {days!r} is invalid")
        days = None
    if not days:
        days = list(job.days)
    t = v.get("time")
    if "time" in v and not (isinstance(t, str) and _TIME.match(t)):
        problems.append(f"time {t!r} is invalid")
        t = None
    t = t or job.time
    every = 0
    if job.kind == "interval":
        if job.external and s is not None:
            hours = _bk_hours_get(s, st)
            if _int_ok(hours, 1, job.max_every // 60):
                every = hours * 60
            else:
                problems.append(f"backup interval {hours!r} is invalid")
                every = job.every_min
        else:
            e = v.get("every_min")
            if "every_min" in v and not _int_ok(e, job.min_every, job.max_every):
                problems.append(f"every_min {e!r} is invalid")
                e = None
            every = e if e is not None else job.every_min
    enabled = v.get("enabled")
    if "enabled" in v and not isinstance(enabled, bool):
        problems.append(f"enabled {enabled!r} is invalid")
        enabled = None
    enabled = True if enabled is None else enabled
    if job.always_on:
        enabled = True
    extra = {}
    own = v.get("extra")
    if "extra" in v and not isinstance(own, dict):
        problems.append("extra is invalid")
    own = own if isinstance(own, dict) else {}
    for f in job.fields:
        val = None
        if f.get and s is not None:
            try:
                val = f.get(s, st)
            except Exception as e:  # noqa: BLE001
                problems.append(f"{f.key} unreadable ({type(e).__name__})")
            else:
                if not _int_ok(val, f.lo, f.hi):
                    problems.append(f"{f.key} {val!r} is outside {f.lo} to {f.hi}")
        elif f.key in own:
            val = own[f.key]
            if not _int_ok(val, f.lo, f.hi):
                problems.append(f"{f.key} {val!r} is outside {f.lo} to {f.hi}")
        extra[f.key] = val if _int_ok(val, f.lo, f.hi) else f.default
    if job.enabled_get and s is not None:
        try:
            ev = job.enabled_get(s, st)
        except Exception as e:  # noqa: BLE001
            problems.append(f"enabled unreadable ({type(e).__name__})")
        else:
            if isinstance(ev, bool):
                enabled = ev
            else:
                problems.append(f"enabled {ev!r} is invalid")
                enabled = False  # never switched on by repairing something else
    if job.check and s is not None:
        problems.extend(job.check(s, st))
    if job.deleting and s is not None:
        zone_problem = tzmod.problem(s)
        if zone_problem:
            problems.append(zone_problem)
    if problems:
        log.warning("schedule %s: %s", job.id, "; ".join(problems))
    return JobCfg(enabled, sorted(set(days)), t, every, extra, problems)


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


def _lost_slot(job: Job, v: dict, now: datetime, lock_held: Callable[[str], bool]) -> str | None:
    """A claimed slot whose run never finished: not done, no lock held and the
    claim is older than the job's hard limit (the run was killed or dropped).
    A slot at or before ``armed_at`` is stale (the job was turned off and on,
    retimed, or the zone changed since) and never fires."""
    ls = v.get("last_slot")
    claimed = _dt(v.get("claimed_at"))
    if not ls or v.get("done_slot") == ls or claimed is None:
        return None
    slot_at, armed = _dt(ls), _dt(v.get("armed_at"))
    if slot_at is None or armed is None or slot_at <= armed:
        return None
    if now - claimed <= timedelta(seconds=job.hard_s + LOST_GRACE_S) or lock_held(job.id):
        return None
    return ls


def due_info(
    job: Job,
    cfg: JobCfg,
    v: dict,
    now: datetime,
    tz: ZoneInfo,
    lock_held: Callable[[str], bool] = lambda _id: False,
) -> tuple[datetime, str] | None:
    """``(due instant, slot id)`` of a pending run, or ``None``. A lost run of an
    already-claimed slot is pending again under the same slot id."""
    if not cfg.enabled or job.external:
        return None
    armed = _dt(v.get("armed_at"))
    if armed is None:
        return None
    due: datetime | None = None
    if job.kind == "interval":
        d = max(armed, _dt(v.get("anchor")) or armed) + timedelta(minutes=cfg.every_min)
        due = d if d <= now else None
    else:
        slot = latest_slot(cfg, now, tz)
        last = _dt(v.get("last_slot"))
        if slot is not None and slot > armed and not (last and slot <= last):
            due = slot
    if due is not None:
        return due, due.isoformat()
    lost = _lost_slot(job, v, now, lock_held)
    if lost:
        claimed = _dt(v.get("claimed_at")) or now
        return claimed + timedelta(seconds=job.hard_s + LOST_GRACE_S), lost
    return None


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
        return pending[0]
    if job.kind == "interval":
        armed = _dt(v.get("armed_at")) or now
        return max(armed, _dt(v.get("anchor")) or armed) + timedelta(minutes=cfg.every_min)
    return next_slot(cfg, now, tz)


# --- run lock ------------------------------------------------------------------------


class JobBusy(Exception):
    """The job's run lock is held (or Redis is unreachable: fail closed)."""


@contextlib.contextmanager
def job_lock(settings: Settings, job_id: str) -> Iterator[None]:
    """The per-job run lock shared by the scheduler, Run now and every other
    manual path (purge run, Spoolman sync, update check, cleanup now)."""
    job = BY_ID[job_id]
    try:
        lock = get_sync_redis(settings.redis_url).lock(
            RUN_LOCK_PREFIX + job_id, timeout=job.lock_ttl
        )
        got = lock.acquire(blocking=False)
    except Exception as e:  # noqa: BLE001
        raise JobBusy("run lock unavailable") from e
    if not got:
        raise JobBusy(job_id)
    try:
        yield
    finally:
        with contextlib.suppress(Exception):  # expired or Redis gone: nothing to release
            lock.release()


# --- persistence ------------------------------------------------------------------


def _fresh(job: Job, now: datetime) -> dict:
    return {"armed_at": now.isoformat()}


def read_row(s: Session, job: Job) -> dict:
    return dict(store.get_value_sync(s, row_key(job.id)) or {})


def ensure_rows(s: Session, now: datetime) -> None:
    """Arm every job seen for the first time, and any row whose ``armed_at`` is
    missing or unparsable (it would otherwise never run). Never fires a slot
    that is already past."""
    now = now.astimezone(UTC)
    rows = {r.key: r for r in s.scalars(select(Setting).where(Setting.key.like("sched:%")))}
    changed = False
    for job in JOBS:
        row = rows.get(row_key(job.id))
        if row is None:
            s.add(Setting(key=row_key(job.id), value=_fresh(job, now)))
            changed = True
        elif _dt((row.value or {}).get("armed_at")) is None:
            locked = store.lock_row_sync(s, row.key)  # re-read under the row lock
            if locked is not None and _dt((locked.value or {}).get("armed_at")) is None:
                locked.value = {**(locked.value or {}), "armed_at": now.isoformat()}
                changed = True
    if changed:
        try:
            s.commit()
        except IntegrityError:  # another gate armed them first
            s.rollback()


def _locked(s: Session, job: Job) -> Setting:
    row = store.lock_row_sync(s, row_key(job.id))
    if row is None:
        row = Setting(key=row_key(job.id), value={})
        s.add(row)
        s.flush()
    return row


def most_overdue(
    s: Session,
    settings: Settings,
    now: datetime,
    lock_held: Callable[[str], bool] = lambda _id: False,
) -> list[tuple[datetime, Job]]:
    tz = effective_tz(s)
    out = []
    for job in JOBS:
        try:
            v = read_row(s, job)
            due = due_info(job, parse_cfg(job, v, s, settings), v, now, tz, lock_held)
        except Exception:  # noqa: BLE001 -- one bad job must not block the others
            log.exception("schedule %s: could not evaluate", job.id)
            continue
        if due:
            out.append((due[0], job))
    return sorted(out, key=lambda x: x[0])


def claim(
    s: Session,
    settings: Settings,
    job: Job,
    now: datetime,
    publish: Callable[[str], None],
    lock_held: Callable[[str], bool] = lambda _id: False,
) -> bool:
    """Claim the job's due slot under its row lock. ``publish(slot)`` runs BEFORE
    the commit: if it raises the claim rolls back and the slot stays due. A lost
    run is re-published under the same slot id, at most ``MAX_ATTEMPTS`` times."""
    tz = effective_tz(s)
    row = _locked(s, job)
    v = dict(row.value or {})
    cfg = parse_cfg(job, v, s, settings)
    due = due_info(job, cfg, v, now, tz, lock_held)
    if due is None:
        s.rollback()
        return False
    _, slot = due
    retry = v.get("last_slot") == slot
    attempts = int(v.get("attempts") or 0) + 1 if retry else 1
    if retry and attempts > MAX_ATTEMPTS:
        row.value = {
            **v,
            "done_slot": slot,
            "last_run_at": now.isoformat(),
            "last_status": "error",
            "last_result": f"run was lost {MAX_ATTEMPTS} times; gave up on this slot",
        }
        s.commit()
        return False
    nv = {**v, "last_slot": slot, "claimed_at": now.isoformat(), "attempts": attempts}
    if job.kind == "interval" and not retry:
        nv["anchor"] = now.isoformat()
    row.value = nv
    try:
        publish(slot)
        s.commit()
    except Exception:
        s.rollback()
        raise
    return True


def begin_run(s: Session, job: Job, slot: str, now: datetime) -> bool:
    """Mark a run started; ``False`` when this slot already finished."""
    row = _locked(s, job)
    v = dict(row.value or {})
    done, this = _dt(v.get("done_slot")), _dt(slot)
    if slot and (v.get("done_slot") == slot or (done and this and this <= done)):
        s.rollback()  # this slot, or an older one, already finished
        return False
    row.value = {**v, "running": {"slot": slot, "started_at": now.isoformat()}}
    s.commit()
    return True


def finish_run(
    s: Session,
    job: Job,
    slot: str,
    now: datetime,
    status: str,
    result: str,
    *,
    scheduled: bool,
    consume: bool = True,
    clear_running: bool = True,
) -> None:
    row = _locked(s, job)
    v = dict(row.value or {})
    if clear_running:  # a run that is still active keeps its marker
        v.pop("running", None)
    v.update(last_run_at=now.isoformat(), last_status=status, last_result=result[:300])
    if scheduled and consume:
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


class InvalidSettings(ValueError):
    """A retention/keep/enabled value (or the time zone) is present but invalid:
    a deleting job must not run on it."""


def apply_update(
    s: Session, settings: Settings, job: Job, body: dict, now: datetime | None = None
) -> None:
    """Validate and save a partial update; commits exactly once, at the end, so
    the locks hold throughout. Lock order: the job's own row first, then the
    shared settings row it adapts. Only the keys sent are written (anything
    else, even an invalid stored value, is left exactly as it was). Timing
    changes (off->on, days, time, interval) re-arm the job in the same
    transaction; other edits (keep times) never drop a pending slot."""
    now = now or datetime.now(UTC)
    row = _locked(s, job)
    v = dict(row.value or {})
    old = parse_cfg(job, v, s, settings)
    enabled = body.get("enabled")
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise InvalidSchedule("enabled must be true or false")
        if job.always_on and not enabled:
            raise InvalidSchedule("this job cannot be turned off")
    days = body.get("days")
    if days is not None:
        if (
            job.kind != "daily"
            or not isinstance(days, list)
            or not days
            or not all(_int_ok(x, 0, 6) for x in days)
        ):
            raise InvalidSchedule("days must be a non-empty list of 0 (Monday) to 6 (Sunday)")
        days = sorted(set(days))
    at = body.get("time")
    if at is not None and (job.kind != "daily" or not isinstance(at, str) or not _TIME.match(at)):
        raise InvalidSchedule("time must be HH:MM (24 h)")
    every = body.get("every_min")
    if every is not None:
        if job.kind != "interval" or not _int_ok(every, job.min_every, job.max_every):
            raise InvalidSchedule(f"every_min must be {job.min_every} to {job.max_every}")
        if job.external and every % 60:
            raise InvalidSchedule("backups run every whole number of hours")
    fields = {f.key: f for f in job.fields}
    extra = body.get("extra") or {}
    for k, val in extra.items():
        f = fields.get(k)
        if f is None or not _int_ok(val, f.lo, f.hi):
            raise InvalidSchedule(f"{k} is out of range")
    # --- writes (everything validated) ---
    nv = dict(v)
    if enabled is not None:
        nv["enabled"] = enabled
        if job.enabled_set:
            job.enabled_set(s, settings, enabled)
    if days is not None:
        nv["days"] = days
    if at is not None:
        nv["time"] = at
    if every is not None:
        nv["every_min"] = every
        if job.external:
            _bk_hours_set(s, settings, every // 60)
    own = None
    for k, val in extra.items():
        f = fields[k]
        if f.set:
            f.set(s, settings, val)
        else:
            if own is None:
                own = dict(v["extra"]) if isinstance(v.get("extra"), dict) else {}
            own[k] = val
    if own is not None:
        nv["extra"] = own
    was_on = old.enabled and not any(p.startswith("enabled") for p in old.problems)
    if (
        (enabled is True and not was_on)
        or (days is not None and days != old.days)
        or (at is not None and at != old.time)
        or (every is not None and every != old.every_min)
    ):
        nv["armed_at"] = now.isoformat()
        nv.pop("anchor", None)
    row.value = nv
    s.commit()


# --- re-arming and locking helpers ---------------------------------------------------


def _armed(value: dict | None, now: datetime) -> dict:
    v = {k: x for k, x in (value or {}).items() if k != "anchor"}
    v["armed_at"] = now.isoformat()
    return v


async def alock(db, job_id: str) -> Setting:
    """Lock (creating when absent) a job's row; async twin of ``_locked``."""
    row = await store.lock_row(db, row_key(job_id))
    if row is None:
        row = Setting(key=row_key(job_id), value={})
        db.add(row)
        await db.flush()
    return row


async def arearm(db, job_id: str, now: datetime | None = None) -> None:
    """Re-arm one job inside the caller's transaction (an off->on made by
    another writer): the slot that passed while it was off never fires."""
    row = await alock(db, job_id)
    row.value = _armed(row.value, now or datetime.now(UTC))


def rearm(s: Session, job_id: str, now: datetime | None = None) -> None:
    row = _locked(s, BY_ID[job_id])
    row.value = _armed(row.value, now or datetime.now(UTC))


def lock_all_sched(s: Session) -> list[Setting]:
    """Lock every ``sched:*`` row in key order (a restore does this first)."""
    return list(
        s.scalars(
            select(Setting)
            .where(Setting.key.like("sched:%"))
            .order_by(Setting.key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def rearm_all(s: Session, now: datetime | None = None) -> None:
    """A time-zone change or a settings restore re-arms every job (no
    already-past slot fires). The caller commits."""
    now = now or datetime.now(UTC)
    for row in lock_all_sched(s):
        if row.key != tzmod.TZ_KEY:
            row.value = _armed(row.value, now)


def keep_armed(s: Session, settings: Settings, now: datetime) -> None:
    """While a job is turned off or its settings are invalid, keep ``armed_at``
    current so that turning it on, or repairing it, can never catch up on a slot
    that passed in the meantime."""
    for job in JOBS:
        if job.always_on or job.external:
            continue
        try:
            cfg = parse_cfg(job, read_row(s, job), s, settings)
            if cfg.enabled and not cfg.problems:
                s.rollback()
                continue
            row = _locked(s, job)
            v = dict(row.value or {})
            cfg = parse_cfg(job, v, s, settings)
            if cfg.enabled and not cfg.problems:
                s.rollback()
                continue
            row.value = {**v, "armed_at": now.isoformat()}
            s.commit()
        except Exception:  # noqa: BLE001
            log.exception("schedule %s: could not keep it armed", job.id)
            s.rollback()


def strip_server_state(value: dict) -> dict:
    """A restored job row keeps only the user's settings."""
    return {k: v for k, v in value.items() if k not in SERVER_FIELDS}


def require(s: Session, settings: Settings, job_id: str) -> JobCfg:
    """THE strict read for anything that deletes: reloads every involved value
    and raises ``InvalidSettings`` when any is present but invalid (including
    the time zone). Call it inside the job, right before deleting."""
    job = BY_ID[job_id]
    cfg = parse_cfg(job, read_row(s, job), s, settings)
    if cfg.problems:
        raise InvalidSettings("invalid settings, nothing was deleted: " + "; ".join(cfg.problems))
    return cfg


def require_field(s: Session, settings: Settings, job_id: str, key: str) -> int:
    """Like ``require`` for one field only (backups: a bad keep count must not
    stop a backup being made, only its pruning)."""
    job = BY_ID[job_id]
    cfg = parse_cfg(job, read_row(s, job), s, settings)
    bad = [p for p in cfg.problems if p.startswith(f"{key} ")]
    if bad:
        raise InvalidSettings("; ".join(bad))
    return cfg.extra[key]


def keep_hours(s: Session, settings: Settings) -> int:
    return require(s, settings, "blob_sweep").extra["keep_hours"]


def retention_days(s: Session, settings: Settings, job_id: str) -> int:
    return require(s, settings, job_id).extra["days"]
