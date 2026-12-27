"""``migrate_storage`` Celery task (Task 6 brief): copies the whole library
tree from the currently active backend onto a candidate TARGET backend,
verifying each file's blake3 hash as it streams across, and only cuts the
active ``storage`` setting over to the target once every file has verified.

Never deletes the source (Global Constraints: the migrated library is left
in place for the operator to remove by hand once they've confirmed the
cutover). Never touches derivatives (Global Constraints "DERIVATIVES ALWAYS
STAY LOCAL"): they live under ``{settings.data_dir}/derivatives/...`` on
local disk regardless of the active library backend, entirely outside the
``StorageBackend`` abstraction this task walks.

Runs entirely in the worker's SYNC world -- see ``app.tasks.base``.
"""

from __future__ import annotations

import logging

import blake3
from billiard.exceptions import SoftTimeLimitExceeded

from app.config import Settings, get_settings
from app.services import jobs, storage_config
from app.services.pending_deletes import shares_folder
from app.services.storage_backends import (
    backend_opener_sync,
    bounded,
    known_locations,
    list_backends_sync,
    make_root,
)
from app.services.storage_config import resolve_backend_sync, set_active_config_sync
from app.storage.base import StorageBackend
from app.storage.config import parse_storage_config
from app.storage.location import Location, location_of
from app.storage.registry import get_backend
from app.tasks import base
from app.tasks.celery_app import LONG_SOFT_TIME_LIMIT_S, LONG_TIME_LIMIT_S, celery_app

logger = logging.getLogger(__name__)
PROBE_TIMEOUT_S = 20.0


def _refuse_shared_target(
    settings: Settings,
    source: StorageBackend,
    dest: StorageBackend,
    here: Location,
    there: Location,
) -> None:
    """The copy must not land on the current files or another backend's: by
    the saved settings, or by a probe (two host names for one NAS)."""
    if bounded("migrate-source", lambda: shares_folder(dest, "x", source, "x"), PROBE_TIMEOUT_S):
        raise RuntimeError("the new location overlaps the current one (it is the same folder)")
    with base.sync_session() as s:
        rows = list_backends_sync(s)
        places = known_locations(settings, rows)
        others = [
            (row.name, places[row.id], backend_opener_sync(s, settings, row.id))
            for row in rows
            if not row.is_default and row.id in places and not places[row.id].same(here)
        ]
    for name, place, open_other in others:
        shared = there.overlaps(place)
        if not shared:
            try:
                shared = bounded(
                    ("migrate", name),
                    lambda o=open_other: shares_folder(dest, "x", o(), "x"),
                    PROBE_TIMEOUT_S,
                )
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                logger.warning("could not check storage backend %r", name, exc_info=True)
        if shared:
            raise RuntimeError(
                f"the new location overlaps storage backend {name!r}; "
                "choose a separate folder, bucket or prefix"
            )


@celery_app.task(
    name="app.tasks.migrate.migrate_storage",
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def migrate_storage(job_id: str, target: dict) -> None:
    settings = get_settings()
    # `target` travels over the internal Celery broker encrypted (M6 A1.5.2
    # -- see app.api.settings.migrate_storage_settings); decrypt it here,
    # right where it's used, same posture as the M4 printer access code.
    data, _ = storage_config.decrypt_config_row(settings, dict(target))
    target_cfg = parse_storage_config(data)
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)
        source_cfg = storage_config.get_active_config_sync(s, settings)
        source = resolve_backend_sync(s, settings)
    try:
        dest = get_backend(settings, target_cfg)
        here = location_of(settings, source_cfg)
        there = location_of(settings, target_cfg)
        if there.overlaps(here) and not there.same(here):
            raise RuntimeError(
                "the new location overlaps the current one (one is inside the other)"
            )
        if not there.same(here):
            make_root(settings, target_cfg)
            _refuse_shared_target(settings, source, dest, here, there)
        # Same folder: nothing to copy, only the saved settings change.
        for entry in [] if there.same(here) else source.walk(""):
            # One streaming pass: hash the source bytes WHILE feeding them to
            # dest.write, then assert dest agrees. dest.write returns the
            # blake3 of what it actually wrote, so a single read verifies the
            # copy end-to-end (no second source read). `entry`/`src_hash`
            # are bound as default args so each closure captures THIS
            # iteration's values, not whatever the loop variable holds by
            # the time `dest.write` gets around to calling it (it doesn't
            # here -- write consumes the generator immediately -- but ruff's
            # B023 can't tell that statically).
            src_hash = blake3.blake3()

            def _chunks(entry=entry, src_hash=src_hash):
                for chunk in source.read(entry.key):
                    src_hash.update(chunk)
                    yield chunk

            result = dest.write(entry.key, _chunks())
            if result.hash != src_hash.hexdigest():
                raise RuntimeError(f"hash mismatch migrating {entry.key}")
        with base.sync_session() as s:
            # cutover only after every file verified; encrypts on write --
            # point of no return: the config is switched here.
            set_active_config_sync(s, settings, target_cfg)
    except Exception as exc:
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise

    # Cutover succeeded: mark done in its OWN try (M3-deferred minor, folded
    # into Task 8) so a post-cutover publish/commit hiccup can't misreport a
    # done migration as failed -- the migration genuinely succeeded (config
    # already switched, source intact), so there's nothing left to roll back
    # and no reason to lie to the operator about it.
    try:
        with base.sync_session() as s:
            jobs.mark_done(s, job_id)
    except Exception:
        logger.warning(
            "migrate %s: cutover succeeded but marking done failed", job_id, exc_info=True
        )
