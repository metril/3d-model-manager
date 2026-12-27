"""The only code that deletes library objects, and the guard on writing them.

A delete is first queued as a ``pending_storage_deletes`` row in the same
transaction that drops the ``files`` row (``queue_sync``/``queue_async``), then
carried out by ``purge`` after that commit. A crash or failure leaves the row
for the reaper (``retry_sync``), and the scanner skips queued keys so leftover
bytes are not adopted again.

``purge`` removes an object only when, under an exclusive advisory lock on it,
no ``files``/``file_locations`` row on any backend resolves to the same
physical object. Anything that points a row at an object, or writes one before
its row is committed, takes the same lock shared (``lock_sync``/``lock_async``/
``holding``). The lock is keyed on the lower-cased file name, the one part of a
key that aliased, nested and case-folding backends all agree on. ``purge``
never waits for it: a busy or doubtful object is kept and retried. A backend
that cannot be reached is tried once per run; its other rows wait for the next.

Where two storage backends reach the same folder, a write can replace bytes
another ``files`` row uses. Every writer of a library object takes the lock,
asks (``ensure_free``/``shared``) and only then writes or commits the row. In
that setup the writers' lock is exclusive, so the answer stays true.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import re
import socket
import time
import unicodedata
import uuid
from collections.abc import Iterable, Iterator
from datetime import timedelta
from pathlib import PurePosixPath

import anyio
from billiard.exceptions import SoftTimeLimitExceeded
from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as BotoConnectionError
from fastapi import HTTPException, status
from smbprotocol.exceptions import SMBException, SMBOSError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models.library import File, Model, storage_name_fold_sql
from app.models.storage import FileLocation, PendingStorageDelete, StorageBackendRow
from app.services import layout
from app.services.storage_backends import (
    Unanswered,
    backend_for_id_sync,
    backend_opener_sync,
    bounded,
    get_default_backend_row_sync,
    location_for_id_sync,
    overlapping_backends,
    resolve_default_backend_sync,
)
from app.storage.base import StorageBackend
from app.storage.errors import StorageKeyNotFound, StorageNotConnected
from app.storage.s3 import S3StorageBackend
from app.storage.smb import SmbStorageBackend

log = logging.getLogger(__name__)
# A delete still failing after this long is dropped and its bytes left behind.
GIVE_UP_AFTER = timedelta(days=30)
# How long a writer waits for a delete in progress before giving up.
_WRITER_WAIT = "15s"
# How long asking whether two backends share a folder may take.
_PROBE_TIMEOUT_S = 20.0
# Pauses before a background writer asks for a busy lock again.
_WRITER_BACKOFF_S = (2, 5, 10)
# OS errors that condemn the whole backend, not one object.
_UNREACHABLE_ERRNOS = frozenset(
    {
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EHOSTDOWN,
        errno.EHOSTUNREACH,
        errno.EIO,
        errno.ENETDOWN,
        errno.ENETUNREACH,
        errno.ENOTCONN,
        errno.ESTALE,
        errno.ETIMEDOUT,
    }
)
_SHARED = text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))")
_SOLE = text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))")
_EXCLUSIVE = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:name, 0))")
# Exactly what an upload-replace appends to the row it is replacing.
_TOMBSTONE = re.compile(r"\.replaced-[0-9a-f]{32}$")
SHARED_OBJECT_MESSAGE = (
    "another stored file uses this same place through an overlapping storage location; "
    "use a different name or ask an admin to give each location its own folder"
)

Target = tuple[int | None, str]  # (backend_id, key); None = the default backend


# -- writers -----------------------------------------------------------------


def _fold(name: str) -> str:
    """``name`` without the differences some storage ignores."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _lock_name(key: str) -> str:
    return "object:" + _fold(PurePosixPath(key).name)


def _locations_overlap(session: Session) -> bool:
    rows = session.scalars(select(StorageBackendRow)).all()
    return bool(overlapping_backends(get_settings(), rows))


async def _locations_overlap_async(db: AsyncSession) -> bool:
    """``_locations_overlap`` with the disk work off the event loop."""
    rows = (await db.scalars(select(StorageBackendRow))).all()
    if len(rows) < 2:
        return False
    return bool(await anyio.to_thread.run_sync(overlapping_backends, get_settings(), rows))


def _lock_steps(keys: Iterable[str], sole: bool) -> list[tuple]:
    return [
        (text(f"SET LOCAL lock_timeout = '{_WRITER_WAIT}'"), {}),
        *((_SOLE if sole else _SHARED, {"name": n}) for n in sorted({_lock_name(k) for k in keys})),
        (text("SET LOCAL lock_timeout TO DEFAULT"), {}),
    ]


@contextlib.contextmanager
def _busy_as_503() -> Iterator[None]:
    try:
        yield
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":  # lock_not_available
            raise
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "a file with this name is being deleted; try again in a moment",
        ) from None


def lock_sync(session: Session, keys: Iterable[str]) -> None:
    """Hold off deletes of ``keys`` until ``session``'s transaction ends.

    For background writers, which have nobody to retry for them: a busy lock
    is asked for again after a pause. A savepoint keeps what the transaction
    already holds, so nothing is redone."""
    steps = _lock_steps(keys, _locations_overlap(session))
    for delay in (*_WRITER_BACKOFF_S, None):
        try:
            with _busy_as_503(), session.begin_nested():
                for stmt, params in steps:
                    session.execute(stmt, params)
            return
        except HTTPException:
            if delay is None:
                raise
            time.sleep(delay)


async def lock_async(db: AsyncSession, keys: Iterable[str]) -> None:
    sole = await _locations_overlap_async(db)
    with _busy_as_503():
        for stmt, params in _lock_steps(keys, sole):
            await db.execute(stmt, params)


@contextlib.contextmanager
def holding(keys: Iterable[str]) -> Iterator[None]:
    """``lock_sync`` for a span that commits its own session part way."""
    from app.tasks import base

    with base.sync_session() as s:
        lock_sync(s, keys)
        yield


# -- queueing ----------------------------------------------------------------


def targets_sync(session: Session, file: File) -> list[Target]:
    """Every stored copy of ``file``: its primary and each replica. None for a
    row never stored: whatever is at its key may not be ours."""
    if file.verified_at is None:
        return []
    ids = {file.backend_id} | set(
        session.scalars(select(FileLocation.backend_id).where(FileLocation.file_id == file.id))
    )
    # The replica row for a NULL primary names the same copy: once is enough.
    if file.backend_id is None and (default := get_default_backend_row_sync(session)):
        ids -= {None} if default.id in ids else set()
    return [(i, file.storage_path) for i in ids]


def _stored_hashes(targets: list[Target]):
    """What is stored at the keys of ``targets``, asked while the rows are there."""
    return select(File.storage_path, File.blob_hash).where(
        File.storage_path.in_([k for _, k in targets]), File.verified_at.is_not(None)
    )


def _rows(targets: list[Target], hashes: dict[str, str]) -> list[PendingStorageDelete]:
    return [
        PendingStorageDelete(backend_id=b, key=k, blob_hash=hashes.get(k))
        for b, k in dict.fromkeys(targets)
    ]


def queue_sync(session: Session, targets: Iterable[Target]) -> list[int]:
    """Record ``targets`` in the caller's transaction; ``purge`` after commit."""
    targets = list(targets)
    rows = _rows(targets, dict(session.execute(_stored_hashes(targets)).all()))
    session.add_all(rows)
    session.flush()
    return [r.id for r in rows]


async def queue_async(db: AsyncSession, targets: Iterable[Target]) -> list[int]:
    targets = list(targets)
    rows = _rows(targets, dict((await db.execute(_stored_hashes(targets))).all()))
    db.add_all(rows)
    await db.flush()
    return [r.id for r in rows]


def pending_keys(session: Session, keys: Iterable[str]) -> set[str]:
    keys = list(keys)
    if not keys:
        return set()
    return set(
        session.execute(
            select(PendingStorageDelete.key).where(PendingStorageDelete.key.in_(keys))
        ).scalars()
    )


# -- deleting ----------------------------------------------------------------


def unreachable(exc: BaseException) -> bool:
    """Whether ``exc`` means the backend itself cannot be reached."""
    if isinstance(exc, (ConnectionError, TimeoutError, socket.gaierror, StorageNotConnected)):
        return True
    if isinstance(exc, (BotoConnectionError, HTTPClientError)):
        return True
    if isinstance(exc, OSError):
        return exc.errno in _UNREACHABLE_ERRNOS
    if isinstance(exc, SMBException):
        return not isinstance(exc, SMBOSError)
    # smbprotocol reports a failed connect as a bare ValueError.
    return isinstance(exc, ValueError) and str(exc).startswith("Failed to connect to ")


# STATUS_DISK_FULL, STATUS_QUOTA_EXCEEDED
_SMB_FULL = (0xC000007F, 0xC0000044)
_S3_FULL = ("XMinioStorageFull", "XMinioAdminBucketQuotaExceeded", "QuotaExceeded")


def storage_full(exc: BaseException) -> bool:
    """Whether a write failed because the storage, or a quota on it, is full."""
    if isinstance(exc, ClientError):
        return exc.response.get("Error", {}).get("Code") in _S3_FULL
    if getattr(exc, "ntstatus", None) in _SMB_FULL:
        return True
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)


def mark_down(down: set[int], backend_id: int, exc: BaseException) -> None:
    """Record in ``down`` that a backend failed with an ``unreachable`` error.

    EIO is what a timed-out network mount reports, but also one bad sector, so
    it takes a second failure to skip the backend. The first is remembered as
    the negated id."""
    if getattr(exc, "errno", None) == errno.EIO and -backend_id not in down:
        down.add(-backend_id)
    else:
        down.add(backend_id)


class _Skipped(Exception):
    """A queued delete left for a later run: a backend it needs is down."""


@contextlib.contextmanager
def _blaming(backend: StorageBackend) -> Iterator[None]:
    """Note on a connection failure which backend it came from."""
    try:
        yield
    except Exception as exc:
        if unreachable(exc):
            exc.unreachable_backend = backend
        raise


def _remove_probe(backend: StorageBackend, key: str, failure: BaseException | None) -> None:
    """Best-effort probe cleanup; never a second wait on a backend that just
    failed to answer."""
    if getattr(failure, "unreachable_backend", None) is backend:
        return
    try:
        delete_temp(backend, key)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        log.debug("could not remove probe %s", key, exc_info=True)


def delete_collecting(targets: Iterable[tuple[StorageBackend, int | None, str]]) -> list[Target]:
    """Delete each ``(backend, backend_id, key)``; return the failures. Only
    ``purge`` may call this: it does no safety check of its own. An unreachable
    backend raises instead."""
    failed: list[Target] = []
    for be, backend_id, key in targets:
        try:
            be.delete(key)
        except StorageKeyNotFound:
            pass
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            if unreachable(exc):
                raise
            if getattr(exc, "errno", None) == errno.ENAMETOOLONG:
                continue  # never stored
            log.warning("storage delete failed for %s; queued for retry", key, exc_info=True)
            failed.append((backend_id, key))
    return failed


def delete_temp(backend: StorageBackend, key: str) -> None:
    """Remove one of the app's own uniquely named probe or staging objects."""
    if not PurePosixPath(key).name.startswith(".tdmm-"):
        raise ValueError(f"not a temporary object: {key!r}")
    backend.delete(key)


def remove_own_write(backend: StorageBackend, key: str) -> None:
    """Undo a ``write_new`` that just made ``key``; nothing else may use this."""
    backend.delete(key)


def _folds(backend: StorageBackend, folder: str) -> bool:
    """Whether names differing only in case or Unicode form are one object on
    ``backend``."""
    if isinstance(backend, SmbStorageBackend):
        return True
    if isinstance(backend, S3StorageBackend):
        return False
    name = f".tdmm-probe-{uuid.uuid4().hex}-\u00e9"
    failure = None
    try:
        with _blaming(backend):
            backend.write(folder + name, [b"tdmm-probe"])
            return any(
                backend.exists(folder + twin)
                for twin in (name.upper(), unicodedata.normalize("NFD", name))
            )
    except Exception as exc:
        failure = exc
        raise
    finally:
        _remove_probe(backend, folder + name, failure)


def _folder(key: str) -> str:
    return key.rsplit("/", 1)[0] + "/" if "/" in key else ""


def shares_folder(a: StorageBackend, key_a: str, b: StorageBackend, key_b: str) -> bool:
    """Whether a probe written beside ``key_a`` on ``a`` shows up beside
    ``key_b`` on ``b``: for aliases the configs can't reveal."""
    name = f".tdmm-probe-{uuid.uuid4().hex}"
    probe = _folder(key_a) + name
    failure = None
    try:
        with _blaming(a):
            a.write(probe, [b"tdmm-probe"])
        with _blaming(b):
            return b.exists(_folder(key_b) + name)
    except Exception as exc:
        failure = exc
        raise
    finally:
        _remove_probe(a, probe, failure)


def _same_object(
    session: Session,
    settings: Settings,
    backend: StorageBackend,
    backend_id: int,
    key: str,
    other_id: int,
    other_key: str,
    down: set[int],
) -> bool:
    a = PurePosixPath(key).parts
    b = PurePosixPath(other_key).parts
    la = [_fold(p) for p in a]
    lb = [_fold(p) for p in b]
    n = min(len(la), len(lb))
    if la[-n:] != lb[-n:]:
        return False  # one physical object always means one key ends the other
    mine = location_for_id_sync(session, settings, backend_id)
    theirs = location_for_id_sync(session, settings, other_id)
    if mine.namespace == theirs.namespace:
        full_a, full_b = [*mine.parts, *a], [*theirs.parts, *b]
        if full_a == full_b:
            return True
        if [_fold(p) for p in full_a] == [_fold(p) for p in full_b]:
            return mine.fold or theirs.fold or _folds(backend, _folder(key))
    if mine.same(theirs):
        return False
    if other_id in down:
        raise _Skipped
    open_other = backend_opener_sync(session, settings, other_id)

    def probe() -> bool:
        with _blaming(open_other):
            other = open_other()
        try:
            # Probe from the other side: the disk being emptied may have no room.
            try:
                return shares_folder(other, other_key, backend, key)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                if getattr(exc, "unreachable_backend", None) is other:
                    raise
                return shares_folder(backend, key, other, other_key)
        except Exception as exc:
            if getattr(exc, "unreachable_backend", None) is other:
                exc.unreachable_backend = open_other
            raise

    try:
        shared = bounded(("probe", other_id), probe, _PROBE_TIMEOUT_S)
    except Exception as exc:
        if not (
            isinstance(exc, Unanswered) or getattr(exc, "unreachable_backend", None) is open_other
        ):
            raise
        log.warning("backend %s is unreachable; deletes that need it wait", other_id, exc_info=True)
        mark_down(down, other_id, exc)
        raise _Skipped from None
    if not shared:
        return False
    return a[-1] == b[-1] or _folds(backend, _folder(key))


def _in_use(
    session: Session,
    settings: Settings,
    backend: StorageBackend,
    backend_id: int,
    key: str,
    down: set[int],
    exclude: frozenset[int] = frozenset(),
    blob_hash: str | None = None,
) -> bool:
    """Whether a row resolves to the object at ``key``. ``exclude`` and
    ``blob_hash`` leave out rows a write would not harm."""
    pure = PurePosixPath(key)
    if pure.name == layout.SIDECAR_NAME and len(pure.parts) == 2:
        if session.scalar(select(Model.id).where(Model.slug == pure.parts[0]).limit(1)):
            return True
        # One that names another model, or nothing readable, is not ours to lose.
        owner = layout.sidecar_owner(backend, pure.parts[0])
        return owner is None or session.get(Model, owner) is not None
    match = text(
        f"{storage_name_fold_sql('files.storage_path')} = {storage_name_fold_sql(':key')}"
    ).bindparams(key=key)
    # One physical object always means one key ends the other.
    mine = [_fold(p) for p in pure.parts]
    files = []
    columns = select(File.id, File.storage_path, File.backend_id, File.rel_path, File.blob_hash)
    for row in session.execute(columns.where(match)):
        if row.id in exclude or (blob_hash is not None and row.blob_hash == blob_hash):
            continue
        # The row a new write under the same key is replacing. Folded: storage
        # that ignores case takes a new spelling for the same name.
        if (
            blob_hash is not None
            and _fold(row.storage_path) == _fold(key)
            and _TOMBSTONE.search(row.rel_path)
        ):
            continue
        theirs = [_fold(p) for p in PurePosixPath(row.storage_path).parts]
        n = min(len(mine), len(theirs))
        if mine[-n:] == theirs[-n:]:
            files.append((row.id, row.storage_path, row.backend_id))
    if not files:
        return False
    replicas: dict[int, set[int]] = {}
    for file_id, other_id in session.execute(
        select(FileLocation.file_id, FileLocation.backend_id).where(
            FileLocation.file_id.in_([f[0] for f in files])
        )
    ):
        replicas.setdefault(file_id, set()).add(other_id)
    default = get_default_backend_row_sync(session)
    for file_id, other_key, primary in files:
        # An unsettled row may be written to any backend.
        if primary is None and _fold(PurePosixPath(other_key).as_posix()) == _fold(str(pure)):
            return True
        ids = {primary or (default.id if default else backend_id)} | replicas.get(file_id, set())
        if any(
            _same_object(session, settings, backend, backend_id, key, i, other_key, down)
            for i in ids
        ):
            return True
    return False


def shared(
    session: Session,
    settings: Settings,
    backend_id: int | None,
    key: str,
    blob_hash: str,
    exclude: Iterable[int] = (),
    raise_unreachable: bool = False,
) -> bool:
    """Whether writing ``blob_hash`` to ``key`` could change bytes another row
    uses; True when in doubt. ``backend_id`` None is the default backend. Take
    the lock on ``key`` first."""
    # With a single backend nothing can reach another row's object.
    if len(session.scalars(select(StorageBackendRow.id).limit(2)).all()) < 2:
        return False
    try:
        if backend_id is None:
            backend, backend_id = resolve_default_backend_sync(session, settings)
        else:
            backend = backend_for_id_sync(session, settings, backend_id)
        return _in_use(
            session, settings, backend, backend_id, key, set(), frozenset(exclude), blob_hash
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        if raise_unreachable and unreachable(exc):
            raise
        log.warning("could not tell whether %s is shared; not writing it", key, exc_info=True)
        return True


class SharedObject(HTTPException):
    """A write refused: 409 for a request, a readable message for a job."""

    def __init__(self) -> None:
        super().__init__(status.HTTP_409_CONFLICT, SHARED_OBJECT_MESSAGE)

    def __str__(self) -> str:
        return SHARED_OBJECT_MESSAGE


def ensure_free(
    writes: Iterable[tuple[int | None, str, str]],
    exclude: Iterable[int] = (),
    *,
    raise_unreachable: bool = False,
) -> None:
    """Raise ``SharedObject`` if any ``(backend_id, key, blob_hash)`` is
    ``shared``. ``exclude``: the rows being written or replaced."""
    from app.tasks import base

    settings, exclude = get_settings(), frozenset(exclude)
    with base.sync_session() as s:
        for backend_id, key, blob_hash in writes:
            if shared(s, settings, backend_id, key, blob_hash, exclude, raise_unreachable):
                raise SharedObject


async def ensure_free_async(
    writes: list[tuple[int | None, str, str]], exclude: Iterable[int] = ()
) -> None:
    await anyio.to_thread.run_sync(ensure_free, writes, frozenset(exclude))


def sidecar_shared(key: str) -> bool:
    """Whether some ``files`` row may be the object a sidecar write to ``key``
    would replace. Sidecars of different models cannot collide."""
    from app.tasks import base

    with base.sync_session() as s:
        if len(s.scalars(select(StorageBackendRow.id).limit(2)).all()) < 2:
            return False
        match = text(
            f"{storage_name_fold_sql('files.storage_path')} = {storage_name_fold_sql(':key')}"
        ).bindparams(key=key)
        mine = [_fold(p) for p in PurePosixPath(key).parts]
        for path in s.scalars(select(File.storage_path).where(match)):
            theirs = [_fold(p) for p in PurePosixPath(path).parts]
            n = min(len(mine), len(theirs))
            if mine[-n:] == theirs[-n:]:
                return True
    return False


def _purge_one(session: Session, settings: Settings, row_id: int, down: set[int]) -> bool:
    """Carry out one queued delete; True when the queue entry is gone."""
    row = session.scalar(
        select(PendingStorageDelete)
        .where(PendingStorageDelete.id == row_id)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        return False  # done, dropped by a re-upload, or another worker's
    if not session.scalar(_EXCLUSIVE, {"name": _lock_name(row.key)}):
        return False  # being written or deleted: retried later
    key = row.key
    backend_id = row.backend_id
    skipped = False
    try:
        if row.backend_id is None:
            backend, backend_id = resolve_default_backend_sync(session, settings)
        else:
            backend = backend_for_id_sync(session, settings, backend_id)
        if backend_id in down:
            raise _Skipped
        try:
            gone = not backend.exists(key)
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise
            gone = True
        keep = gone or _in_use(session, settings, backend, backend_id, key, down)
        failed = [] if keep else delete_collecting([(backend, row.backend_id, key)])
    except SoftTimeLimitExceeded:
        raise
    except _Skipped:
        skipped = True
        failed = [(row.backend_id, key)]
    except Exception as exc:
        if unreachable(exc) and backend_id is not None:
            mark_down(down, backend_id, exc)
        log.warning("could not delete %s; kept for retry", key, exc_info=True)
        failed = [(row.backend_id, key)]
    if failed:
        if not skipped:
            row.attempts += 1  # for the record: an absent NAS must not use up a quota
        expired = session.scalar(
            select(PendingStorageDelete.created_at < func.now() - GIVE_UP_AFTER).where(
                PendingStorageDelete.id == row_id
            )
        )
        if not expired:
            return False
        log.error("giving up deleting %s after %d days", key, GIVE_UP_AFTER.days)
    session.execute(delete(PendingStorageDelete).where(PendingStorageDelete.id == row_id))
    return True


def purge(settings: Settings, ids: Iterable[int], down: set[int] | None = None) -> int:
    """Carry out queued deletes, each in its own short transaction. Call only
    after the queueing transaction committed. Returns how many were cleared.

    ``down`` collects unreachable backend ids; pass one set to share it across
    the calls of one request or run."""
    from app.tasks import base

    down = set() if down is None else down
    cleared = 0
    for row_id in ids:
        try:
            with base.sync_session() as s:
                cleared += _purge_one(s, settings, row_id, down)
                s.commit()
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            log.warning("queued delete %s failed; kept for retry", row_id, exc_info=True)
    return cleared


async def purge_async(settings: Settings, ids: list[int], down: set[int] | None = None) -> None:
    if ids:
        await anyio.to_thread.run_sync(purge, settings, ids, down)


def retry_sync(session: Session, settings: Settings, down: set[int] | None = None) -> int:
    """Retry every queued delete (the reaper); returns how many were cleared."""
    ids = list(session.scalars(select(PendingStorageDelete.id).order_by(PendingStorageDelete.id)))
    session.commit()
    return purge(settings, ids, down)
