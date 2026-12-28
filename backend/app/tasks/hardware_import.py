"""Imports of hardware packs: one worker at a time per import, resumable."""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select, text

from app.config import get_settings
from app.models import HardwareImport, User
from app.models.enums import UserRole
from app.services.hardware_import import run
from app.services.hardware_import.compare import Who
from app.services.hardware_import.safety import PackError
from app.services.redis_pool import get_sync_redis
from app.tasks import base
from app.tasks.celery_app import LONG_SOFT_TIME_LIMIT_S, LONG_TIME_LIMIT_S, celery_app

logger = logging.getLogger(__name__)

_LOCK = 0x48574900  # first half of the advisory lock of an import
_STALE = timedelta(minutes=3)
_KEEP = timedelta(days=7)
# past the task's time limit: nothing can still be working in such a folder
_KILLED = timedelta(seconds=LONG_TIME_LIMIT_S + 60)
_ATTEMPTS = 5  # without progress
_PHASES = {"reading": run.read, "applying": run.apply, "undoing": run.undo}


@celery_app.task(
    name="app.tasks.hardware_import.run_import",
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def run_import(import_id: int) -> None:
    settings = get_settings()
    with base.get_sync_engine().connect() as lock:
        args = {"a": _LOCK, "b": import_id % 2**31}
        if not lock.execute(text("select pg_try_advisory_lock(:a, :b)"), args).scalar():
            return  # another worker has it
        lock.commit()  # the lock is the session's: no transaction stays open for hours
        try:
            _run(settings, import_id)
        finally:
            lock.execute(text("select pg_advisory_unlock(:a, :b)"), args)
            lock.commit()


def _run(settings, import_id: int) -> None:
    with base.sync_session() as session:
        session.info["hardware_import"] = import_id  # its changes are its own
        row = session.get(HardwareImport, import_id)
        if row is None or row.state not in _PHASES:
            return
        user = session.get(User, row.user_id)
        admin = bool((row.options or {}).get("admin")) and user.role == UserRole.ADMIN
        who = Who(row.user_id, admin)
        phase, done = row.state, row.done
        client = get_sync_redis(settings.redis_url)
        attempts = f"hardware_import:attempts:{import_id}:{phase}:{done}"
        runs = client.incr(attempts)
        client.expire(attempts, 86400)
        error = None
        try:
            run.check_allowed(session, row.user_id)
            # reading writes nothing that could be half done: a file that takes
            # the worker down is not tried over and over
            if phase == "reading" and runs > 2:
                raise PackError("it stopped the worker: too little memory or time for this file")
            if runs > _ATTEMPTS:
                raise PackError("it stopped the worker too often: too little memory or time")
            _PHASES[phase](session, settings, row, who)
        except PackError as exc:
            error = str(exc)[:1000]
        except SoftTimeLimitExceeded:
            error = "it took too long"
        except Exception as exc:  # hostile files: whatever a reader raises
            logger.warning("import %s failed while %s", import_id, phase, exc_info=True)
            error = f"{phase} failed ({type(exc).__name__})"
        client.delete(attempts)
        if error:
            session.rollback()
            row = session.get(HardwareImport, import_id, populate_existing=True)
            row.options = {**(row.options or {}), "phase": phase}
            row.state, row.error, row.updated_at = "failed", error, func.now()
            session.commit()
            run.announce(settings, row)


def _sweep_temp(settings, now: datetime) -> None:
    """The folders a killed worker unpacked into."""
    old = (now - _KILLED).timestamp()
    for path in run.folder(settings).glob("tmp*"):
        if path.is_dir() and path.stat().st_mtime < old:
            shutil.rmtree(path, ignore_errors=True)


def queue(import_id: int) -> None:
    try:
        run_import.apply_async(args=[import_id])
    except Exception:  # the sweep picks it up
        logger.warning("could not queue import %s", import_id, exc_info=True)


@celery_app.task(name="app.tasks.hardware_import.sweep")
def sweep() -> None:
    """Resumes imports whose worker was killed; forgets those a week old."""
    settings = get_settings()
    now = datetime.now(UTC)
    _sweep_temp(settings, now)
    with base.sync_session() as session:
        stale = select(HardwareImport.id).where(
            HardwareImport.state.in_(run.STATES), HardwareImport.updated_at < now - _STALE
        )
        for import_id in session.scalars(stale).all():
            queue(import_id)
        old = select(HardwareImport.id).where(
            HardwareImport.state.not_in(run.STATES), HardwareImport.updated_at < now - _KEEP
        )
        for import_id in session.scalars(old).all():
            run.forget(session, settings, import_id)
        session.commit()
