"""Daily beat task: purge trashed models past the retention window."""

from __future__ import annotations

from sqlalchemy import text

from app.config import get_settings
from app.services import trash
from app.tasks import base
from app.tasks.celery_app import celery_app

_REAPER_LOCK = text("SELECT pg_try_advisory_xact_lock(hashtextextended('file-reaper', 0))")


@celery_app.task(name="app.tasks.trash.purge_expired")
def purge_expired() -> int:
    with base.sync_session() as s:
        return trash.auto_purge_sync(s, get_settings())


@celery_app.task(name="app.tasks.trash.reap_unverified_files")
def reap_unverified_files() -> int:
    from app.services import file_reaper

    # One run at a time. The lock ends with this transaction, or with the
    # connection if the worker dies, so it cannot stay stuck.
    with base.sync_session() as guard:
        if not guard.scalar(_REAPER_LOCK):
            return 0
        with base.sync_session() as s:
            return file_reaper.reap_unverified_files_sync(s, get_settings())
