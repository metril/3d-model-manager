"""A drive that hangs, is slow, or goes away after a file was accepted."""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from blake3 import blake3
from sqlalchemy import delete, select

from app.config import get_settings
from app.db import get_engine
from app.importers.download import StagedFile
from app.models import File, Job, Model, Revision, User
from app.models.library import BlobFormat, BlobKind
from app.services import api_tokens, file_reaper, jobs, library, spool, trash
from app.services import storage_backends as sb
from app.storage import local
from app.storage.config import LocalConfig, S3Config
from app.storage.errors import StorageNotConnected
from app.storage.local import LocalStorageBackend
from app.tasks import base, pipeline, slicer_watch
from app.tasks.ingest import store_to_backend
from tests import corpus
from tests.test_write_guard import _model, _url

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


@pytest.fixture(autouse=True)
def _forget_folders():
    yield
    local._looks.clear()
    local._connected.clear()
    sb._hung.clear()
    sb._places.clear()


async def _add(db_session, root: Path, name: str, default: bool):
    await sb.create_backend(
        db_session, get_settings(), name, LocalConfig(root=str(root)), is_default=default
    )


def _hang(monkeypatch, root: Path, seconds: float | None = None) -> threading.Event:
    """Disk calls under ``root`` block: for ``seconds``, or until the event."""
    release = threading.Event()
    resolve, scandir = Path.resolve, os.scandir

    def wait(path) -> None:
        if str(path).startswith(str(root)) and not release.is_set():
            release.wait(seconds if seconds is not None else 60)

    def slow_resolve(self, *a, **k):
        wait(self)
        return resolve(self, *a, **k)

    def slow_scandir(path="."):
        wait(path)
        return scandir(path)

    monkeypatch.setattr(Path, "resolve", slow_resolve)
    monkeypatch.setattr(os, "scandir", slow_scandir)
    return release


@pytest.mark.parametrize("hung_default", [True, False], ids=["default", "other"])
async def test_a_hung_mount_does_not_freeze_the_api(
    authenticated_client, db_session, tmp_path, monkeypatch, hung_default
):
    main, usb = tmp_path / "main", tmp_path / "usb"
    await _add(db_session, main, "main", True)
    await _add(db_session, usb, "usb", False)
    model = await _model(authenticated_client)
    await db_session.commit()
    monkeypatch.setattr(local, "WRITE_TIMEOUT_S", 3.0)
    # Eager store jobs stay, as they look at storage; the rendering after them
    # runs on the event loop only here, and took most of this test's time.
    monkeypatch.setattr(pipeline, "start_pipeline_sync", lambda *a, **k: None)
    release = _hang(monkeypatch, main if hung_default else usb)
    client = authenticated_client

    started = time.monotonic()
    requests = [client.get("/api/settings/storage/backends") for _ in range(40)]
    requests += [client.get("/api/admin/status"), client.get("/api/models")]
    requests += [
        client.put(_url(model, f"{i}.stl") + "&allow_duplicate=true", content=corpus.box_stl())
        for i in range(12)
    ]
    try:
        replies = await asyncio.wait_for(asyncio.gather(*requests), 30)
    finally:
        release.set()

    assert time.monotonic() - started < 12
    assert {r.status_code for r in replies[:42]} == {200}
    assert {r.status_code for r in replies[42:]} == ({503} if hung_default else {201})


async def test_a_slow_drive_takes_the_write_and_is_not_shown_as_down(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    root = tmp_path / "slow"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    monkeypatch.setattr(local, "STATUS_TIMEOUT_S", 0.05)
    _hang(monkeypatch, root, seconds=0.6)
    local._connected.clear()  # as on a fresh start: no earlier answer

    listed = (await authenticated_client.get("/api/settings/storage/backends")).json()
    assert [b["connected"] for b in listed] == [None]
    r = await authenticated_client.put(_url(model), content=corpus.box_stl())
    assert r.status_code == 201, r.text


# -- accepted, then the drive went away --------------------------------------


async def _upload(client, db_session, model, tmp_path):
    r = await client.put(
        _url(model, "late.stl") + "&allow_duplicate=true", content=corpus.box_stl()
    )
    assert r.status_code == 201, r.text


async def _intake(client, db_session, model, tmp_path):
    user = await db_session.scalar(select(User))
    token, _ = await api_tokens.mint(db_session, user_id=user.id, label="slicer")
    r = await client.post(
        "/api/slicer/intake?filename=part_v2.stl",
        content=corpus.box_stl(),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text


async def _watch(client, db_session, model, tmp_path):
    entry = tmp_path / "watch" / "part.gcode.3mf"
    entry.parent.mkdir()
    entry.write_bytes(corpus.box_stl())
    slicer_watch._import_one(get_settings(), entry)


async def _slice_output(client, db_session, model, tmp_path, inline=False):
    settings = get_settings()
    token = uuid.uuid4()
    spool.ensure_spool_dir(settings)
    path = spool.spool_path(settings, token)
    path.write_bytes(b"sliced")
    staged = StagedFile(
        token=token,
        spool_path=path,
        blob_hash=blake3(b"sliced").hexdigest(),
        size=6,
        rel_path="out.gcode.3mf",
        kind=BlobKind.SLICED,
        format_=BlobFormat.GCODE_3MF,
    )
    with base.sync_session() as s:
        row = s.get(Model, model["id"])
        revision = s.get(Revision, row.current_revision_id)
        library.store_imported_file_sync(
            s, model=row, revision=revision, staged=staged, inline=inline
        )


def _reap() -> None:
    with base.sync_session() as s:
        file_reaper.reap_unverified_files_sync(
            s, get_settings(), now=datetime.now(UTC) + timedelta(hours=3)
        )


@pytest.mark.parametrize("accept", [_upload, _intake, _watch, _slice_output])
async def test_a_file_accepted_before_the_drop_is_stored_after_it(
    authenticated_client, db_session, tmp_path, monkeypatch, accept
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    r = await authenticated_client.put(_url(model), content=corpus.box_stl())
    assert r.status_code == 201, r.text

    # The drive goes between taking the file in and the store job running.
    held: list[list] = []
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        await accept(authenticated_client, db_session, model, tmp_path)
    away = tmp_path / "away"
    root.rename(away)
    store_to_backend(*held[0])

    job_id, file_id, path = held[0]
    with base.sync_session() as s:
        job = s.get(Job, uuid.UUID(job_id))
        assert job.state == jobs.STATE_QUEUED
        assert job.error.startswith(jobs.WAITING_FOR_STORAGE)
    _reap()
    _reap()
    assert Path(path).is_file() and not root.exists()

    away.rename(root)
    _reap()

    await db_session.rollback()
    file = await db_session.scalar(select(File).where(File.id == file_id))
    assert file is not None and file.verified_at is not None
    assert (root / file.storage_path).is_file() and not Path(path).exists()


async def test_the_watch_folder_keeps_its_files_while_the_drive_is_away(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    root, watch = tmp_path / "drive", tmp_path / "watch"
    await _add(db_session, root, "nas", True)
    watch.mkdir()
    (watch / "part.stl").write_bytes(corpus.box_stl())
    monkeypatch.setenv("WATCH_DIR", str(watch))
    get_settings.cache_clear()
    shutil.rmtree(root)

    slicer_watch.scan_slicer_watch()

    assert [p.name for p in watch.iterdir()] == ["part.stl"]


# -- setup -------------------------------------------------------------------


async def test_an_unreadable_default_row_does_not_stop_the_start(db_session, tmp_path):
    await _add(db_session, tmp_path / "x", "main", True)
    row = (await sb.list_backends(db_session))[0]
    row.config = {"backend": "nonsense"}
    await db_session.commit()
    await sb.prepare_first_run(db_session, get_settings())


async def test_an_address_that_cannot_be_reached_says_so(tmp_path):
    config = S3Config(bucket="b", access_key="a", secret_key="s", endpoint_url="http://127.0.0.1:1")
    assert sb._holds(get_settings(), config, [("a/b.stl", 1, "x")]) is None


async def test_testing_a_folder_that_does_not_exist_yet(authenticated_client, tmp_path):
    r = await authenticated_client.post(
        "/api/settings/storage/test",
        json={"backend": "local", "config": {"root": str(tmp_path / "later")}},
    )
    assert r.json()["ok"] and "created" in r.json()["detail"], r.text
    assert not (tmp_path / "later").exists()


# -- many at once ------------------------------------------------------------


@pytest.mark.parametrize("delay", [0, 0.05, 0.5], ids=["0ms", "50ms", "500ms"])
async def test_a_healthy_drive_refuses_none_of_many_writes(
    authenticated_client, db_session, tmp_path, monkeypatch, delay
):
    await _add(db_session, tmp_path / "drive", "nas", True)
    model = await _model(authenticated_client)
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    is_empty = local.is_empty

    def look(root):
        time.sleep(delay)
        return is_empty(root)

    monkeypatch.setattr(local, "is_empty", look)
    client = authenticated_client

    requests = [client.post("/api/models", json={"name": f"m{i}"}) for i in range(50)]
    requests += [
        client.put(_url(model, f"{i}.stl") + "&allow_duplicate=true", content=corpus.box_stl())
        for i in range(50)
    ]
    replies = await asyncio.wait_for(asyncio.gather(*requests), 90)

    assert {r.status_code for r in replies} == {201}, [r.text for r in replies if r.is_error][:3]


async def test_waiting_on_a_hung_drive_holds_no_connection_or_thread(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    await db_session.commit()
    monkeypatch.setattr(local, "WRITE_TIMEOUT_S", 4.0)
    release = _hang(monkeypatch, root)
    client = authenticated_client
    threads = threading.active_count()

    requests = [client.post("/api/models", json={"name": f"m{i}"}) for i in range(25)]
    requests += [
        client.post(f"/api/models/{model['id']}/revisions", json={"name": f"r{i}"})
        for i in range(25)
    ]
    running = asyncio.gather(*requests)
    try:
        await asyncio.sleep(2.5)
        held = get_engine().pool.checkedout()
        busy = anyio.to_thread.current_default_thread_limiter().borrowed_tokens
        extra = threading.active_count() - threads
        replies = await asyncio.wait_for(running, 30)
    finally:
        release.set()

    assert (held, busy) == (0, 0) and extra < 20
    assert {r.status_code for r in replies} == {503}, [r.status_code for r in replies]


# -- removing a file that waits ----------------------------------------------


async def _waiting_upload(client, db_session, tmp_path, monkeypatch):
    """A second file of a model whose drive went before it was stored."""
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(client)
    assert (await client.put(_url(model), content=corpus.box_stl())).status_code == 201
    held: list[list] = []
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        await _upload(client, db_session, model, tmp_path)
    root.rename(tmp_path / "away")
    store_to_backend(*held[0])
    return root, model, held[0]


def _job_state(job_id: str) -> str:
    with base.sync_session() as s:
        return s.get(Job, uuid.UUID(job_id)).state


async def _delete_file(client, model, file_id):
    r = await client.delete(f"/api/files/{file_id}")
    assert r.status_code == 204, r.text


async def _purge_trash(client, model, file_id):
    r = await client.post("/api/models/bulk-delete", json={"ids": [model["id"]]})
    assert r.status_code == 200, r.text
    r = await client.post("/api/trash/purge", json={"ids": [model["id"]]})
    assert r.status_code == 200, r.text


async def _auto_purge(client, model, file_id):
    r = await client.post("/api/models/bulk-delete", json={"ids": [model["id"]]})
    assert r.status_code == 200, r.text
    with base.sync_session() as s:
        assert trash.purge_model_sync(s, get_settings(), s.get(Model, model["id"]))


@pytest.mark.parametrize("remove", [_delete_file, _purge_trash, _auto_purge])
async def test_a_waiting_file_can_be_removed(
    authenticated_client, db_session, tmp_path, monkeypatch, remove
):
    root, model, (job_id, file_id, path) = await _waiting_upload(
        authenticated_client, db_session, tmp_path, monkeypatch
    )

    await remove(authenticated_client, model, file_id)

    assert not Path(path).exists() and _job_state(job_id) == jobs.STATE_FAILED
    (tmp_path / "away").rename(root)
    _reap()
    await db_session.rollback()
    assert await db_session.scalar(select(File).where(File.id == file_id)) is None


async def test_a_store_that_has_started_is_not_dropped(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    _, _, (job_id, file_id, path) = await _waiting_upload(
        authenticated_client, db_session, tmp_path, monkeypatch
    )
    with base.sync_session() as s:
        jobs.mark_running(s, job_id)

    r = await authenticated_client.delete(f"/api/files/{file_id}")

    assert r.status_code == 409 and Path(path).is_file(), r.text


async def test_a_waiting_job_without_its_file_ends(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    _, _, (job_id, file_id, path) = await _waiting_upload(
        authenticated_client, db_session, tmp_path, monkeypatch
    )
    await db_session.execute(delete(File).where(File.id == file_id))
    await db_session.commit()

    _reap()

    assert _job_state(job_id) == jobs.STATE_FAILED and not Path(path).exists()


async def test_an_inline_store_does_not_wait(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    shutil.rmtree(root)
    with pytest.raises(StorageNotConnected):
        await _slice_output(authenticated_client, db_session, model, tmp_path, inline=True)


@pytest.mark.parametrize("new_model", [True, False], ids=["new", "existing"])
async def test_the_watch_folder_keeps_a_file_when_the_drive_drops_mid_tick(
    authenticated_client, db_session, tmp_path, monkeypatch, new_model
):
    root, watch = tmp_path / "drive", tmp_path / "watch"
    await _add(db_session, root, "nas", True)
    await _add(db_session, tmp_path / "usb", "usb", False)
    if not new_model:
        await _model(authenticated_client, "part")
    watch.mkdir()
    (watch / "part.stl").write_bytes(corpus.box_stl())
    os.utime(watch / "part.stl", (0, 0))
    monkeypatch.setenv("WATCH_DIR", str(watch))
    get_settings.cache_clear()
    import_one = slicer_watch._import_one

    def drop_then_import(settings, entry):
        shutil.rmtree(root)
        import_one(settings, entry)

    monkeypatch.setattr(slicer_watch, "_import_one", drop_then_import)
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
        slicer_watch.scan_slicer_watch()

    kept = (watch / "part.stl").is_file()
    assert not (watch / slicer_watch.FAILED_DIRNAME / "part.stl").exists()
    assert kept or (watch / slicer_watch.IMPORTED_DIRNAME / "part.stl").exists()
    assert kept or not new_model


# -- shared threads ----------------------------------------------------------


@pytest.fixture
async def two_threads():
    """Both shared thread pools as small as they get, or near it."""
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
    limiter = anyio.to_thread.current_default_thread_limiter()
    before = limiter.total_tokens
    limiter.total_tokens = 2
    yield
    limiter.total_tokens = before


@pytest.mark.usefixtures("two_threads")
async def test_a_hung_folder_takes_no_shared_thread(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    main, usb = tmp_path / "main", tmp_path / "usb"
    await _add(db_session, main, "main", True)
    await _add(db_session, usb, "usb", False)
    model = await _model(authenticated_client)
    await db_session.commit()
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    release = _hang(monkeypatch, usb)
    sb._places.clear()
    taken: list[str] = []  # shared threads that blocked on the hung folder

    class Watched(threading.Event):
        def wait(self, timeout=None):
            answered = super().wait(timeout)
            if timeout and not answered and local._in_shared_thread():
                taken.append(threading.current_thread().name)
            return answered

    look_init = local._Look.__init__

    def watched(self, path):
        look_init(self, path)
        if str(path).startswith(str(usb)):
            self.done = Watched()

    monkeypatch.setattr(local._Look, "__init__", watched)
    client = authenticated_client

    started = time.monotonic()
    listing = [
        asyncio.create_task(client.get(url))
        for url in ["/api/settings/storage/backends"] * 20 + ["/api/admin/status"]
    ]
    try:
        await asyncio.sleep(0.4)  # the listings are now waiting on the hung folder
        healthy = await asyncio.wait_for(
            client.put(_url(model), content=corpus.box_stl()), local.STATUS_TIMEOUT_S * 3
        )
        replies = await asyncio.wait_for(asyncio.gather(*listing), 20)
    finally:
        release.set()

    assert healthy.status_code == 201, healthy.text
    assert taken == []
    assert {r.status_code for r in replies} == {200}
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("op", ["exists", "stat", "read", "delete"])
def test_nothing_waits_long_on_a_hung_folder(tmp_path, monkeypatch, op):
    root = tmp_path / "hung"
    root.mkdir()
    monkeypatch.setattr(local, "WRITE_TIMEOUT_S", 0.3)
    release = _hang(monkeypatch, root)
    started = time.monotonic()
    try:
        with pytest.raises(StorageNotConnected):
            getattr(LocalStorageBackend(root), op)("m/a.stl")
    finally:
        release.set()
    assert time.monotonic() - started < 2
