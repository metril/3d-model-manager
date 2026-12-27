"""``relocate_model_storage`` Celery task (Workstream C multi-backend storage
design spec's "Relocate" section -- labeled task C2 in the shared spec, but
implemented here as task C3): moves or replicates every file of a model,
across ALL its revisions, from its current PRIMARY backend onto a TARGET
backend.

Reuses ``app.tasks.migrate``'s streaming copy-while-hashing-then-verify
pattern (a ``_chunks`` closure feeding ``dest.write`` while hashing, then
asserting ``result.hash`` against the expected hash) -- but per FILE rather
than per whole-tree walk, since a model's files can already span more than
one source backend (that's the whole point of Workstream C): each file
resolves its OWN current primary backend independently before copying.

**Content-dedup note:** physical storage here is layout-addressed, not
content-addressed -- the same blob referenced by two ``files`` rows at two
different ``storage_path`` keys exists as two independent physical objects
(see ``app.services.storage_backends`` module docstring). Relocating a file
therefore moves only THAT file's path; a sibling file elsewhere in the model
(or a different model entirely) that happens to share the same blob hash is
completely unaffected, even if it's never itself relocated.

**Verify-before-delete (move mode):** the target copy is streamed, hashed,
and verified -- and its ``file_locations`` row committed -- before anything
on the source is touched. Only once that's durably committed does this task
flip ``files.backend_id`` to the target and delete the source object/row.
This ordering (copy+verify+commit, THEN cut over, THEN delete source) means
a crash at any point before the delete leaves the source fully intact, so no
in-flight relocation can ever lose data -- the worst a crash can do is leave
extra bytes on the source backend that a later re-run of THIS SAME relocate
(current_backend_id already flipped to target) won't come back to clean up.
That stray-bytes case is a deliberately accepted, purely cosmetic trade-off:
it duplicates storage, but it never loses or orphans a DB reference.

Each file's copy + bookkeeping commits independently (its own
``base.sync_session()``), mirroring the scanner's per-chunk checkpoint
commits: a job that crashes partway through a large model leaves the
files already relocated exactly as they are (retryable no-ops, see below)
and picks back up on the remaining ones on retry.

Runs entirely in the worker's SYNC world -- see ``app.tasks.base``.
"""

from __future__ import annotations

import contextlib
import logging
import unicodedata
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from blake3 import blake3
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.importers.download import StagedFile
from app.models import File, FileLocation, Model, Revision
from app.models.tag_links import model_file_tags
from app.services import assembly_files, jobs, layout, pending_deletes, spool
from app.services.library import (
    AI_MADE,
    _escape_like,
    file_store_pending_sync,
    get_live_file_sync,
    lock_model_row_sync,
    move_target_clash,
    store_imported_file_sync,
    validate_move_target,
)
from app.services.storage_backends import (
    backend_for_id_sync,
    location_for_id_sync,
    resolve_backend_for_file_sync,
    resolve_default_backend_sync,
)
from app.services.storage_tree import rewrite_folder_path
from app.storage.base import StorageBackend
from app.storage.errors import StorageError, StorageKeyNotFound
from app.tasks import base
from app.tasks.celery_app import LONG_SOFT_TIME_LIMIT_S, LONG_TIME_LIMIT_S, celery_app

logger = logging.getLogger(__name__)


class MoveRejected(Exception):
    """A move failed re-validation at run time (nothing was touched)."""


MODES = frozenset({"move", "replicate"})


@celery_app.task(
    name="app.tasks.relocate.relocate_model_storage",
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def relocate_model_storage(job_id: str, model_id: int, target_backend_id: int, mode: str) -> None:
    settings = get_settings()
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)

    try:
        # The API validates `mode` before ever dispatching (a pydantic
        # `Literal["move", "replicate"]`), so this is defense-in-depth for a
        # task invoked directly -- raised INSIDE the try so it still runs
        # through the normal mark_failed path below rather than leaving the
        # job stuck `running` forever.
        if mode not in MODES:
            raise ValueError(f"unknown relocate mode: {mode!r}; expected one of {sorted(MODES)}")

        with base.sync_session() as s:
            file_ids = list(
                s.execute(
                    select(File.id)
                    .join(Revision, File.revision_id == Revision.id)
                    .where(Revision.model_id == model_id)
                    .order_by(File.id)
                ).scalars()
            )
            # Resolved once -- the target is fixed for the whole job, and a
            # `StorageBackend` instance carries no session state, so it's
            # safe to reuse across every per-file session opened below (same
            # posture as `app.tasks.migrate`'s `dest`).
            target_backend = backend_for_id_sync(s, settings, target_backend_id)

        for file_id in file_ids:
            with base.sync_session() as s:
                _relocate_one_file(s, settings, file_id, target_backend_id, target_backend, mode)
    except Exception as exc:
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise

    # Mark done in its OWN try (same posture as app.tasks.migrate): every
    # file that verified is already durably committed by this point, so a
    # post-success hiccup here must not misreport a genuinely-successful
    # relocate as failed.
    try:
        with base.sync_session() as s:
            jobs.mark_done(s, job_id)
    except Exception:
        logger.warning("relocate %s: succeeded but marking done failed", job_id, exc_info=True)


@celery_app.task(
    name="app.tasks.relocate.relocate_all_models",
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def relocate_all_models(job_id: str, target_backend_id: int, mode: str = "move") -> None:
    """Bulk "move the whole library onto backend X" (M8 F): the correct
    multi-backend replacement for the legacy ``migrate_storage`` -- relocates
    EVERY file across every model to the target using the exact same
    per-file, verify-before-delete, retryable path as
    ``relocate_model_storage`` (so ``files.backend_id`` + ``file_locations``
    stay accurate, unlike migrate which only flipped the default row's
    config). Files already primary on the target are skipped. The caller
    (``POST /settings/storage/backends/{id}/migrate``) sets the target as the
    write-default before dispatching, so new uploads also land there."""
    settings = get_settings()
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)

    try:
        if mode not in MODES:
            raise ValueError(f"unknown relocate mode: {mode!r}; expected one of {sorted(MODES)}")

        with base.sync_session() as s:
            file_ids = list(s.execute(select(File.id).order_by(File.id)).scalars())
            target_backend = backend_for_id_sync(s, settings, target_backend_id)

        for file_id in file_ids:
            with base.sync_session() as s:
                _relocate_one_file(s, settings, file_id, target_backend_id, target_backend, mode)
    except Exception as exc:
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise

    try:
        with base.sync_session() as s:
            jobs.mark_done(s, job_id)
    except Exception:
        logger.warning("relocate_all %s: succeeded but marking done failed", job_id, exc_info=True)


def _relocate_one_file(
    s: Session,
    settings: Settings,
    file_id: int,
    target_backend_id: int,
    target_backend: StorageBackend,
    mode: str,
) -> None:
    # Read the file's coordinates WITHOUT holding row locks (the copy below can
    # take a long time and must not block other writers); the locks are taken
    # only for the cutover re-check, which aborts if anything moved meanwhile.
    model_id = s.scalar(
        select(Revision.model_id)
        .join(File, File.revision_id == Revision.id)
        .where(File.id == file_id)
    )
    if model_id is None:
        return  # deleted since the job was enqueued -- nothing left to relocate
    file = s.get(File, file_id)
    if file is None:
        return

    orig_backend_id = file.backend_id
    if file.backend_id is not None:
        current_backend_id = file.backend_id
        source_backend = backend_for_id_sync(s, settings, current_backend_id)
    else:
        # NULL backend_id pre-seed safety net (mirrors
        # `resolve_backend_for_file_sync`) -- default.
        source_backend, current_backend_id = resolve_default_backend_sync(s, settings)

    if current_backend_id == target_backend_id:
        return  # already primary on the target: nothing to move/replicate

    storage_path = file.storage_path
    expected_hash = file.blob_hash

    source_at = location_for_id_sync(s, settings, current_backend_id)
    target_at = location_for_id_sync(s, settings, target_backend_id)
    aliased = source_at.same(target_at)
    if not aliased and source_at.overlaps(target_at):
        raise RuntimeError(
            "source and target storage overlap (one is inside the other); "
            "give one of them a separate folder"
        )

    location = s.get(FileLocation, (file.id, target_backend_id))
    needs_copy = location is None or location.verified_at is None
    s.commit()  # end the read transaction: no locks/snapshot held across the copy
    if not aliased and (needs_copy or mode == "move"):
        aliased = pending_deletes.shares_folder(
            target_backend, storage_path, source_backend, storage_path
        )
    if aliased:
        # Both backends reach the same object: copying would rewrite it onto
        # itself and deleting the "source" would destroy the only copy.
        if mode == "replicate":
            return
        queued = _cut_over(
            s,
            model_id,
            file,
            orig_backend_id,
            current_backend_id,
            target_backend_id,
            storage_path,
            aliased=True,
        )
    else:
        # The target copy exists before the row that names it: no delete of
        # that key may run in between.
        # Released before the cutover: an upload takes the model row and then
        # the name lock, so the name lock must not be held while taking the row.
        # The location row committed here guards the copy from then on.
        with pending_deletes.holding([storage_path]):
            if not needs_copy and mode == "move":
                needs_copy = not layout.object_matches(target_backend, storage_path, expected_hash)
            if needs_copy:
                pending_deletes.ensure_free(
                    [(target_backend_id, storage_path, expected_hash)], [file_id]
                )
                _copy_to_target(
                    source_backend, target_backend, file_id, storage_path, expected_hash
                )
                _record_location(s, file_id, target_backend_id)
                s.commit()
        if mode != "move":
            return
        # Read the copy back before the source goes.
        if not layout.object_matches(target_backend, storage_path, expected_hash):
            raise RuntimeError(f"target copy of file {file_id} ({storage_path!r}) does not verify")
        queued = _cut_over(
            s,
            model_id,
            file,
            orig_backend_id,
            current_backend_id,
            target_backend_id,
            storage_path,
            aliased=False,
        )
    pending_deletes.purge(settings, queued)


def _cut_over(
    s: Session,
    model_id: int,
    file: File,
    orig_backend_id: int | None,
    current_backend_id: int,
    target_backend_id: int,
    storage_path: str,
    *,
    aliased: bool,
) -> list[int]:
    """Point ``file``'s primary at the target and drop the source's location
    row in one commit, queueing the source object's delete in it (none when
    ``aliased``). A crash afterwards leaves at worst a stray source copy."""
    # Take the locks now (none were held during the copy) and make sure
    # nothing renamed/re-pointed the file during the copy (else the target
    # copy sits at a stale path; leave the source).
    lock_model_row_sync(s, model_id)
    s.refresh(file, with_for_update=True)
    if file.storage_path != storage_path or file.backend_id != orig_backend_id:
        s.rollback()
        return []
    file.backend_id = target_backend_id
    if aliased:
        _record_location(s, file.id, target_backend_id)
    source_location = s.get(FileLocation, (file.id, current_backend_id))
    if source_location is not None:
        s.delete(source_location)
    queued = [] if aliased else pending_deletes.queue_sync(s, [(current_backend_id, storage_path)])
    s.commit()
    return queued


def _copy_to_target(
    source_backend: StorageBackend,
    target_backend: StorageBackend,
    file_id: int,
    storage_path: str,
    expected_hash: str,
) -> None:
    # Same streaming-copy shape as `app.tasks.migrate`'s `_chunks` closure:
    # one pass, hashed by `write` itself. Checked against `files.blob_hash`,
    # which also catches a source object that was already corrupt.
    def _chunks():
        yield from source_backend.read(storage_path)

    result = target_backend.write(storage_path, _chunks())
    if result.hash != expected_hash:
        # Aborts THIS file only -- the source is untouched -- but fails the
        # whole job. A retry resumes from here.
        raise RuntimeError(f"hash mismatch relocating file {file_id} ({storage_path!r})")


def _record_location(s: Session, file_id: int, backend_id: int) -> None:
    now = datetime.now(UTC)
    location = s.get(FileLocation, (file_id, backend_id))
    if location is None:
        s.add(FileLocation(file_id=file_id, backend_id=backend_id, verified_at=now))
    else:
        location.verified_at = now


@celery_app.task(
    name="app.tasks.relocate.move_storage_folder",
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def move_storage_folder(job_id: str, src: str, new_prefix: str) -> None:
    """Re-root every file under folder ``src`` to ``new_prefix`` (same
    revision; see ``storage_tree.plan_folder_move``). Same verify-before-delete
    discipline as ``_relocate_one_file``: per file the bytes are copied to the
    new key on EVERY backend holding a copy and hash-checked, the DB row is
    repointed in one commit, and only then are the old objects deleted -- a
    crash before the commit leaves the old key authoritative, after it leaves
    at worst a stray old object."""
    settings = get_settings()
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)
    try:
        with base.sync_session() as s:
            file_ids = list(
                s.execute(
                    select(File.id)
                    .where(File.storage_path.like(f"{_escape_like(src)}/%", escape="\\"))
                    .order_by(File.id)
                ).scalars()
            )
        for file_id in file_ids:
            with base.sync_session() as s:
                _move_one_file(s, settings, file_id, src, new_prefix)
    except Exception as exc:
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise
    try:
        with base.sync_session() as s:
            jobs.mark_done(s, job_id)
    except Exception:
        logger.warning("move_folder %s: succeeded but marking done failed", job_id, exc_info=True)


def _move_one_file(s: Session, settings: Settings, file_id: int, src: str, new_prefix: str) -> None:
    # Same lock order as every other mover: model row first, then the file row.
    model_id = s.scalar(
        select(Revision.model_id)
        .join(File, File.revision_id == Revision.id)
        .where(File.id == file_id)
    )
    if model_id is None:
        return  # deleted
    lock_model_row_sync(s, model_id)
    file = s.execute(select(File).where(File.id == file_id).with_for_update()).scalar_one_or_none()
    if file is None or not file.storage_path.startswith(src + "/"):
        return  # deleted, or already moved by a previous (retried) run
    _move_file_to(s, settings, file, rewrite_folder_path(file.storage_path, src, new_prefix))


def _move_file_to(s: Session, settings: Settings, file: File, new: str) -> None:
    """Copy ``file``'s bytes to key ``new`` on EVERY backend holding a copy
    (hash-verified), repoint the row, re-key its per-file tags and commit in
    one go, then delete the old objects. No-op when already at ``new``."""
    old = file.storage_path
    if old == new:
        return
    expected = file.blob_hash

    holders: list[tuple[StorageBackend, str]] = []
    if file.backend_id is not None:
        primary_id = file.backend_id
        holders.append((backend_for_id_sync(s, settings, primary_id), old))
    else:
        primary_backend, primary_id = resolve_default_backend_sync(s, settings)
        holders.append((primary_backend, old))
    places = [location_for_id_sync(s, settings, primary_id)]
    holder_ids = [primary_id]
    for loc in s.execute(
        select(FileLocation).where(
            FileLocation.file_id == file.id, FileLocation.backend_id != primary_id
        )
    ).scalars():
        place = location_for_id_sync(s, settings, loc.backend_id)
        if any(place.same(p) for p in places):
            continue  # same objects as a holder already listed
        places.append(place)
        holder_ids.append(loc.backend_id)
        holders.append((backend_for_id_sync(s, settings, loc.backend_id), old))

    case_only = old != new and old.casefold() == new.casefold()
    # (backend, key) pairs THIS call created and may need to clean up. On a
    # case-insensitive backend `new` aliases `old`, so there only the temp key
    # is ever cleaned (deleting `new` would delete `old`).
    aliased: list[StorageBackend] = []  # holders where `new` resolves to `old`
    written: list[tuple[StorageBackend, str]] = []
    # Never overwrite: on a case-sensitive move an existing object at `new` is
    # foreign (no file row owns it), so abort this file rather than clobber it.
    if not case_only:
        for backend, _ in holders:
            if backend.exists(new):
                raise MoveRejected(f"target key {new!r} already holds an object")

    def _cleanup() -> None:
        stray = []
        for b, key in written:
            if key == new:
                stray.append((holder_ids[[h for h, _ in holders].index(b)], key))
                continue
            with contextlib.suppress(Exception):
                pending_deletes.delete_temp(b, key)
        if stray:
            from app.tasks import base as tasks_base

            with tasks_base.sync_session() as other:
                queued = pending_deletes.queue_sync(other, stray)
                other.commit()
            pending_deletes.purge(settings, queued)

    def _copy(backend: StorageBackend, src: str, dst: str, *, track: bool) -> None:
        def _chunks():
            yield from backend.read(src)

        result = backend.write(dst, _chunks())
        if track:
            written.append((backend, dst))
        if result.hash != expected:
            raise RuntimeError(f"hash mismatch moving file {file.id} ({old!r})")

    old_rel = file.rel_path
    try:
        # The copies exist before the row names them.
        pending_deletes.lock_sync(s, [new])
        pending_deletes.ensure_free([(i, new, expected) for i in holder_ids], [file.id])
        for backend, _ in holders:
            # The clash check guarantees no file lives at `new`, so an existing
            # object there means the backend folds case and it IS `old`.
            if case_only and backend.exists(new):
                aliased.append(backend)
                tmp = f"{new.rsplit('/', 1)[0]}/.tdmm-mv-{uuid.uuid4().hex}"
                _copy(backend, old, tmp, track=True)
                _copy(backend, tmp, new, track=False)
                pending_deletes.delete_temp(backend, tmp)
                written.remove((backend, tmp))
            else:
                _copy(backend, old, new, track=True)
        file.storage_path = new
        file.rel_path = "/".join(new.split("/")[_key_depth(old, old_rel) :])
        _rekey_file_tags(s, file, old_rel)
        assembly_files.rename_file(s, file.revision_id, old_rel, file.rel_path)
        queued = pending_deletes.queue_sync(
            s,
            [
                (holder_id, old)
                for holder_id, (backend, _) in zip(holder_ids, holders, strict=True)
                if backend not in aliased  # on a case-folding store `old` IS `new`
            ],
        )
        s.commit()
    except Exception:
        s.rollback()
        _cleanup()
        raise
    pending_deletes.purge(settings, queued)


def _key_depth(key: str, rel_path: str) -> int:
    """How many leading segments of ``key`` sit above ``rel_path``: two for a
    library layout, fewer for a file the scanner adopted where it was dropped."""
    return len(key.split("/")) - len(rel_path.split("/"))


def _rekey_file_tags(s: Session, file: File, old_rel: str) -> None:
    """Carry ``model_file_tags`` rows from ``old_rel`` to the file's new
    ``rel_path`` (tags are keyed by (model, rel_path), not file id). The old
    rows go only when no other revision of the model still has that path."""
    if old_rel == file.rel_path:
        return
    model_id = s.scalar(select(Revision.model_id).where(Revision.id == file.revision_id))
    t = model_file_tags
    tag_ids = list(
        s.execute(
            select(t.c.tag_id).where(t.c.model_id == model_id, t.c.rel_path == old_rel)
        ).scalars()
    )
    if not tag_ids:
        return
    s.execute(
        pg_insert(t)
        .values([{"model_id": model_id, "rel_path": file.rel_path, "tag_id": i} for i in tag_ids])
        .on_conflict_do_nothing()
    )
    s.flush()
    still_used = s.scalar(
        select(File.id)
        .join(Revision, Revision.id == File.revision_id)
        .where(Revision.model_id == model_id, File.rel_path == old_rel)
        .limit(1)
    )
    if still_used is None:
        s.execute(delete(t).where(t.c.model_id == model_id, t.c.rel_path == old_rel))


def _recheck_move(s: Session, file: File, new_rel: str) -> None:
    """Run-time twin of ``plan_file_moves``' checks, against fresh state
    (the file row is already locked by the caller)."""
    model_current = s.scalar(
        select(Model.current_revision_id)
        .join(Revision, Revision.model_id == Model.id)
        .where(Revision.id == file.revision_id)
    )
    if model_current != file.revision_id:
        raise MoveRejected(f"file {file.id} is not in the model's current revision")
    if PurePosixPath(file.rel_path).parts[0].casefold() == "_snapshots":
        raise MoveRejected(f"file {file.id} is a snapshot file")
    if (err := validate_move_target(new_rel)) is not None:
        raise MoveRejected(err)
    others = s.execute(
        select(File.rel_path).where(File.revision_id == file.revision_id, File.id != file.id)
    ).scalars()
    if (clash := move_target_clash(new_rel, others)) is not None:
        raise MoveRejected(f"{new_rel!r} conflicts with {clash!r}")
    if file_store_pending_sync(s, file):
        raise MoveRejected(f"file {file.id} is still being stored")


_TRANSIENT = (OSError, StorageError)
_PERMANENT = (StorageKeyNotFound, IsADirectoryError, NotADirectoryError)  # not worth retrying


@celery_app.task(
    name="app.tasks.relocate.move_model_files",
    bind=True,
    max_retries=3,
    retry_backoff=15,
    retry_backoff_max=120,
)
def move_model_files(self, job_id: str, model_id: int, moves: list[list]) -> None:
    """Rename/move individual files of a model's current revision
    (``moves`` = ``[[file_id, new_rel_path], ...]``). Per file: lock the row,
    re-validate against fresh state, then the same copy-verify-commit-delete
    as folder moves. Files already at their target are skipped, so a retry or
    re-run resumes a partial batch. A rejected move is recorded and the rest
    of the batch still runs; the job then fails listing the rejections.
    Transient storage errors retry (bounded) without failing the job."""
    settings = get_settings()
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)
    rejected: list[str] = []
    revision_ids: set[int] = set()
    try:
        for file_id, new_rel in moves:
            with base.sync_session() as s:
                # Same order as the API paths: model row first, then file row.
                lock_model_row_sync(s, model_id)
                file = s.execute(
                    select(File).where(File.id == file_id).with_for_update()
                ).scalar_one_or_none()
                if file is None:
                    continue  # deleted since the request
                revision_ids.add(file.revision_id)  # so a retry still queues the render
                if file.rel_path == new_rel:
                    continue  # already moved
                try:
                    _recheck_move(s, file, new_rel)
                except MoveRejected as exc:
                    s.rollback()
                    rejected.append(str(exc))
                    continue
                root = file.storage_path.split("/")[: _key_depth(file.storage_path, file.rel_path)]
                try:
                    _move_file_to(s, settings, file, "/".join([*root, new_rel]))
                except MoveRejected as exc:
                    s.rollback()
                    rejected.append(str(exc))
        with base.sync_session() as s:
            s.execute(update(Model).where(Model.id == model_id).values(updated_at=func.now()))
            s.commit()
            from app.tasks.pipeline import maybe_enqueue_assembly_for_revision_sync

            for revision_id in revision_ids:
                maybe_enqueue_assembly_for_revision_sync(s, revision_id)
        if rejected:
            raise RuntimeError("; ".join(rejected))
    except _TRANSIENT as exc:
        if self.request.retries < self.max_retries and not isinstance(exc, _PERMANENT):
            raise self.retry(exc=exc, countdown=min(15 * 2**self.request.retries, 120)) from exc
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise
    except Exception as exc:
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        raise
    try:
        with base.sync_session() as s:
            jobs.mark_done(s, job_id)
    except Exception:
        logger.warning("move_files %s: succeeded but marking done failed", job_id, exc_info=True)


# -- copying one file -------------------------------------------------------


@celery_app.task(
    name="app.tasks.relocate.copy_model_file",
    bind=True,
    max_retries=3,
    soft_time_limit=LONG_SOFT_TIME_LIMIT_S,
    time_limit=LONG_TIME_LIMIT_S,
)
def copy_model_file(
    self, job_id: str, file_id: int, revision_id: int, path: str, user_id: int
) -> None:
    """Copy a file to a new path of the same model's current version. The bytes
    go through the spool like an upload (read with no lock held), and the store
    job writes them without replacing anything."""
    settings = get_settings()
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)
    token = uuid.uuid4()
    staged_path = spool.spool_path(settings, token)
    created: list[int] = []
    try:
        _copy_model_file(settings, token, staged_path, file_id, revision_id, path, user_id, created)
    except _TRANSIENT as exc:
        if not created:
            staged_path.unlink(missing_ok=True)
            if self.request.retries < self.max_retries and not isinstance(exc, _PERMANENT):
                raise self.retry(exc=exc, countdown=15 * 2**self.request.retries) from exc
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        return
    except Exception as exc:
        if not created:  # else the new file's store job owns the spool file
            staged_path.unlink(missing_ok=True)
        with base.sync_session() as s:
            jobs.mark_failed(s, job_id, str(exc))
        return
    with base.sync_session() as s:
        jobs.mark_done(s, job_id)


def _copy_model_file(
    settings: Settings,
    token: uuid.UUID,
    staged_path: Path,
    file_id: int,
    revision_id: int,
    path: str,
    user_id: int,
    created: list[int],
) -> None:
    with base.sync_session() as s:
        source = get_live_file_sync(s, file_id)
        if source is None:
            raise ValueError("the file to copy is gone")
        blob_hash, key = source.blob_hash, source.storage_path
        kind, format_ = source.blob.kind, source.blob.format
        backend = resolve_backend_for_file_sync(s, settings, source)
    with base.sync_session() as s:
        done = s.scalar(
            select(File.id).where(
                File.revision_id == revision_id,
                File.rel_path == path,
                File.blob_hash == blob_hash,
            )
        )
        if done is not None:
            return  # a redelivered task: already copied
        target = s.get(Revision, revision_id)
        model = s.get(Model, target.model_id) if target is not None else None
        if model is None:
            raise ValueError("the model changed meanwhile: nothing was copied")
        destination = layout.file_key(model.slug, target.dir_name, path)
        new_backend, _ = resolve_default_backend_sync(s, settings)
    # A file nobody recorded sits there: the store would pick another name.
    if new_backend.exists(destination):
        raise ValueError(
            f"a file the library does not know is already at {path!r}: nothing was copied; "
            "choose another name"
        )
    spool.ensure_space(settings)
    hasher, size = blake3(), 0
    with staged_path.open("wb") as fh:
        for chunk in backend.read(key):
            hasher.update(chunk)
            size += fh.write(chunk)
    if hasher.hexdigest() != blob_hash:
        raise ValueError("the stored file does not match its record; scan the library")

    with base.sync_session() as s:
        model_id = s.scalar(select(Revision.model_id).where(Revision.id == revision_id))
        lock_model_row_sync(s, model_id)
        model = s.get(Model, model_id)
        revision = s.get(Revision, revision_id)
        if (
            model is None
            or model.deleted_at is not None
            or model.created_by_user_id != user_id
            or model.current_revision_id != revision_id
        ):
            raise ValueError("the model changed meanwhile: nothing was copied")
        others = s.scalars(select(File.rel_path).where(File.revision_id == revision_id))
        nfc = unicodedata.normalize
        if (
            clash := move_target_clash(nfc("NFC", path), (nfc("NFC", o) for o in others))
        ) is not None:
            if clash == path and s.scalar(
                select(File.id).where(
                    File.revision_id == revision_id,
                    File.rel_path == path,
                    File.blob_hash == blob_hash,
                )
            ):
                return  # a redelivered task: already copied
            raise ValueError(f"{path!r} is taken meanwhile by {clash!r}: nothing was copied")
        store_imported_file_sync(
            s,
            model=model,
            revision=revision,
            staged=StagedFile(
                token=token,
                spool_path=staged_path,
                blob_hash=blob_hash,
                size=size,
                rel_path=path,
                kind=kind,
                format_=format_,
            ),
            exact=True,
            source_meta={AI_MADE: "copy"},  # only tools copy this way
            created_by_user_id=user_id,
            created=created,
        )
