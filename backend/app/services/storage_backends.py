"""Multi-backend storage CRUD + resolution (Workstream C task C1 design
spec: "run MULTIPLE storage backends at once; each file's bytes live on one
PRIMARY backend").

CRUD lives here over the ``storage_backends``/``file_locations`` tables
(``app.models.storage``); this module owns the single-default invariant (a
partial unique index on ``storage_backends.is_default`` backs it at the DB
level -- ``set_default_backend`` flips it atomically in one statement) and
the delete guardrails (refuse to delete the last backend, the default
backend, or one any ``file_locations`` row still points at).

Secrets are Fernet-encrypted at rest via the SAME
``app.services.storage_config.encrypt_config_secret``/``decrypt_config_row``
seam the legacy single-backend ``settings`` row already used -- this module
never invents a second encryption path. Every CRUD getter returns the row
AS STORED (encrypted); callers that need the live config
(``backend_for_id``/``resolve_default_backend``/``resolve_backend_for_file``
below, or an API response) must explicitly decrypt/parse it, same as
``app.services.storage_config`` always required.

Async functions serve the API; sync twins serve Celery worker task bodies
(``app.tasks.base.sync_session``), mirroring the split ``app.tasks.base``
and ``app.services.storage_config`` already establish.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Callable, Hashable, Sequence
from pathlib import Path

import anyio
from billiard.exceptions import SoftTimeLimitExceeded
from blake3 import blake3
from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Blob, File, FileLocation, StorageBackendRow
from app.services.storage_config import decrypt_config_row, encrypt_config_secret
from app.storage import local
from app.storage.base import StorageBackend
from app.storage.config import (
    LocalConfig,
    SmbConfig,
    StorageConfig,
    parse_storage_config,
)
from app.storage.errors import StorageError
from app.storage.local import LocalStorageBackend
from app.storage.location import Location, location_of
from app.storage.registry import get_backend
from app.text import noun, plural

log = logging.getLogger(__name__)
# How long finding a local folder may take: a dead mount never answers.
LOCATE_TIMEOUT_S = 1.0

# -- bounded disk access ------------------------------------------------

_hung: dict[Hashable, threading.Thread] = {}
_places: dict[tuple[int, str, str], Location] = {}
_unreadable: set[tuple[int, str, str]] = set()


class Unanswered(TimeoutError):
    """Storage did not answer in time."""


class LocationUnknown(Exception):
    """A backend row whose folder cannot be worked out."""


_SAMPLE = 20
_HASHED = 3
_SAMPLE_TIMEOUT_S = 10.0


def bounded[T](key: Hashable, fn: Callable[[], T], timeout: float) -> T:
    """``fn()``, given ``timeout`` seconds. A call stuck in the kernel cannot
    be stopped, so it is left behind, and ``key`` fails at once until it ends."""
    stuck = _hung.get(key)
    if stuck is not None and stuck.is_alive():
        raise Unanswered(f"{key} is still not answering")
    box: list[tuple[bool, object]] = []

    def run() -> None:
        try:
            box.append((True, fn()))
        except BaseException as exc:  # noqa: BLE001 -- handed to the caller
            box.append((False, exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    if not box:
        _hung[key] = thread
        raise Unanswered(f"{key} did not answer in {timeout} s")
    ok, value = box[0]
    if not ok:
        raise value
    return value


# -- async: API-side ---------------------------------------------------


async def list_backends(db: AsyncSession) -> list[StorageBackendRow]:
    result = await db.execute(select(StorageBackendRow).order_by(StorageBackendRow.id))
    return list(result.scalars().all())


async def get_backend_row(db: AsyncSession, backend_id: int) -> StorageBackendRow:
    row = await db.get(StorageBackendRow, backend_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"storage backend {backend_id} not found")
    return row


async def get_default_backend_row(db: AsyncSession) -> StorageBackendRow | None:
    result = await db.execute(
        select(StorageBackendRow).where(StorageBackendRow.is_default.is_(True))
    )
    return result.scalar_one_or_none()


async def get_default_backend(db: AsyncSession) -> StorageBackendRow:
    row = await get_default_backend_row(db)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no default storage backend configured")
    return row


async def reject_overlapping_location(
    db: AsyncSession,
    settings: Settings,
    config: StorageConfig,
    *,
    exclude_id: int | None = None,
) -> None:
    """409 when ``config`` points at, inside or around another backend's
    folder. Saving a row without moving it is always allowed, so an already
    overlapping backend can still be edited."""
    rows = await list_backends(db)

    def clash() -> str | None:
        new = _locate(("new", config.model_dump_json()), settings, config)
        places = known_locations(settings, rows)
        if exclude_id in places and places[exclude_id].same(new):
            return None
        return next(
            (
                r.name
                for r in rows
                if r.id != exclude_id and r.id in places and new.overlaps(places[r.id])
            ),
            None,
        )

    try:
        await settle(settings, rows, LOCATE_TIMEOUT_S)
        name = await anyio.to_thread.run_sync(clash)
    except Unanswered:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "this folder does not answer; check the mount"
        ) from None
    if name is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"this location overlaps storage backend {name!r}; "
            "choose a separate folder, bucket or prefix",
        )


def _locate(key: Hashable, settings: Settings, config: StorageConfig) -> Location:
    if not isinstance(config, LocalConfig):
        return location_of(settings, config)  # no disk involved
    look = _looked_at(_root_of(settings, config))
    return Location(("local",), look.root.parts)


def _root_of(settings: Settings, config: LocalConfig) -> Path:
    return Path(config.root or settings.library_root)


def _looked_at(root: Path) -> local._Look:
    """A look at ``root``, waited for while it is young."""
    look = local.look_at(root)
    look.done.wait(look.remaining(LOCATE_TIMEOUT_S))
    if not look.done.is_set():
        raise Unanswered(f"{root} did not answer in {LOCATE_TIMEOUT_S} s")
    if look.error is not None:
        raise look.error
    return look


def _present(settings: Settings, config: LocalConfig) -> bool:
    try:
        return _looked_at(_root_of(settings, config)).state != "missing"
    except OSError:
        return False


async def settle(settings: Settings, rows: Sequence[StorageBackendRow], limit: float) -> None:
    """Wait for ``rows``'s local folders while holding no thread, so that the
    threaded work which follows never sits on one that hangs."""
    looks = []
    for row in rows:
        try:
            data, _ = decrypt_config_row(settings, dict(row.config))
            config = parse_storage_config(data)
        except Exception:  # noqa: BLE001 -- the threaded work reports it
            continue
        if isinstance(config, LocalConfig):
            looks.append(local.look_at(_root_of(settings, config)))
    await local.settle(looks, limit)


def _records_on(session: Session, backend_id: int) -> bool:
    used = select(FileLocation.file_id).where(FileLocation.backend_id == backend_id).limit(1)
    return session.scalar(used) is not None


def _records_files(backend_id: int) -> bool:
    from app.tasks import base

    with base.sync_session() as s:
        return _records_on(s, backend_id)


def open_row(settings: Settings, row_id: int, name: str, config: StorageConfig) -> StorageBackend:
    """``get_backend`` for a stored row: it knows what it should hold."""
    backend = get_backend(settings, config)
    if isinstance(backend, LocalStorageBackend):
        backend.label = f"storage backend {name!r}"
        backend.records_files = lambda: _records_files(row_id)
    return backend


def connections(settings: Settings, rows: Sequence[StorageBackendRow]) -> dict[int, bool | None]:
    """The local rows whose folder is not connected (``False``) or has not
    answered yet (``None``). Blocking: hold no database connection meanwhile."""
    found: dict[int, bool | None] = {}
    for row in rows:
        try:
            data, _ = decrypt_config_row(settings, dict(row.config))
            backend = open_row(settings, row.id, row.name, parse_storage_config(data))
            state = backend.status() if isinstance(backend, LocalStorageBackend) else True
            if state is not True:
                found[row.id] = state
        except Exception:  # noqa: BLE001 -- a status page must still render
            log.warning("could not check storage backend %r", row.name, exc_info=True)
    return found


async def wait_for_write(db: AsyncSession, backend: StorageBackend) -> None:
    """503 before taking a file in for a local folder that is not connected."""
    if isinstance(backend, LocalStorageBackend):
        await db.commit()  # a slow drive may take a while: hold no connection
        await backend.wait_connected()


def _address(settings: Settings, config: StorageConfig) -> tuple[object, ...]:
    """What says where the files are, leaving out credentials and options."""
    if isinstance(config, LocalConfig):
        return ("local", str(_root_of(settings, config)))
    if isinstance(config, SmbConfig):
        return ("smb", config.host, config.port, config.share, config.root)
    return ("s3", config.endpoint_url, config.bucket, config.prefix)


def _moved(settings: Settings, row: StorageBackendRow, config: StorageConfig) -> bool:
    data, _ = decrypt_config_row(settings, dict(row.config))
    return _address(settings, parse_storage_config(data)) != _address(settings, config)


def _holds(
    settings: Settings, config: StorageConfig, sample: list[tuple[str, int, str]]
) -> bool | None:
    """Whether ``config`` has any of ``sample``'s ``(key, size, hash)``: sizes
    first, then the content of the smallest few, all within one time limit.
    ``None``: it could not be reached."""
    sized: list[tuple[int, str, str]] = []
    rejected: list[str] = []

    def look() -> bool:
        backend = get_backend(settings, config)
        for key, size, digest in sample:
            with contextlib.suppress(StorageError):
                if backend.stat(key).size == size:
                    sized.append((size, key, digest))
        smallest = sorted(sized)[:_HASHED]
        for _size, key, digest in smallest:
            hasher = blake3()
            for chunk in backend.read(key):
                hasher.update(chunk)
            if hasher.hexdigest() == digest:
                return True
            rejected.append(key)
        return False

    try:
        return bounded(("sample", config.model_dump_json()), look, _SAMPLE_TIMEOUT_S)
    except Unanswered:
        return (bool(sized) and not rejected) if sized else None
    except Exception:  # noqa: BLE001 -- refused, no such host, bad credentials
        log.warning("could not look for files at the new address", exc_info=True)
        return None


async def address_problem(
    db: AsyncSession, settings: Settings, row: StorageBackendRow, config: StorageConfig
) -> str | None:
    """Why ``config`` should not replace ``row``'s address without asking:
    ``"files_not_found"``, ``"unreachable"`` or ``None``."""
    if not _moved(settings, row, config):
        return None
    found = await db.execute(
        select(File.storage_path, Blob.size, Blob.hash)
        .join(FileLocation, FileLocation.file_id == File.id)
        .join(Blob, Blob.hash == File.blob_hash)
        .where(FileLocation.backend_id == row.id)
        .order_by(func.random())
        .limit(_SAMPLE)
    )
    sample = [tuple(r) for r in found]
    if not sample:
        return None
    await db.commit()  # no connection held while the new address is read
    found = await anyio.to_thread.run_sync(_holds, settings, config, sample)
    if found:
        return None
    return "unreachable" if found is None else "files_not_found"


def make_root(settings: Settings, config: StorageConfig) -> None:
    """Create a local folder. Only for explicit setup, never in ordinary use."""
    if not isinstance(config, LocalConfig):
        return
    root = _root_of(settings, config)
    try:
        if _looked_at(root).state == "missing":
            root.mkdir(parents=True, exist_ok=True)
    except OSError:  # includes a folder that does not answer
        log.warning("could not create the storage folder %s", root, exc_info=True)


async def prepare_first_run(db: AsyncSession, settings: Settings) -> None:
    """Create the default folder of an install that has never held a file.
    Never stops the start: a row that cannot be read is logged."""
    try:
        await _first_run(db, settings)
    except Exception:  # noqa: BLE001
        await db.rollback()
        log.warning("could not prepare the default storage folder", exc_info=True)


async def _first_run(db: AsyncSession, settings: Settings) -> None:
    row = await _ensure_default_backend_row(db, settings)
    used = await db.scalar(select(File.id).limit(1))
    if used is None and len(await list_backends(db)) == 1:
        data, _ = decrypt_config_row(settings, dict(row.config))
        config = parse_storage_config(data)
        await anyio.to_thread.run_sync(make_root, settings, config)


def _row_location(settings: Settings, row: StorageBackendRow) -> Location:
    """``row``'s folder, remembered until the row changes. Never touches any
    other backend's disk."""
    key = (row.id, json.dumps(row.config, sort_keys=True), str(settings.library_root))
    if (found := _places.get(key)) is not None:
        return found
    try:
        data, _ = decrypt_config_row(settings, dict(row.config))
        config = parse_storage_config(data)
        place = _locate(key, settings, config)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        if key not in _unreadable:
            _unreadable.add(key)
            log.warning(
                "storage backend %r left out of the overlap check: %s", row.name, type(exc).__name__
            )
        raise LocationUnknown(f"cannot locate storage backend {row.name!r}") from exc
    _unreadable.discard(key)
    # A missing folder may be a symlink not yet mounted: ask again next time.
    if not isinstance(config, LocalConfig) or _present(settings, config):
        _places[key] = place
    return place


def known_locations(settings: Settings, rows: Sequence[StorageBackendRow]) -> dict[int, Location]:
    """Where each row points; rows that cannot be located are left out."""
    places = {}
    for row in rows:
        with contextlib.suppress(LocationUnknown):
            places[row.id] = _row_location(settings, row)
    return places


def overlapping_backends(
    settings: Settings, rows: Sequence[StorageBackendRow]
) -> dict[int, list[str]]:
    """For each row whose folder is, holds or sits inside another row's: the
    other rows' names."""
    if len(rows) < 2:
        return {}
    known = known_locations(settings, rows)
    places = [(row, known[row.id]) for row in rows if row.id in known]
    found = {
        row.id: [o.name for o, there in places if o.id != row.id and here.overlaps(there)]
        for row, here in places
    }
    return {i: names for i, names in found.items() if names}


def configured_location(settings: Settings, row: StorageBackendRow) -> Location:
    """A local ``row``'s folder as written, without touching the disk."""
    data, _ = decrypt_config_row(settings, dict(row.config))
    config = parse_storage_config(data)
    assert isinstance(config, LocalConfig)
    return Location(("local",), _root_of(settings, config).absolute().parts)


def location_for_id_sync(session: Session, settings: Settings, backend_id: int) -> Location:
    return _row_location(settings, get_backend_row_sync(session, backend_id))


async def create_backend(
    db: AsyncSession,
    settings: Settings,
    name: str,
    config: StorageConfig,
    *,
    is_default: bool = False,
) -> StorageBackendRow:
    row = StorageBackendRow(
        name=name, scheme=config.backend, config=encrypt_config_secret(settings, config)
    )
    await anyio.to_thread.run_sync(make_root, settings, config)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    if is_default:
        row = await set_default_backend(db, row.id)
    return row


async def update_backend(
    db: AsyncSession,
    settings: Settings,
    backend_id: int,
    *,
    name: str | None = None,
    config: StorageConfig | None = None,
) -> StorageBackendRow:
    row = await get_backend_row(db, backend_id)
    if name is not None:
        row.name = name
    if config is not None:
        used = select(FileLocation.file_id).where(FileLocation.backend_id == backend_id).limit(1)
        if _moved(settings, row, config) and await db.scalar(used) is None:
            await anyio.to_thread.run_sync(make_root, settings, config)
        row.scheme = config.backend
        row.config = encrypt_config_secret(settings, config)
    await db.commit()
    await db.refresh(row)
    return row


async def delete_backend(db: AsyncSession, backend_id: int) -> None:
    """Refuse to delete a backend that's the last one, the default one, or
    one any ``file_locations`` row still references -- deleting it out from
    under a file with bytes still physically there would orphan them with no
    way to read them back.
    """
    row = await get_backend_row(db, backend_id)
    total = (await db.execute(select(func.count()).select_from(StorageBackendRow))).scalar_one()
    if total <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "cannot delete the last storage backend")
    if row.is_default:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "cannot delete the default storage backend; set another one as default first",
        )
    in_use = (
        await db.execute(
            select(func.count())
            .select_from(FileLocation)
            .where(FileLocation.backend_id == backend_id)
        )
    ).scalar_one()
    if in_use:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"storage backend {backend_id} still holds {plural(in_use, 'file')}; "
            f"relocate {noun(in_use, 'it', 'them')} first",
        )
    await db.delete(row)
    await db.commit()


async def set_default_backend(db: AsyncSession, backend_id: int) -> StorageBackendRow:
    """Flip the single-default invariant with a clear-then-set pair inside one
    transaction: first drop the current default, then set the target.

    NOT a single ``UPDATE ... SET is_default=(id==:id)``: the partial unique
    index ``uq_storage_backends_is_default`` is NON-deferrable, so a multi-row
    UPDATE checks uniqueness per row as it scans. If the target row is set
    ``true`` before the old default is set ``false`` (which happens whenever
    the target's id sorts before the current default's), two ``true`` rows
    momentarily coexist and Postgres raises a duplicate-key error. Two
    statements never hold two ``true`` rows at any instant.
    """
    row = await get_backend_row(db, backend_id)
    await db.execute(
        update(StorageBackendRow)
        .where(StorageBackendRow.is_default.is_(True))
        .values(is_default=False)
    )
    await db.execute(
        update(StorageBackendRow).where(StorageBackendRow.id == backend_id).values(is_default=True)
    )
    await db.commit()
    await db.refresh(row)
    return row


async def backend_for_id(db: AsyncSession, settings: Settings, backend_id: int) -> StorageBackend:
    row = await get_backend_row(db, backend_id)
    data, _ = decrypt_config_row(settings, dict(row.config))
    return open_row(settings, row.id, row.name, parse_storage_config(data))


async def _ensure_default_backend_row(db: AsyncSession, settings: Settings) -> StorageBackendRow:
    """Self-heal: ``storage_backends`` should never be empty once the app has
    been migrated (the migration itself seeds exactly one default row) --
    an empty table here means something wiped it out from under a running
    install, or (in tests) the autouse truncation fixture between test
    functions. Every C2 write call site (``ingest``/``importing``/
    ``library``/the scanner) needs a REAL row to stamp ``files.backend_id``/
    ``file_locations.backend_id`` against, so -- unlike
    ``storage_config.get_active_config``'s read-only shim, which can just
    return an ad hoc ``LocalConfig()`` -- this must actually persist one.
    Reuses ``storage_config.get_active_config`` (same legacy-``settings``-row-
    or-``LocalConfig()`` fallback the shim already implements) as the
    source config, so a still-configured legacy install carries its real
    backend across rather than silently reverting to local disk.
    """
    row = await get_default_backend_row(db)
    if row is not None:
        return row
    from app.services.storage_config import get_active_config

    config = await get_active_config(db, settings)
    # One INSERT that is already the default (not create-then-promote): two
    # concurrent self-heals race on the partial unique index, and the loser
    # simply adopts the winner's row instead of leaving a stray non-default one.
    row = StorageBackendRow(
        name="Default",
        scheme=config.backend,
        config=encrypt_config_secret(settings, config),
        is_default=True,
    )
    if await db.scalar(select(File.id).limit(1)) is None:
        await anyio.to_thread.run_sync(make_root, settings, config)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await get_default_backend_row(db)
        if existing is None:
            raise
        return existing
    await db.refresh(row)
    return row


async def resolve_default_backend(
    db: AsyncSession, settings: Settings
) -> tuple[StorageBackend, int]:
    """The write target: the default backend + its id (for stamping
    ``files.backend_id``/inserting a ``file_locations`` row). Self-heals a
    missing default row first (see ``_ensure_default_backend_row``).
    """
    row = await _ensure_default_backend_row(db, settings)
    data, _ = decrypt_config_row(settings, dict(row.config))
    return open_row(settings, row.id, row.name, parse_storage_config(data)), row.id


async def resolve_backend_for_file(
    db: AsyncSession, settings: Settings, file: File
) -> StorageBackend:
    """The read source for ``file``: its own primary backend, or the
    default when ``backend_id`` is NULL (pre-migration-seed safety net --
    should not happen post-seed, but a NULL read must never explode).
    """
    if file.backend_id is not None:
        return await backend_for_id(db, settings, file.backend_id)
    backend, _ = await resolve_default_backend(db, settings)
    return backend


# -- sync: worker-side ---------------------------------------------------


def list_backends_sync(session: Session) -> list[StorageBackendRow]:
    result = session.execute(select(StorageBackendRow).order_by(StorageBackendRow.id))
    return list(result.scalars().all())


def get_backend_row_sync(session: Session, backend_id: int) -> StorageBackendRow:
    row = session.get(StorageBackendRow, backend_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"storage backend {backend_id} not found")
    return row


def get_default_backend_row_sync(session: Session) -> StorageBackendRow | None:
    result = session.execute(
        select(StorageBackendRow).where(StorageBackendRow.is_default.is_(True))
    )
    return result.scalar_one_or_none()


def get_default_backend_sync(session: Session) -> StorageBackendRow:
    row = get_default_backend_row_sync(session)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no default storage backend configured")
    return row


def create_backend_sync(
    session: Session,
    settings: Settings,
    name: str,
    config: StorageConfig,
    *,
    is_default: bool = False,
) -> StorageBackendRow:
    row = StorageBackendRow(
        name=name, scheme=config.backend, config=encrypt_config_secret(settings, config)
    )
    make_root(settings, config)
    session.add(row)
    session.commit()
    session.refresh(row)
    if is_default:
        row = set_default_backend_sync(session, row.id)
    return row


def update_backend_sync(
    session: Session,
    settings: Settings,
    backend_id: int,
    *,
    name: str | None = None,
    config: StorageConfig | None = None,
) -> StorageBackendRow:
    row = get_backend_row_sync(session, backend_id)
    if name is not None:
        row.name = name
    if config is not None:
        if _moved(settings, row, config) and not _records_on(session, backend_id):
            make_root(settings, config)
        row.scheme = config.backend
        row.config = encrypt_config_secret(settings, config)
    session.commit()
    session.refresh(row)
    return row


def delete_backend_sync(session: Session, backend_id: int) -> None:
    row = get_backend_row_sync(session, backend_id)
    total = session.execute(select(func.count()).select_from(StorageBackendRow)).scalar_one()
    if total <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "cannot delete the last storage backend")
    if row.is_default:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "cannot delete the default storage backend; set another one as default first",
        )
    in_use = session.execute(
        select(func.count()).select_from(FileLocation).where(FileLocation.backend_id == backend_id)
    ).scalar_one()
    if in_use:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"storage backend {backend_id} still holds {plural(in_use, 'file')}; "
            f"relocate {noun(in_use, 'it', 'them')} first",
        )
    session.delete(row)
    session.commit()


def set_default_backend_sync(session: Session, backend_id: int) -> StorageBackendRow:
    # Clear-then-set (see set_default_backend): the partial unique index is
    # non-deferrable, so a single SET is_default=(id==:id) can transiently
    # hold two true rows and 500 on a duplicate key.
    row = get_backend_row_sync(session, backend_id)
    session.execute(
        update(StorageBackendRow)
        .where(StorageBackendRow.is_default.is_(True))
        .values(is_default=False)
    )
    session.execute(
        update(StorageBackendRow).where(StorageBackendRow.id == backend_id).values(is_default=True)
    )
    session.commit()
    session.refresh(row)
    return row


def backend_opener_sync(
    session: Session, settings: Settings, backend_id: int
) -> Callable[[], StorageBackend]:
    """Reads the row now; opening it (which may touch its disk) is the call."""
    row = get_backend_row_sync(session, backend_id)
    data, _ = decrypt_config_row(settings, dict(row.config))
    config, name = parse_storage_config(data), row.name
    return lambda: open_row(settings, backend_id, name, config)


def backend_for_id_sync(session: Session, settings: Settings, backend_id: int) -> StorageBackend:
    return backend_opener_sync(session, settings, backend_id)()


def _ensure_default_backend_row_sync(session: Session, settings: Settings) -> StorageBackendRow:
    """Sync twin of ``_ensure_default_backend_row`` (worker world)."""
    row = get_default_backend_row_sync(session)
    if row is not None:
        return row
    from app.services.storage_config import get_active_config_sync

    config = get_active_config_sync(session, settings)
    return create_backend_sync(session, settings, "Default", config, is_default=True)


def resolve_default_backend_sync(
    session: Session, settings: Settings
) -> tuple[StorageBackend, int]:
    """Sync twin of ``resolve_default_backend`` -- self-heals a missing
    default row first (see ``_ensure_default_backend_row``).
    """
    row = _ensure_default_backend_row_sync(session, settings)
    data, _ = decrypt_config_row(settings, dict(row.config))
    return open_row(settings, row.id, row.name, parse_storage_config(data)), row.id


def resolve_backend_for_file_sync(
    session: Session, settings: Settings, file: File
) -> StorageBackend:
    if file.backend_id is not None:
        return backend_for_id_sync(session, settings, file.backend_id)
    backend, _ = resolve_default_backend_sync(session, settings)
    return backend
