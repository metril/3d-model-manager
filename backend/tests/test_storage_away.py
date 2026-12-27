"""Requests don't wait for a drive: files are taken in and stored once it is there."""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from blake3 import blake3
from sqlalchemy import delete, select

from app.config import get_settings
from app.importers.download import StagedFile
from app.models import File, Job, Model, Revision, User
from app.models.library import BlobFormat, BlobKind
from app.services import api_tokens, file_reaper, jobs, library, spool, trash
from app.services import storage_backends as sb
from app.storage import local
from app.storage.config import LocalConfig, S3Config
from app.storage.errors import StorageNotConnected
from app.tasks import base, slicer_watch
from app.tasks.ingest import store_to_backend, write_model_sidecar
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
async def test_a_hung_drive_stops_neither_uploads_nor_status(
    authenticated_client, db_session, tmp_path, monkeypatch, hung_default
):
    main, usb = tmp_path / "main", tmp_path / "usb"
    await _add(db_session, main, "main", True)
    await _add(db_session, usb, "usb", False)
    model = await _model(authenticated_client)
    await db_session.commit()
    # What a worker does; eager here, so it would block with the drive.
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    monkeypatch.setattr(write_model_sidecar, "delay", lambda *a: None)
    monkeypatch.setattr(sb, "LOCATE_TIMEOUT_S", 1.0)
    release = _hang(monkeypatch, main if hung_default else usb)
    sb._places.clear()
    client = authenticated_client

    requests = [client.get("/api/settings/storage/backends") for _ in range(10)]
    requests += [client.get("/api/admin/status"), client.get("/api/models")]
    requests += [client.post("/api/models", json={"name": "new"})]
    requests += [
        client.put(_url(model, f"{i}.stl") + "&allow_duplicate=true", content=corpus.box_stl())
        for i in range(10)
    ]
    try:
        replies = await asyncio.wait_for(asyncio.gather(*requests), 20)
        await asyncio.wait_for(_intake(client, db_session, model, tmp_path), 15)
    finally:
        release.set()

    assert [r.status_code for r in replies if r.is_error] == []


async def test_a_sleeping_drive_is_waited_for(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    root = tmp_path / "slow"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    monkeypatch.setattr(local, "STATUS_TIMEOUT_S", 0.05)
    _hang(monkeypatch, root, seconds=1.0)  # as long as it takes to spin up
    local._connected.clear()  # as on a fresh start: no earlier answer

    listed = (await authenticated_client.get("/api/settings/storage/backends")).json()
    assert [b["connected"] for b in listed] == [None]
    r = await authenticated_client.put(_url(model), content=corpus.box_stl())
    assert r.status_code == 201, r.text
    got = await authenticated_client.get(f"/api/files/{r.json()['file_id']}/download")
    assert got.status_code == 200 and got.content == corpus.box_stl()


# -- taken in while the drive is away ----------------------------------------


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


async def _ext_upload(client, db_session, model, tmp_path):
    key = await client.post("/api/settings/api-keys", json={"label": "k", "scopes": ["library"]})
    r = await client.put(
        f"/api/ext/v2/library/versions/{model['current_revision']['id']}/files?path=ext.stl"
        "&allow_duplicate=true",
        content=corpus.box_stl(),
        headers={"X-API-Key": key.json()["key"]},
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


@pytest.mark.parametrize("gone", ["missing", "empty"])
@pytest.mark.parametrize("accept", [_upload, _ext_upload, _intake, _watch, _slice_output])
async def test_a_file_taken_in_while_the_drive_is_away_is_stored_once_it_is_back(
    authenticated_client, db_session, tmp_path, monkeypatch, accept, gone
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    r = await authenticated_client.put(_url(model), content=corpus.box_stl())
    assert r.status_code == 201, r.text
    away = tmp_path / "away"
    root.rename(away)
    if gone == "empty":
        root.mkdir()

    held: list[list] = []
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        await accept(authenticated_client, db_session, model, tmp_path)
    store_to_backend(*held[0])

    job_id, file_id, path = held[0]
    with base.sync_session() as s:
        job = s.get(Job, uuid.UUID(job_id))
        assert job.state == jobs.STATE_QUEUED
        assert job.error.startswith(jobs.WAITING_FOR_STORAGE)
    await db_session.rollback()
    shown = await db_session.get(File, file_id)
    detail = (await authenticated_client.get(f"/api/revisions/{shown.revision_id}")).json()
    assert [f["waiting_for_storage"] for f in detail["files"] if f["id"] == file_id] == [True]
    _reap()
    assert Path(path).is_file()
    assert not root.exists() if gone == "missing" else list(root.iterdir()) == []

    if gone == "empty":
        root.rmdir()
    away.rename(root)
    _reap()

    await db_session.rollback()
    file = await db_session.scalar(select(File).where(File.id == file_id))
    assert file is not None and file.verified_at is not None
    assert (root / file.storage_path).is_file() and not Path(path).exists()


@pytest.mark.parametrize(
    "total, free, refused",
    [(10 * 2**30, 2**29 + 1, False), (10 * 2**30, 2**28, True), (2**40, 2**29, True)],
    ids=["small-volume", "small-volume-full", "big-volume-full"],
)
async def test_the_data_volume_reserve_applies_only_while_files_wait(
    authenticated_client, db_session, tmp_path, monkeypatch, total, free, refused
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    r = await authenticated_client.put(_url(model), content=corpus.box_stl())
    assert r.status_code == 201, r.text
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(total, total - free, free)
    )
    url = _url(model, "{}.stl") + "&allow_duplicate=true"
    r = await authenticated_client.put(url.format("healthy"), content=corpus.box_stl())
    assert r.status_code == 201, r.text

    root.rename(tmp_path / "away")
    first = await authenticated_client.put(url.format("waits"), content=corpus.box_stl())
    assert first.status_code == 201, first.text
    r = await authenticated_client.put(url.format("more"), content=corpus.box_stl())

    assert r.status_code == (507 if refused else 201), r.text


async def test_a_zip_is_refused_before_it_starts_while_the_drive_is_away(
    authenticated_client, db_session, tmp_path
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    await authenticated_client.put(_url(model), content=corpus.box_stl())
    root.rename(tmp_path / "away")

    r = await authenticated_client.get(f"/api/models/{model['slug']}/zip")

    assert r.status_code == 503, r.text


async def test_the_test_button_reports_an_empty_mount(authenticated_client, db_session, tmp_path):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    await authenticated_client.put(_url(model), content=corpus.box_stl())
    root.rename(tmp_path / "away")
    root.mkdir()
    row = (await sb.list_backends(db_session))[-1]

    by_id = await authenticated_client.post(f"/api/settings/storage/backends/{row.id}/test")
    typed = await authenticated_client.post(
        "/api/settings/storage/test", json={"backend": "local", "config": {"root": str(root)}}
    )

    assert [r.json()["ok"] for r in (by_id, typed)] == [False, False], typed.text
    assert list(root.iterdir()) == []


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


@pytest.mark.parametrize("away", [False, True], ids=["there", "away"])
async def test_none_of_many_writes_is_refused(
    authenticated_client, db_session, tmp_path, monkeypatch, away
):
    root = tmp_path / "drive"
    await _add(db_session, root, "nas", True)
    model = await _model(authenticated_client)
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    if away:
        shutil.rmtree(root)
    client = authenticated_client

    requests = [client.post("/api/models", json={"name": f"m{i}"}) for i in range(50)]
    requests += [
        client.put(_url(model, f"{i}.stl") + "&allow_duplicate=true", content=corpus.box_stl())
        for i in range(50)
    ]
    replies = await asyncio.wait_for(asyncio.gather(*requests), 90)

    assert {r.status_code for r in replies} == {201}, [r.text for r in replies if r.is_error][:3]
    assert root.exists() is not away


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
