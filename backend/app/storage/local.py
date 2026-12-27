"""Local filesystem :class:`~app.storage.base.StorageBackend` (SPEC "Storage
layer").

Atomicity: both ``write`` and ``copy`` stage their result in a temp file in
the *same directory* as the final destination -- named with a distinctive
``.tdmm-tmp-`` prefix so ``walk`` can filter out any in-flight or
crash-abandoned staging files -- then ``fsync`` it and publish it with a
single ``os.replace``, atomic because temp file and destination share a
filesystem. On any failure the temp file is removed and the exception
re-raised; a pre-existing file at the destination is never touched until the
replace succeeds. (Fsyncing the *parent directory* to durably persist the
rename itself is deliberately out of scope for M1 -- an acceptable,
documented tradeoff; see the comment in ``write()``.)

Fast copy: ``copy`` first attempts an FICLONE reflink (near-instant,
copy-on-write clone -- supported by btrfs/XFS/etc, not by e.g. ext4/tmpfs)
via ``fcntl.ioctl``; on ``OSError`` (unsupported filesystem, cross-device,
...) it falls back to ``shutil.copyfile``. Both paths write into the same
staging temp file before the atomic replace.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import anyio
import anyio.from_thread
from blake3 import blake3

from app.storage.base import EntryInfo, StatResult, WriteResult, is_system_dir
from app.storage.errors import StorageError, StorageKeyNotFound, StorageNotConnected

_READ_CHUNK_SIZE = 1024 * 1024  # 1 MiB

# Prefix for staging temp files created by write()/copy() so walk() can filter
# them out (e.g. if a walk races an in-flight write, or a crash leaves one
# behind) and so they're easy to recognize/clean up by hand.
_TMP_PREFIX = ".tdmm-tmp-"

# ``fcntl`` doesn't expose FICLONE as a named constant on every Python
# build (CPython's fcntl module only wraps a fixed constant list). It's a
# fixed Linux ioctl request code (see <linux/fs.h>: `_IOW(0x94, 9, int)`),
# identical across x86_64/aarch64, so fall back to the literal value.
try:
    _FICLONE = fcntl.FICLONE
except AttributeError:  # pragma: no cover - depends on platform/python build
    _FICLONE = 0x40049409


def is_empty(root: Path) -> bool:
    """Whether ``root`` holds nothing of the user's. Stops at the first entry."""
    with os.scandir(root) as entries:
        return all(is_system_dir(e.name) or e.name == "lost+found" for e in entries)


# How long a write waits for a slow drive to answer (a spin-up takes seconds),
# and how long a status page does.
WRITE_TIMEOUT_S = 30.0
STATUS_TIMEOUT_S = 1.0
# A look this old is no longer just slow: no shared thread (the event loop, the
# request thread pool) waits for it any longer.
_BUSY_AFTER_S = 2.0


class _Look:
    """One look at a root, in its own thread and shared by all who ask while it
    runs: a call stuck in the kernel cannot be stopped."""

    def __init__(self, path: Path) -> None:
        self.path = self.root = path
        self.started = time.monotonic()
        self.done = threading.Event()
        self.state = "missing"
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.root = self.path.resolve()
            self.state = "empty" if is_empty(self.root) else "ok"
        except (FileNotFoundError, NotADirectoryError):
            pass
        except BaseException as exc:  # noqa: BLE001 -- handed to the callers
            self.error = exc
        finally:
            self.done.set()

    def remaining(self, limit: float) -> float:
        """What is left of ``limit`` seconds, counted from the start of the look."""
        return max(0.0, self.started + limit - time.monotonic())

    def left(self) -> float:
        return self.remaining(WRITE_TIMEOUT_S)


_looks_lock = threading.Lock()
_looks: dict[Path, _Look] = {}
_connected: dict[Path, bool] = {}  # the last answer, for status pages


def look_at(path: Path) -> _Look:
    """The look running at ``path``, or a new one: at most one thread per folder."""
    with _looks_lock:
        look = _looks.get(path)
        if look is None or look.done.is_set():
            look = _looks[path] = _Look(path)
            threading.Thread(target=look.run, daemon=True).start()
        return look


async def settle(looks: Iterable[_Look], limit: float) -> None:
    """Wait, holding no thread, until each look answers or is ``limit`` old."""
    looks = list(looks)
    while any(not look.done.is_set() and look.remaining(limit) for look in looks):
        await anyio.sleep(0.02)


def _in_shared_thread() -> bool:
    """On the event loop or in the request thread pool, where others queue up."""
    try:
        anyio.from_thread.check_cancelled()
        return True
    except Exception:  # noqa: BLE001 -- "not a worker thread" differs by version
        pass
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _utc(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, tz=UTC)


class LocalStorageBackend:
    """Stores files under a single ``root`` directory on local disk."""

    def __init__(self, root: Path | str) -> None:
        # No disk access here (a hung mount would hang the caller), and never
        # created: a missing folder is a drive that isn't there.
        self._path = Path(root)
        self._root: Path | None = None
        self.label = "local storage"
        # Whether the database records files here; asked only about an empty root.
        self.records_files: Callable[[], bool] = lambda: False

    @property
    def root(self) -> Path:
        if self._root is None:
            self._root = self._path.resolve()
        return self._root

    def check_connected(self) -> None:
        """Raise ``StorageNotConnected`` if the root does not answer, is missing,
        or is empty although files are recorded on it."""
        look = look_at(self._path)
        limit = min(_BUSY_AFTER_S, WRITE_TIMEOUT_S) if _in_shared_thread() else WRITE_TIMEOUT_S
        look.done.wait(look.remaining(limit))
        self._judge(look)

    async def wait_connected(self) -> None:
        """``check_connected`` for a request: holds no thread while it waits."""
        look = look_at(self._path)
        await settle([look], WRITE_TIMEOUT_S)
        await anyio.to_thread.run_sync(self._judge, look)

    def status(self) -> bool | None:
        """Connected or not, for a status page; ``None`` while a slow drive has
        not answered and nothing is known from before."""
        look = look_at(self._path)
        look.done.wait(look.remaining(min(STATUS_TIMEOUT_S, WRITE_TIMEOUT_S)))
        if not look.done.is_set():
            return _connected.get(self._path) if look.left() else False
        try:
            self._judge(look)
        except (StorageNotConnected, OSError):
            return False
        return True

    def _judge(self, look: _Look) -> None:
        if not look.done.is_set():
            raise StorageNotConnected(
                f"Storage not connected: the folder of {self.label} does not answer. "
                "Check the mount."
            )
        if look.error is not None:
            raise look.error
        missing = look.state == "missing"
        down = missing or (look.state == "empty" and self.records_files())
        _connected[self._path] = not down
        if not down:
            self._root = look.root
            return
        raise StorageNotConnected(
            f"Storage not connected: the folder of {self.label} is "
            f"{'missing' if missing else 'empty although files are recorded in it'}. "
            "Mount the drive and restart the containers, or fix the Docker mount. If you "
            "moved the files, point this location at the new folder in Settings > Storage. "
            "To start over with an empty folder, create any folder inside it."
        )

    # -- key safety -----------------------------------------------------

    def _resolve(self, key: str) -> Path:
        """Resolve ``key`` to an absolute path under ``root``.

        Rejects (``StorageError``) absolute keys, ``..`` segments, empty or
        current-directory keys (``""``/``"."``, which would otherwise resolve
        to ``root`` itself), backslashes, and any component in the
        ``.tdmm-tmp-`` staging namespace, then verifies the resolved path --
        following any symlinks -- actually stays under ``root`` (symlink
        escape).
        """
        if not key:
            raise StorageError("storage key must not be empty")
        if "\\" in key:
            raise StorageError(f"storage key must use POSIX separators: {key!r}")

        pure = PurePosixPath(key)
        if pure.is_absolute():
            raise StorageError(f"storage key must be relative: {key!r}")
        if pure.parts == ():
            # Covers "" (already caught above) and "." -- both would
            # otherwise resolve to `root` itself, which is never a valid
            # file key.
            raise StorageError(f"storage key must not resolve to the storage root: {key!r}")
        if ".." in pure.parts:
            raise StorageError(f"storage key must not contain '..': {key!r}")
        if any(part.startswith(_TMP_PREFIX) for part in pure.parts):
            # Reserve the whole `.tdmm-tmp-*` namespace for write()/copy()'s
            # own staging files, at any path depth. `walk()` filters this
            # prefix out on the way back, so a user-writable key inside it
            # would be a file the scanner (SPEC M3) can never see -- looking
            # like storage that's missing/untracked even though it's sitting
            # right there on disk.
            raise StorageError(
                f"storage key must not use the reserved '{_TMP_PREFIX}' prefix: {key!r}"
            )

        candidate = (self.root / pure).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise StorageError(f"storage key escapes storage root: {key!r}")
        return candidate

    def _resolve_prefix(self, prefix: str) -> Path:
        """Like :meth:`_resolve` but allows ``""`` to mean the root itself."""
        if prefix == "":
            return self.root
        return self._resolve(prefix)

    # -- write / read -----------------------------------------------------

    def write(self, key: str, chunks: Iterable[bytes]) -> WriteResult:
        self.check_connected()
        dest = self._resolve(key)
        dest.parent.mkdir(parents=True, exist_ok=True)

        tmp_fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=_TMP_PREFIX, suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            # `mkstemp` always creates the temp file mode 0600, ignoring
            # umask, regardless of what the destination should end up as
            # (Task 9 e2e finding: library files are never secrets -- SPEC
            # requirement 3 explicitly wants a "human-readable tree" a host
            # operator can inspect/back up directly -- so relax this back to
            # a normal 0644 before the atomic replace below publishes it).
            os.fchmod(tmp_fd, 0o644)
            hasher = blake3()
            size = 0
            with os.fdopen(tmp_fd, "wb") as tmp_file:
                for chunk in chunks:
                    tmp_file.write(chunk)
                    hasher.update(chunk)
                    size += len(chunk)
                # Durability: make sure the file's data is actually on disk
                # before the atomic rename publishes it, so a crash right
                # after `write()` returns can't leave `dest` pointing at a
                # zero-length or truncated file. (Fsyncing the *parent
                # directory* too -- to durably persist the rename entry
                # itself -- is deliberately out of scope for M1: an
                # acceptable, documented tradeoff given the target
                # single-disk local deployment; revisit if that changes.)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, dest)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return WriteResult(hash=hasher.hexdigest(), size=size)

    def read(self, key: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        self.check_connected()
        path = self._resolve(key)
        if not path.is_file():
            raise StorageKeyNotFound(key)
        return self._read_range(path, start, end)

    @staticmethod
    def _read_range(path: Path, start: int, end: int | None) -> Iterator[bytes]:
        with path.open("rb") as f:
            f.seek(start)
            remaining = None if end is None else max(0, end - start)
            while remaining is None or remaining > 0:
                read_size = (
                    _READ_CHUNK_SIZE if remaining is None else min(_READ_CHUNK_SIZE, remaining)
                )
                chunk = f.read(read_size)
                if not chunk:
                    break
                if remaining is not None:
                    remaining -= len(chunk)
                yield chunk

    # -- stat / exists / delete -------------------------------------------

    def stat(self, key: str) -> StatResult:
        self.check_connected()
        path = self._resolve(key)
        if not path.is_file():
            raise StorageKeyNotFound(key)
        st = path.stat()
        return StatResult(size=st.st_size, mtime=_utc(st.st_mtime))

    def exists(self, key: str) -> bool:
        self.check_connected()
        return self._resolve(key).is_file()

    def delete(self, key: str) -> None:
        self.check_connected()
        path = self._resolve(key)
        try:
            path.unlink()
        except FileNotFoundError as e:
            raise StorageKeyNotFound(key) from e
        except IsADirectoryError as e:
            raise StorageError(f"storage key is a directory, not a file: {key!r}") from e

    # -- move / copy -------------------------------------------------------

    def move(self, src: str, dst: str) -> None:
        self.check_connected()
        src_path = self._resolve(src)
        dst_path = self._resolve(dst)
        if not src_path.is_file():
            raise StorageKeyNotFound(src)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src_path, dst_path)

    def copy(self, src: str, dst: str) -> None:
        self.check_connected()
        src_path = self._resolve(src)
        dst_path = self._resolve(dst)
        if not src_path.is_file():
            raise StorageKeyNotFound(src)
        dst_path.parent.mkdir(parents=True, exist_ok=True)

        tmp_fd, tmp_name = tempfile.mkstemp(dir=dst_path.parent, prefix=_TMP_PREFIX, suffix=".tmp")
        # See the matching comment in write(): mkstemp forces 0600 regardless
        # of umask; relax it back to 0644 before this temp file is published.
        os.fchmod(tmp_fd, 0o644)
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            if not self._try_reflink(src_path, tmp_path):
                # Fallback: copy via an open fd onto the temp file so we can
                # fsync it before the atomic replace (see write()'s comment
                # on the deliberate, documented M1 tradeoff of not also
                # fsyncing the parent directory).
                with open(src_path, "rb") as src_f, open(tmp_path, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                    dst_f.flush()
                    os.fsync(dst_f.fileno())
            os.replace(tmp_path, dst_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _try_reflink(src_path: Path, tmp_path: Path) -> bool:
        """Attempt an FICLONE reflink copy of ``src_path`` onto ``tmp_path``.

        Returns ``True`` on success (fsynced -- durable on disk before the
        caller's atomic replace), ``False`` if the filesystem doesn't
        support it (caller falls back to a byte-for-byte copy).
        """
        with open(src_path, "rb") as src_f, open(tmp_path, "wb") as dst_f:
            try:
                fcntl.ioctl(dst_f.fileno(), _FICLONE, src_f.fileno())
            except OSError:
                return False
            dst_f.flush()
            os.fsync(dst_f.fileno())
            return True

    # -- walk / mkdirs -------------------------------------------------------

    def walk(self, prefix: str = "") -> Iterator[EntryInfo]:
        self.check_connected()
        start_dir = self._resolve_prefix(prefix)
        return self._walk_dir(start_dir)

    def _walk_dir(self, dir_path: Path) -> Iterator[EntryInfo]:
        if not dir_path.is_dir():
            return
        try:
            entries = self._scandir_sorted(dir_path)
        except PermissionError:
            # A locked-down system folder must not abort the whole walk.
            if dir_path != self.root and is_system_dir(dir_path.name):
                return
            raise
        for entry in entries:
            if entry.name.startswith(_TMP_PREFIX):
                # In-flight write()/copy() staging file (or one left behind
                # by a crash before cleanup ran) -- never a real key.
                continue
            entry_path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                yield from self._walk_dir(entry_path)
            elif entry.is_file(follow_symlinks=False):
                st = entry.stat(follow_symlinks=False)
                key = entry_path.relative_to(self.root).as_posix()
                yield EntryInfo(key=key, size=st.st_size, mtime=_utc(st.st_mtime))

    @staticmethod
    def _scandir_sorted(dir_path: Path) -> list[os.DirEntry]:
        with os.scandir(dir_path) as it:
            return sorted(it, key=lambda e: e.name)

    def mkdirs(self, key_prefix: str) -> None:
        self.check_connected()
        self._resolve_prefix(key_prefix).mkdir(parents=True, exist_ok=True)
