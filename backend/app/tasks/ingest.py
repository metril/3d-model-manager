"""``store_to_backend`` Celery task (SPEC "Processing pipeline", Task 6
interface decisions): streams the upload's spool file onto the storage
backend, verifies the blake3 hash the backend computed while writing
matches the blob's hash, marks the file verified, and drops the spool file.

Before marking anything verified, it also re-checks that the ``File`` row is
still there and still points at the blob it started with -- a belt-and-
suspenders guard alongside ``app.services.library``'s own 409s for the case
where a ``replace=true`` re-upload deleted/repointed the row while this
job's ``backend.write`` was in flight.

Runs entirely in the worker's SYNC world -- see ``app.tasks.base`` for why
this can't share the API's async engine.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import File, FileLocation, Model, Revision
from app.services import jobs, layout, pending_deletes
from app.services.storage_backends import resolve_default_backend_sync
from app.storage.base import StorageBackend
from app.storage.errors import StorageKeyExists
from app.tasks import base, pipeline
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 1024 * 1024  # 1 MiB, matching StorageBackend.read's chunking.
_STORE_TRIES = 5


class _NoPlace(RuntimeError):
    pass


def _spool_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk


def _store(
    backend: StorageBackend, backend_id: int, file_id: int, spool_file: Path, blob_hash: str
) -> tuple[str, str, bool] | None:
    """Put the spooled bytes on storage without replacing any this row did not
    put there (or was not uploaded to replace). Returns the hash at the key, the
    key and whether it was newly made; None when the row is gone."""
    for _ in range(_STORE_TRIES):
        if not _make_room(backend, file_id, taken=None):
            continue
        with base.sync_session() as session:
            file = session.get(File, file_id)
            if file is None or file.blob_hash != blob_hash:
                return None
            key, replaces = file.storage_path, file.replaces_hash
        backend.exists(key)  # raises when the storage is away
        pending_deletes.ensure_free(
            [(backend_id, key, blob_hash)], [file_id], raise_unreachable=True
        )
        # No lock is held: the row names the key, so a delete leaves it.
        written = _write_if_ours(backend, key, spool_file, blob_hash, replaces)
        if written is None:
            _make_room(backend, file_id, taken=key)
            continue
        result, created = written
        with base.sync_session() as session:
            file = session.get(File, file_id)
            moved = file is not None and file.storage_path != key
            unused = session.scalar(select(File.id).where(File.storage_path == key)) is None
        if not moved:
            return result, key, created
        if created and unused:  # a sibling moved the model while we wrote
            pending_deletes.remove_own_write(backend, key)
    raise _NoPlace("could not find a free place for the file")


def _write_if_ours(
    backend: StorageBackend, key: str, spool_file: Path, blob_hash: str, replaces: str | None
) -> tuple[str, bool] | None:
    """None when ``key`` holds something else: it is left as it is."""
    if backend.exists(key):
        if layout.object_matches(backend, key, blob_hash):
            return blob_hash, False
        if replaces is None or not layout.object_matches(backend, key, replaces):
            return None
        return backend.write(key, _spool_chunks(spool_file)).hash, False
    try:
        return backend.write_new(key, _spool_chunks(spool_file)).hash, True
    except StorageKeyExists:
        # A retried request can be refused by what its first try wrote.
        return (blob_hash, False) if layout.object_matches(backend, key, blob_hash) else None


def _model_rows(session: Session, model_id: int) -> Sequence[File]:
    stmt = select(File).join(Revision).where(Revision.model_id == model_id)
    return session.scalars(stmt).all()


def _make_room(backend: StorageBackend, file_id: int, taken: str | None) -> bool:
    """Move what is about to be stored out of the way of what is already there.
    A model with nothing stored yet whose folder holds anything else gets a free
    folder, as if it had been created with the storage there; otherwise, when
    ``taken`` is this file's key, the file gets a free name. The storage is read
    with nothing held, then the rows are locked briefly. False: they changed
    meanwhile, so look again."""
    from app.services import assembly_files, library  # local: they import this module
    from app.tasks.relocate import _rekey_file_tags

    with base.sync_session() as session:
        file = session.get(File, file_id)
        if file is None:
            return True
        model = session.get_one(Model, session.get_one(Revision, file.revision_id).model_id)
        files = _model_rows(session, model.id)

    slug = rel_path = None
    if not any(f.verified_at for f in files) and _folder_in_use(backend, model, files):
        slug = library.free_slug_sync(backend, model.name)
    elif taken == file.storage_path:
        folder = taken.removesuffix(file.rel_path)
        names = [f.rel_path for f in files if f.revision_id == file.revision_id]
        rel_path = library.free_rel_path(file.rel_path, names)
        while backend.exists(folder + rel_path):
            names.append(rel_path)
            rel_path = library.free_rel_path(file.rel_path, names)
    else:
        return True

    with base.sync_session() as session:
        library.lock_model_row_sync(session, model.id)
        row = session.get_one(Model, model.id)
        rows = _model_rows(session, model.id)
        mine = next((f for f in rows if f.id == file_id), None)
        if mine is None or mine.storage_path != file.storage_path or row.slug != model.slug:
            return False
        try:
            if slug is not None:
                if any(f.verified_at for f in rows):
                    return False
                row.slug = slug
                for f in rows:
                    if f.storage_path.startswith(f"{model.slug}/"):
                        f.storage_path = slug + f.storage_path.removeprefix(model.slug)
            else:
                names = [f.rel_path for f in rows if f.revision_id == mine.revision_id]
                if library.free_rel_path(rel_path, names) != rel_path:
                    return False
                old = mine.rel_path
                mine.rel_path, mine.storage_path = rel_path, folder + rel_path
                mine.replaces_hash = None
                _rekey_file_tags(session, mine, old)
                assembly_files.rename_file(session, mine.revision_id, old, rel_path)
            session.commit()
        except IntegrityError:  # another job took the name just now
            return False
    return True


def _folder_in_use(backend: StorageBackend, model: Model, files: Sequence[File]) -> bool:
    """Whether the model's folder holds something that is not this model's."""
    if layout.sidecar_owner(backend, model.slug) == model.id:
        return False
    ours: dict[str, set[str]] = {}
    for f in files:
        ours.setdefault(f.storage_path, set()).update({f.blob_hash, f.replaces_hash or ""})
    for entry in backend.walk(model.slug):
        if PurePosixPath(entry.key).name.startswith(".tdmm-"):
            continue
        if not any(layout.object_matches(backend, entry.key, h) for h in ours.get(entry.key, ())):
            return True
    return backend.exists(model.slug)  # a plain file where the folder goes


def _ensure_sidecar(backend: StorageBackend, model_id: int) -> None:
    """Best effort: a model taken in while its drive was away has none yet."""
    try:
        with base.sync_session() as session:
            model = session.get(Model, model_id)
        if model is not None and not backend.exists(layout.sidecar_key(model.slug)):
            layout.write_sidecar(backend, model.id, model.slug, model.name)
    except Exception:  # noqa: BLE001 -- a scan repairs it
        logger.warning("could not write a model sidecar", exc_info=True)


@celery_app.task(name="app.tasks.ingest.write_model_sidecar")
def write_model_sidecar(model_id: int) -> None:
    try:
        with base.sync_session() as session:
            model = session.get(Model, model_id)
            if model is None:
                return
            backend, _ = resolve_default_backend_sync(session, get_settings())
            files = _model_rows(session, model_id)
        # Nothing of this model is there yet: the folder may be someone
        # else's. With files to come, the store job writes the sidecar.
        if not any(f.verified_at for f in files) and (files or _folder_in_use(backend, model, [])):
            return
        layout.write_sidecar(backend, model.id, model.slug, model.name)
    except Exception:  # noqa: BLE001 -- a scan or the next store writes it
        logger.warning("could not write the sidecar of model %s", model_id, exc_info=True)


@celery_app.task
def store_to_backend(job_id: str, file_id: int, spool_path: str, wait: bool = True) -> None:
    """``wait`` False: a caller that needs the outcome now, so storage being
    away is a failure like any other."""
    settings = get_settings()
    with base.sync_session() as session:
        # Workstream C task C2: new writes always land on the DEFAULT
        # backend (reads later resolve per-file via `files.backend_id`,
        # which this task stamps below once the write verifies).
        backend, default_backend_id = resolve_default_backend_sync(session, settings)
    path = Path(spool_path)

    try:
        # ``mark_running`` (state commit + Redis publish) lives INSIDE this
        # try (Task 6 review finding): it used to run before the try block,
        # so a transient failure here (e.g. the events publish) left the job
        # stuck in queued/running forever with no retry path -- ``retry_job``
        # only accepts ``failed`` jobs. Routing it through the same
        # except-clause below gives it the normal mark_failed/retry path.
        with base.sync_session() as session:
            jobs.mark_running(session, job_id)

        with base.sync_session() as session:
            file = session.get(File, file_id)
            if file is None:
                raise LookupError(f"file {file_id} not found")
            storage_path = file.storage_path
            expected_hash = file.blob_hash

        stored = _store(backend, default_backend_id, file_id, path, expected_hash)
        if stored is None:
            with base.sync_session() as session:
                jobs.mark_failed(
                    session, job_id, "file was superseded by a replacement upload; store aborted"
                )
            return
        result, storage_path, created = stored

        if result != expected_hash:
            if created:
                pending_deletes.remove_own_write(backend, storage_path)  # wrong bytes
            with base.sync_session() as session:
                jobs.mark_failed(
                    session,
                    job_id,
                    f"hash mismatch: expected {expected_hash}, got {result}",
                )
            return  # Spool intentionally kept on disk for retry/debug.

        with base.sync_session() as session:
            model_id = session.scalar(
                select(Revision.model_id).join(File).where(File.id == file_id)
            )
            if model_id is not None:  # a sibling store job may be moving it
                from app.services import library  # local: it imports this module

                library.lock_model_row_sync(session, model_id)
            file = session.get(File, file_id)
            if file is None or file.blob_hash != expected_hash:
                # This file's row was superseded while `backend.write` above
                # was running: a `replace=true` re-upload for the same
                # rel_path deleted this row (new id, own job) and/or a
                # different upload repointed a row at a new blob before we
                # got here. The bytes we just wrote may already be stale, so
                # marking anything verified now would let a losing write
                # silently win the race. There's also nothing left for this
                # job to usefully retry -- the row it was writing for is gone
                # or has moved on -- so `failed` (not `done`) is the correct
                # terminal state; the spool file is deliberately left on disk
                # (same as the hash-mismatch path above) in case a human
                # wants to inspect it.
                jobs.mark_failed(
                    session, job_id, "file was superseded by a replacement upload; store aborted"
                )
                return
            if file.storage_path != storage_path:
                raise _NoPlace("the file was moved while it was being stored")
            now = datetime.now(UTC)
            file.mtime = now
            file.verified_at = now
            file.replaces_hash = None
            file.backend_id = default_backend_id
            # Get-or-create (upsert-safe): a retry of this same job re-runs
            # the whole write, so a location row from an earlier attempt may
            # already exist for this (file_id, backend_id) pair.
            location = session.get(FileLocation, (file.id, default_backend_id))
            if location is None:
                session.add(
                    FileLocation(file_id=file.id, backend_id=default_backend_id, verified_at=now)
                )
            else:
                location.verified_at = now
            session.commit()
            jobs.mark_done(session, job_id)
            # Kick off this blob's processing pipeline (Task 2). A blob
            # shared by more than one File (dedup) can have this called once
            # per File that uploads it -- self-healing via retry rather than
            # strictly harmless (whole-branch review, Important #3): two
            # concurrent runs for the same (blob_hash, kind) can still race
            # each other (get-or-create INSERT race; a losing run's late
            # failure landing after a winner's `ok`), but `upsert_derivative`/
            # `mark_derivative` (app.services.derivatives) now survive the
            # former and refuse to downgrade the latter, and each pipeline
            # step still checks whether its derivative output is already `ok`
            # before doing any work, marking itself done as a no-op skip if
            # so.
            pipeline.start_pipeline_sync(session, blob_hash=expected_hash, file_id=file_id)
        _ensure_sidecar(backend, model_id)
    except Exception as exc:
        # No free place is as temporary as no storage: try again later.
        full = pending_deletes.storage_full(exc)
        later = full or isinstance(exc, _NoPlace) or pending_deletes.unreachable(exc)
        if wait and later and path.is_file():
            logger.warning("store job %s waits for storage: %s", job_id, exc)
            with base.sync_session() as session:
                why = (
                    f"the storage drive is full; free up space on it ({exc})" if full else str(exc)
                )
                jobs.mark_waiting(session, job_id, why)
            return  # The reaper queues it again once the storage is back.
        with base.sync_session() as session:
            jobs.mark_failed(session, job_id, str(exc))
        # Spool intentionally left on disk for retry/debug.
        raise

    # Cleanup is best-effort and isolated in its own try/except (Task 6
    # review finding): it used to sit inside the try above, so a failure
    # here (e.g. the spool file vanishing out-of-band) would be caught by
    # the `except Exception` and overwrite the already-committed `done`
    # job/file state back to `failed`, leaving retry semantics incoherent
    # (retry would re-run a job whose file is already verified). A stray
    # spool file left behind after a successful store is just disk space,
    # not a correctness problem, so this only logs.
    try:
        path.unlink(missing_ok=True)
    except Exception:
        logger.warning("failed to remove spool file %s after successful store", path, exc_info=True)
