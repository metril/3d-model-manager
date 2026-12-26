"""An unreachable backend, and writers that meet a delete in progress."""

from __future__ import annotations

import errno
import threading
import time
from datetime import timedelta

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text

from app.config import get_settings
from app.models.library import File, storage_name_fold_sql
from app.models.storage import FileLocation, PendingStorageDelete
from app.services import pending_deletes
from app.storage.local import LocalStorageBackend
from app.tasks import base
from app.tasks.slicer_watch import _import_one
from app.tasks.trash import reap_unverified_files
from tests import corpus
from tests.test_relocate import _make_backend, _seed_model_with_file

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


async def _two_backends(db_session, tmp_path, monkeypatch, failure=None):
    one, healthy = await _make_backend(db_session, tmp_path, "one", is_default=True)
    nas, dead = await _make_backend(db_session, tmp_path, "nas")
    calls: list[str] = []
    real = LocalStorageBackend.exists

    def exists(self, key):
        if self.root == dead.root:
            calls.append(key)
            raise failure or OSError(errno.EHOSTUNREACH, "no route to host")
        return real(self, key)

    monkeypatch.setattr(LocalStorageBackend, "exists", exists)
    return one.id, healthy, nas.id, dead, calls


def _queue(targets) -> list[int]:
    with base.sync_session() as s:
        ids = pending_deletes.queue_sync(s, targets)
        s.commit()
    return ids


def _left() -> int:
    with base.sync_session() as s:
        return s.scalar(select(func.count()).select_from(PendingStorageDelete))


async def test_dead_backend_is_tried_once_and_others_still_run(db_session, tmp_path, monkeypatch):
    one, healthy, nas, _dead, calls = await _two_backends(db_session, tmp_path, monkeypatch)
    healthy.write("m/r/ok.stl", [b"x"])
    _queue([(nas, f"m/r/{i}.stl") for i in range(10)] + [(one, "m/r/ok.stl")])

    with base.sync_session() as s:
        assert pending_deletes.retry_sync(s, get_settings()) == 1

    assert len(calls) == 1
    assert not healthy.exists("m/r/ok.stl")
    assert _left() == 10


async def test_one_bad_object_does_not_hold_up_its_backend(db_session, tmp_path, monkeypatch):
    _one, healthy = await _make_backend(db_session, tmp_path, "one", is_default=True)
    keys = [f"m/r/{i}.stl" for i in range(5)]
    for key in keys:
        healthy.write(key, [b"x"])
    real = LocalStorageBackend.exists

    def exists(self, key):
        if key == keys[0]:
            raise OSError(errno.EIO, "input/output error")
        return real(self, key)

    monkeypatch.setattr(LocalStorageBackend, "exists", exists)
    _queue([(_one.id, key) for key in keys])
    with base.sync_session() as s:
        assert pending_deletes.retry_sync(s, get_settings()) == 4
    assert _left() == 1


async def test_a_mount_that_only_reports_eio_is_skipped(db_session, tmp_path, monkeypatch):
    _one, _healthy, nas, _dead, calls = await _two_backends(
        db_session, tmp_path, monkeypatch, OSError(errno.EIO, "input/output error")
    )
    _queue([(nas, f"m/r/{i}.stl") for i in range(10)])
    with base.sync_session() as s:
        assert pending_deletes.retry_sync(s, get_settings()) == 0
    assert len(calls) == 2
    assert _left() == 10


async def test_probe_of_a_dead_backend_is_tried_once(db_session, tmp_path, monkeypatch):
    """The dead backend is only the "other" side: a file there shares the name."""
    one, healthy, nas, dead, _ = await _two_backends(db_session, tmp_path, monkeypatch)
    writes: list[str] = []
    real = LocalStorageBackend.write

    def write(self, key, chunks):
        if self.root == dead.root:
            writes.append(key)
            raise OSError(errno.EHOSTUNREACH, "no route to host")
        return real(self, key, chunks)

    monkeypatch.setattr(LocalStorageBackend, "write", write)
    _model, _rev, file = await _seed_model_with_file(db_session, healthy, one)
    file.backend_id, file.storage_path = nas, "a/n.stl"
    await db_session.commit()
    await db_session.execute(delete(FileLocation).where(FileLocation.file_id == file.id))
    await db_session.commit()
    healthy.write("a/n.stl", [b"x"])
    healthy.write("b/a/n.stl", [b"x"])
    ids = _queue([(one, "a/n.stl"), (one, "b/a/n.stl")])

    assert pending_deletes.purge(get_settings(), ids) == 0
    assert len(writes) == 1
    assert healthy.exists("a/n.stl") and healthy.exists("b/a/n.stl")
    assert _left() == 2


async def test_rows_past_the_limit_on_a_dead_backend_are_dropped(db_session, tmp_path, monkeypatch):
    _one, _healthy, nas, _dead, calls = await _two_backends(db_session, tmp_path, monkeypatch)
    ids = _queue([(nas, "m/r/1.stl"), (nas, "m/r/2.stl")])
    monkeypatch.setattr(pending_deletes, "GIVE_UP_AFTER", timedelta(seconds=-60))

    assert pending_deletes.purge(get_settings(), ids) == 2
    assert len(calls) == 1


async def test_soft_time_limit_ends_the_run(db_session, tmp_path, monkeypatch):
    one, healthy, nas, _dead, calls = await _two_backends(
        db_session, tmp_path, monkeypatch, SoftTimeLimitExceeded()
    )
    healthy.write("m/r/ok.stl", [b"x"])
    _queue([(nas, "m/r/1.stl"), (one, "m/r/ok.stl")])

    with pytest.raises(SoftTimeLimitExceeded):
        reap_unverified_files()

    assert healthy.exists("m/r/ok.stl")
    assert _left() == 2


async def test_only_one_reaper_runs_at_a_time(db_session, tmp_path):
    one, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    sa.write("m/r/ok.stl", [b"x"])
    _queue([(one.id, "m/r/ok.stl")])
    with base.sync_session() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('file-reaper', 0))"))
        reap_unverified_files()
        assert sa.exists("m/r/ok.stl")
    reap_unverified_files()  # the holder's transaction ended: free again
    assert not sa.exists("m/r/ok.stl")


@pytest.mark.parametrize("released", [True, False])
async def test_background_writer_waits_out_a_delete(db_session, tmp_path, monkeypatch, released):
    _one, backend = await _make_backend(db_session, tmp_path, "one", is_default=True)
    monkeypatch.setattr(pending_deletes, "_WRITER_WAIT", "100ms")
    monkeypatch.setattr(pending_deletes, "_WRITER_BACKOFF_S", (0.2, 0.4, 0.8))
    entry = tmp_path / "part.stl"
    entry.write_bytes(corpus.box_stl())
    locked = threading.Event()

    def delete_in_progress():
        with base.sync_session() as s:
            s.execute(pending_deletes._EXCLUSIVE, {"name": pending_deletes._lock_name("part.stl")})
            locked.set()
            time.sleep(0.5 if released else 3)

    holder = threading.Thread(target=delete_in_progress)
    holder.start()
    assert locked.wait(5)
    try:
        if released:
            _import_one(get_settings(), entry)
        else:
            with pytest.raises(HTTPException) as err:
                _import_one(get_settings(), entry)
            assert err.value.status_code == 503
    finally:
        holder.join()
    db_session.expire_all()
    names = list(await db_session.scalars(select(File.rel_path)))
    assert names == (["part.stl"] if released else [])


def test_fold_sql_matches_capital_sharp_s(db_session):
    same = text(f"SELECT {storage_name_fold_sql(':a')} = {storage_name_fold_sql(':b')}")
    with base.sync_session() as s:
        for a, b in [("\u1e9e.stl", "\u00df.stl"), ("\u1e9e.stl", "SS.STL")]:
            assert s.scalar(same, {"a": a, "b": b})
            assert pending_deletes._fold(a) == pending_deletes._fold(b)
