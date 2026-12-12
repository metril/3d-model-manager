"""Daily beat task: delete leftover blob rows (see ``app.services.blob_sweep``)."""

from __future__ import annotations

from app.config import get_settings
from app.services import blob_sweep
from app.tasks import base
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.blobs.sweep_leftover_blobs")
def sweep_leftover_blobs() -> int | None:
    with base.sync_session() as s:
        res = blob_sweep.run_locked(s, get_settings())
    return None if res is None else res.deleted
