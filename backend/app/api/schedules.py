"""Admin API for the maintenance scheduler (Settings -> Schedules)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.api.deps import require_perm
from app.config import Settings, get_settings
from app.services import schedules, tz
from app.services import settings_store as store
from app.tasks import base

router = APIRouter(
    prefix="/admin/schedules",
    tags=["schedules"],
    dependencies=[Depends(require_perm("admin"))],
)


class FieldOut(BaseModel):
    key: str
    unit: str
    min: int
    max: int
    value: int


class JobOut(BaseModel):
    id: str
    kind: str
    always_on: bool
    external: bool
    enabled: bool
    days: list[int]
    time: str
    every_min: int
    min_every: int
    max_every: int
    fields: list[FieldOut]
    next_run: datetime | None
    last_run_at: datetime | None
    last_status: str | None
    last_result: str | None
    running: bool
    error: str | None = None  # invalid stored settings: a deleting job will not run


class TimezoneOut(BaseModel):
    timezone: str  # "" = server default
    effective: str
    server_default: str


class SchedulesOut(BaseModel):
    timezone: TimezoneOut
    jobs: list[JobOut]


class JobIn(BaseModel):
    enabled: bool | None = None
    days: list[int] | None = None
    time: str | None = None
    every_min: int | None = None
    extra: dict[str, int] | None = None


class TimezoneIn(BaseModel):
    timezone: str


def _tz_out(s) -> TimezoneOut:
    return TimezoneOut(
        timezone=tz.configured_name(s),
        effective=tz.effective_name(s),
        server_default=tz.server_tz_name(),
    )


def _job_out(s, settings: Settings, job: schedules.Job, now: datetime, zone) -> JobOut:
    from app.tasks.schedules import is_running

    v = schedules.read_row(s, job)
    cfg = schedules.parse_cfg(job, v, s, settings)
    last = schedules._dt(v.get("last_run_at"))
    status_, result = v.get("last_status"), v.get("last_result")
    if job.external:  # backups keep their own run log
        from sqlalchemy import select

        from app.models import BackupRun

        run = s.scalar(select(BackupRun).order_by(BackupRun.id.desc()).limit(1))
        if run is not None:
            last = run.finished_at or run.created_at
            last = last if last.tzinfo else last.replace(tzinfo=UTC)
            status_, result = ("ok" if run.status in ("ok", "pruned") else run.status), run.error
    return JobOut(
        id=job.id,
        kind=job.kind,
        always_on=job.always_on,
        external=job.external,
        enabled=cfg.enabled,
        days=cfg.days,
        time=cfg.time,
        every_min=cfg.every_min,
        min_every=job.min_every,
        max_every=job.max_every,
        fields=[
            FieldOut(key=f.key, unit=f.unit, min=f.lo, max=f.hi, value=cfg.extra[f.key])
            for f in job.fields
        ],
        next_run=schedules.next_run(job, cfg, v, now, zone, s),
        last_run_at=last,
        last_status=status_,
        last_result=result,
        running=bool(v.get("running")) and is_running(job.id),
        error="; ".join(cfg.problems) or None,
    )


def _all(settings: Settings) -> SchedulesOut:
    now = datetime.now(UTC)
    with base.sync_session() as s:
        zone = tz.effective_tz(s)
        return SchedulesOut(
            timezone=_tz_out(s),
            jobs=[_job_out(s, settings, j, now, zone) for j in schedules.JOBS],
        )


@router.get("", response_model=SchedulesOut)
async def get_schedules(settings: Settings = Depends(get_settings)) -> SchedulesOut:
    return await run_in_threadpool(_all, settings)


@router.get("/timezones", response_model=list[str])
async def timezones() -> list[str]:
    return sorted(z for z in available_timezones() if "/" in z or z == "UTC")


def _put_tz(name: str) -> None:
    with base.sync_session() as s:
        old = tz.configured_name(s)
        if name == old:
            return
        store.put_value_sync(s, tz.TZ_KEY, {"timezone": name})
        schedules.rearm_all(s)
        s.commit()
    tz.reset_cache()


@router.put("/timezone", response_model=TimezoneOut)
async def put_timezone(body: TimezoneIn) -> TimezoneOut:
    name = body.timezone.strip()
    if name and not tz.valid_zone(name):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown time zone")
    await run_in_threadpool(_put_tz, name)
    with base.sync_session() as s:
        return _tz_out(s)


def _put_job(settings: Settings, job_id: str, body: JobIn) -> JobOut:
    job = schedules.BY_ID[job_id]
    with base.sync_session() as s:
        try:
            schedules.apply_update(s, settings, job, body.model_dump(exclude_none=True))
        except schedules.InvalidSchedule as e:
            s.rollback()
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e
        return _job_out(s, settings, job, datetime.now(UTC), tz.effective_tz(s))


@router.put("/jobs/{job_id}", response_model=JobOut)
async def put_job(job_id: str, body: JobIn, settings: Settings = Depends(get_settings)) -> JobOut:
    if job_id not in schedules.BY_ID:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown job")
    return await run_in_threadpool(_put_job, settings, job_id, body)


@router.post("/jobs/{job_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_job_now(job_id: str) -> dict:
    from app.tasks.schedules import is_running, send_run

    job = schedules.BY_ID.get(job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown job")
    if job.external:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "use the backups page to run this job")
    if await run_in_threadpool(is_running, job_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "this job is already running")
    send_run(job_id, "", True)
    return {"queued": True}
