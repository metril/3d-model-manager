"""Storing never replaces bytes a row did not put there."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import random
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from blake3 import blake3
from celery.result import _set_task_join_will_block
from sqlalchemy import select

from app.config import get_settings
from app.importers.download import StagedFile
from app.models import File, Job, Model, Revision
from app.models.assemblies import RevisionAssembly
from app.models.library import BlobFormat, BlobKind, Tag
from app.models.tag_links import model_file_tags
from app.services import file_reaper, layout, library, pending_deletes, spool
from app.services import storage_backends as sb
from app.storage import local
from app.storage.errors import StorageKeyExists
from app.storage.local import LocalStorageBackend
from app.tasks import base, ingest
from app.tasks.ingest import store_to_backend
from tests.test_scanner import _run_scan_all_backends
from tests.test_storage_away import _add, _hang, _reap
from tests.test_write_guard import _model, _url

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")

KEY = "benchy/rev-001_initial/part.stl"


@pytest.fixture(autouse=True)
def _forget_folders():
    yield
    local._looks.clear()
    local._connected.clear()
    sb._hung.clear()
    sb._places.clear()
    # Eager tasks in two threads can leave this process-wide flag set.
    _set_task_join_will_block(False)


def _stl(tag: object) -> bytes:
    return f"solid {tag}\nendsolid {tag}\n".encode()


def _put(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Drive:
    """The default storage folder, which can be unplugged and plugged back."""

    def __init__(self, tmp_path: Path) -> None:
        self.root, self.away = tmp_path / "drive", tmp_path / "away"

    def unplug(self) -> None:
        if self.root.exists():
            self.root.rename(self.away)

    def plug(self) -> None:
        if self.away.exists():
            self.away.rename(self.root)


@pytest.fixture
async def drive(db_session, tmp_path):
    d = Drive(tmp_path)
    await _add(db_session, d.root, "nas", True)
    return d


async def _stored(db_session, file_id: int, root: Path) -> tuple[File, bytes]:
    db_session.expire_all()
    file = await db_session.get(File, file_id)
    assert file.verified_at is not None, f"file {file_id} was not stored"
    return file, (root / file.storage_path).read_bytes()


async def test_a_model_made_while_away_moves_out_of_a_taken_folder(
    authenticated_client, db_session, drive
):
    _put(drive.root / KEY, b"theirs")
    drive.unplug()
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("mine"))
    assert r.status_code == 201, r.text
    drive.plug()
    _reap()

    file, data = await _stored(db_session, r.json()["file_id"], drive.root)
    assert data == _stl("mine")
    assert file.storage_path == "benchy-2/rev-001_initial/part.stl"
    assert (drive.root / KEY).read_bytes() == b"theirs"
    assert (await db_session.get(Model, model["id"])).slug == "benchy-2"
    assert b'"slug": "benchy-2"' in (drive.root / "benchy-2/.3dmm.json").read_bytes()
    assert not (drive.root / "benchy/.3dmm.json").exists()


async def test_a_slow_drive_is_not_taken_for_free(
    authenticated_client, db_session, drive, monkeypatch
):
    _put(drive.root / KEY, b"theirs")
    _put(drive.root / "benchy/.3dmm.json", b'{"model_id": 999}')
    with monkeypatch.context() as m:
        m.setattr(sb, "LOCATE_TIMEOUT_S", 0.05)
        _hang(m, drive.root, seconds=0.3)
        model = await _model(authenticated_client, "benchy")
        r = await authenticated_client.put(_url(model), content=_stl("mine"))
    assert r.status_code == 201, r.text

    file, data = await _stored(db_session, r.json()["file_id"], drive.root)
    assert data == _stl("mine") and file.storage_path.startswith("benchy-2/")
    assert (drive.root / KEY).read_bytes() == b"theirs"
    assert (drive.root / "benchy/.3dmm.json").read_bytes() == b'{"model_id": 999}'


async def test_a_new_version_waits_for_a_slow_drive_to_answer(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("one"))
    assert r.status_code == 201, r.text
    theirs = drive.root / "benchy/rev-002_v2/part.stl"
    _put(theirs, b"theirs")
    with monkeypatch.context() as m:
        m.setattr(sb, "LOCATE_TIMEOUT_S", 0.05)
        _hang(m, drive.root, seconds=0.3)
        made = await authenticated_client.post(
            f"/api/models/{model['id']}/revisions", json={"name": "v2"}
        )
    assert made.status_code == 201, made.text
    assert made.json()["dir_name"] == "rev-002_v2-2"
    assert theirs.read_bytes() == b"theirs"


async def test_an_upload_keeps_a_file_dropped_in_by_hand(authenticated_client, db_session, drive):
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("one"))
    assert r.status_code == 201, r.text
    theirs = drive.root / "benchy/rev-001_initial/late.stl"
    _put(theirs, b"theirs")
    drive.unplug()
    r = await authenticated_client.put(_url(model, "late.stl"), content=_stl("late"))
    assert r.status_code == 201, r.text
    drive.plug()
    _reap()

    file, data = await _stored(db_session, r.json()["file_id"], drive.root)
    assert data == _stl("late") and file.rel_path == "late (2).stl"
    assert theirs.read_bytes() == b"theirs"


async def test_the_same_bytes_already_there_are_taken(authenticated_client, db_session, drive):
    _put(drive.root / KEY, _stl("same"))
    drive.unplug()
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("same"))
    drive.plug()
    _reap()

    file, _ = await _stored(db_session, r.json()["file_id"], drive.root)
    assert file.storage_path == KEY
    assert sorted(_files(drive.root)) == ["benchy/.3dmm.json", KEY]


async def test_replacing_a_file_still_overwrites_it_unless_it_changed(
    authenticated_client, db_session, drive
):
    model = await _model(authenticated_client, "benchy")
    await authenticated_client.put(_url(model), content=_stl("one"))
    drive.unplug()
    r = await authenticated_client.put(_url(model) + "&replace=true", content=_stl("two"))
    assert r.status_code == 201, r.text
    drive.plug()
    _reap()
    file, data = await _stored(db_session, r.json()["file_id"], drive.root)
    assert data == _stl("two") and file.storage_path == KEY

    (drive.root / KEY).write_bytes(b"edited by hand")
    r = await authenticated_client.put(_url(model) + "&replace=true", content=_stl("three"))
    assert r.status_code == 201, r.text
    file, data = await _stored(db_session, r.json()["file_id"], drive.root)
    assert data == _stl("three") and file.storage_path != KEY
    assert (drive.root / KEY).read_bytes() == b"edited by hand"


async def test_a_waiting_file_is_not_read_from_its_key(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    await authenticated_client.put(_url(model), content=_stl("one"))
    theirs = drive.root / "benchy/rev-001_initial/late.stl"
    _put(theirs, b"theirs")
    drive.unplug()
    r = await authenticated_client.put(_url(model, "late.stl"), content=_stl("late"))
    file_id = r.json()["file_id"]
    drive.plug()  # back, but the job has not run again yet

    got = await authenticated_client.get(f"/api/files/{file_id}/download")
    assert got.status_code == 503 and "waiting for storage" in got.text
    zipped = await authenticated_client.get("/api/models/benchy/zip")
    assert zipped.status_code == 503, zipped.text
    _run_scan_all_backends()
    db_session.expire_all()
    row = await db_session.get(File, file_id)
    assert row.blob_hash == blake3(_stl("late")).hexdigest() and row.verified_at is None
    assert theirs.read_bytes() == b"theirs"


async def test_deleting_a_waiting_file_leaves_what_is_at_its_key(
    authenticated_client, db_session, drive
):
    _put(drive.root / KEY, b"theirs")
    drive.unplug()
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("mine"))
    drive.plug()
    gone = await authenticated_client.delete(f"/api/files/{r.json()['file_id']}")
    assert gone.status_code == 204, gone.text
    _reap()
    assert (drive.root / KEY).read_bytes() == b"theirs"


# -- any order ----------------------------------------------------------------

_NAMES = ["benchy", "boat"]
_RELS = ["part.stl", "other.stl"]
_OPS = ["model", "upload", "upload", "ext", "version", "import", "slice"]


def _staged(rel: str, data: bytes, kind: BlobKind, format_: BlobFormat) -> StagedFile:
    settings = get_settings()
    token = uuid.uuid4()
    spool.ensure_spool_dir(settings)
    path = spool.spool_path(settings, token)
    path.write_bytes(data)
    return StagedFile(
        token=token,
        spool_path=path,
        blob_hash=blake3(data).hexdigest(),
        size=len(data),
        rel_path=rel,
        kind=kind,
        format_=format_,
    )


def _worker_import(model_id: int, staged: StagedFile) -> int:
    with base.sync_session() as s:
        model = s.get(Model, model_id)
        revision = s.get(Revision, model.current_revision_id)
        return library.store_imported_file_sync(s, model=model, revision=revision, staged=staged).id


@pytest.mark.parametrize("seed", range(12))
async def test_nothing_on_the_drive_is_lost_whatever_the_order(
    authenticated_client, db_session, drive, monkeypatch, seed
):
    rng = random.Random(seed)
    client = authenticated_client
    key = await client.post("/api/settings/api-keys", json={"label": "k", "scopes": ["library"]})
    headers = {"X-API-Key": key.json()["key"]}
    accepted: dict[int, bytes] = {}

    managed = await _model(client, "boat")
    r = await client.put(_url(managed, "keep.stl"), content=_stl("managed"))
    accepted[r.json()["file_id"]] = _stl("managed")
    for n, name in enumerate(_NAMES):
        for folder in (f"{name}/rev-001_initial", f"{name}/rev-002_v2"):
            for rel in rng.sample([*_RELS, "out.gcode.3mf"], rng.randrange(3)):
                path = drive.root / folder / rel
                if not path.exists():
                    _put(path, f"by hand {n} {folder} {rel}".encode())
    before = _files(drive.root)

    models = [managed]
    for step in range(14):
        state = rng.choice(["here", "away", "slow"])
        op = rng.choice(_OPS)
        data = _stl(f"{seed}-{step}")
        with monkeypatch.context() as m:
            if state == "away":
                drive.unplug()
            else:
                drive.plug()
            if state == "slow":
                m.setattr(sb, "LOCATE_TIMEOUT_S", 0.02)
                _hang(m, drive.root, seconds=0.05)
            models = [(await client.get(f"/api/models?q={n}")).json()["items"] for n in _NAMES]
            models = [x for found in models for x in found]
            model = (await client.get(f"/api/models/{rng.choice(models)['slug']}")).json()
            rel = rng.choice(_RELS)
            if op == "model":
                assert (
                    await client.post("/api/models", json={"name": rng.choice(_NAMES)})
                ).is_success
            elif op == "upload":
                r = await client.put(
                    _url(model, rel) + "&allow_duplicate=true&replace=true", content=data
                )
                if r.status_code == 201:
                    accepted[r.json()["file_id"]] = data
                else:
                    assert r.status_code == 409, r.text
            elif op == "ext":
                r = await client.put(
                    f"/api/ext/v2/library/versions/{model['current_revision']['id']}/files"
                    f"?path=e{step}.stl&allow_duplicate=true",
                    content=data,
                    headers=headers,
                )
                assert r.status_code == 201, r.text
                accepted[r.json()["file_id"]] = data
            elif op == "version":
                r = await client.post(f"/api/models/{model['id']}/revisions", json={"name": "v2"})
                assert r.status_code in (201, 409, 503), r.text
                if r.status_code == 201:
                    for f in r.json()["files"]:
                        row = await db_session.get(File, f["id"])
                        source = [
                            d for d in accepted.values() if blake3(d).hexdigest() == row.blob_hash
                        ]
                        accepted[f["id"]] = source[0]
                    await db_session.rollback()
            else:
                kind, format_ = (
                    (BlobKind.SLICED, BlobFormat.GCODE_3MF)
                    if op == "slice"
                    else (BlobKind.MESH, BlobFormat.STL)
                )
                name = "out.gcode.3mf" if op == "slice" else rel
                accepted[_worker_import(model["id"], _staged(name, data, kind, format_))] = data

    monkeypatch.setattr(sb, "LOCATE_TIMEOUT_S", 5.0)
    drive.plug()
    _reap()

    after = _files(drive.root)
    assert {k: after.get(k) for k in before} == before
    db_session.expire_all()
    rows = {f.id: f for f in (await db_session.scalars(select(File))).all()}
    paths = []
    for file_id, data in accepted.items():
        if file_id not in rows:
            continue  # replaced by a later upload
        file = rows[file_id]
        assert file.verified_at is not None, (seed, file.storage_path)
        assert after[file.storage_path] == data, (seed, file.storage_path)
        paths.append(file.storage_path)
    assert len(paths) == len(set(paths))


# -- workers side by side -------------------------------------------------


async def test_a_hung_drive_under_a_store_job_does_not_stop_the_api(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    await db_session.commit()
    workers, held = ThreadPoolExecutor(2), []
    with monkeypatch.context() as m:
        m.setattr(
            store_to_backend, "apply_async", lambda args, **k: held.append(args), raising=True
        )
        r = await authenticated_client.put(_url(model, "first.stl"), content=_stl("first"))
        assert r.status_code == 201, r.text
        release = _hang(m, drive.root)
        try:
            job = workers.submit(store_to_backend, *held[0])
            await asyncio.sleep(0.5)  # the job is now stuck on the drive
            uploads = [
                authenticated_client.put(
                    _url(model, f"{i}.stl") + "&allow_duplicate=true", content=_stl(i)
                )
                for i in range(20)
            ]
            replies = await asyncio.wait_for(
                asyncio.gather(*uploads, authenticated_client.get("/api/models")), 20
            )
            assert not job.done()
        finally:
            release.set()
    job.result(timeout=30)
    workers.shutdown()
    assert [r.status_code for r in replies if r.is_error] == []


@pytest.mark.parametrize("run", range(10))
async def test_two_models_stored_at_once_both_find_a_folder(
    authenticated_client, db_session, drive, monkeypatch, run
):
    for slug in ("benchy", "benchy-2"):
        _put(drive.root / slug / "rev-001_initial/part.stl", b"theirs")
    drive.unplug()
    held: list[list] = []
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        for n in range(2):
            model = await _model(authenticated_client, "benchy")
            r = await authenticated_client.put(
                _url(model) + "&allow_duplicate=true", content=_stl(n)
            )
            assert r.status_code == 201, r.text
    drive.plug()
    await db_session.commit()
    both, look = threading.Barrier(2), layout.is_occupied

    def together(backend, key):
        taken = look(backend, key)
        if key == "benchy-3":  # both have found it free
            with contextlib.suppress(threading.BrokenBarrierError):
                both.wait(timeout=2)
        return taken

    monkeypatch.setattr(layout, "is_occupied", together)
    with ThreadPoolExecutor(2) as workers:
        list(workers.map(lambda args: store_to_backend(*args), held))

    paths = []
    for _job, file_id, _spool in held:
        file, data = await _stored(db_session, file_id, drive.root)
        paths.append(file.storage_path.split("/")[0])
        assert data in (_stl(0), _stl(1))
    assert sorted(paths) == ["benchy-3", "benchy-4"]


async def test_an_upload_arriving_while_its_model_moves_follows_it(
    authenticated_client, db_session, drive
):
    _put(drive.root / "benchy/rev-001_initial/other.stl", b"theirs")
    model = await _model(authenticated_client, "benchy")

    async def body():
        data = _stl("late")
        yield data[:4]
        # Meanwhile a store job moves the model out of the taken folder.
        with base.sync_session() as s:
            s.get(Model, model["id"]).slug = "benchy-9"
            s.commit()
        yield data[4:]

    r = await authenticated_client.put(_url(model), content=body())
    assert r.status_code == 201, r.text
    file, _ = await _stored(db_session, r.json()["file_id"], drive.root)
    assert file.storage_path == "benchy-9/rev-001_initial/part.stl"


async def test_a_write_that_succeeded_but_reports_exists_is_not_renamed(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    write_new = LocalStorageBackend.write_new

    def retried(self, key, chunks):
        write_new(self, key, chunks)
        raise StorageKeyExists(key)

    monkeypatch.setattr(LocalStorageBackend, "write_new", retried)
    r = await authenticated_client.put(_url(model), content=_stl("mine"))
    file, _ = await _stored(db_session, r.json()["file_id"], drive.root)
    assert file.rel_path == "part.stl"


async def test_a_renamed_file_keeps_its_tags_and_assembly_place(
    authenticated_client, db_session, drive
):
    model = await _model(authenticated_client, "benchy")
    await authenticated_client.put(_url(model, "keep.stl"), content=_stl("keep"))
    _put(drive.root / KEY, b"theirs")
    revision_id = model["current_revision"]["id"]
    drive.unplug()
    r = await authenticated_client.put(_url(model), content=_stl("mine"))
    file_id = r.json()["file_id"]
    tag = Tag(name="t")
    db_session.add(tag)
    await db_session.flush()
    await db_session.execute(
        model_file_tags.insert().values(model_id=model["id"], rel_path="part.stl", tag_id=tag.id)
    )
    component = {"id": "a", "ref": {"path": "part.stl"}}
    db_session.add(RevisionAssembly(revision_id=revision_id, doc={"components": [component]}))
    await db_session.commit()
    drive.plug()
    _reap()

    file, _ = await _stored(db_session, file_id, drive.root)
    assert file.rel_path == "part (2).stl"
    paths = (await db_session.scalars(select(model_file_tags.c.rel_path))).all()
    assert paths == ["part (2).stl"]
    assembly = await db_session.scalar(select(RevisionAssembly))
    assert assembly.doc["components"][0]["ref"]["path"] == "part (2).stl"


@pytest.mark.parametrize("why", ["no place", "other failure"])
async def test_an_accepted_upload_is_not_reaped_while_it_can_still_be_stored(
    authenticated_client, db_session, drive, monkeypatch, why
):
    model = await _model(authenticated_client, "benchy")

    def fail(*a, **k):
        if why == "no place":
            raise StorageKeyExists("x")
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr(LocalStorageBackend, "write_new", fail)
        held: list[list] = []
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        r = await authenticated_client.put(_url(model), content=_stl("mine"))
        if why == "no place":
            _put(drive.root / KEY, b"theirs")
            m.setattr(ingest, "_make_room", lambda *a, **k: True)
        with contextlib.suppress(RuntimeError):
            store_to_backend(*held[0])
    job = await db_session.get(Job, uuid.UUID(held[0][0]))
    assert job.state == ("queued" if why == "no place" else "failed")
    _reap()
    db_session.expire_all()
    file = await db_session.get(File, r.json()["file_id"])
    # Kept, and either still spooled or (the waiting job ran again) stored.
    assert file is not None and (Path(held[0][2]).is_file() or file.verified_at is not None)


# -- the data volume ---------------------------------------------------------


def _spool_files() -> set[str]:
    return {p.name for p in spool.spool_dir(get_settings()).iterdir()}


async def _failed_upload(client, model, monkeypatch, rel: str, data: bytes) -> tuple[int, str]:
    """An accepted upload whose store job failed: its spool file is kept."""
    held: list[list] = []
    with monkeypatch.context() as m:
        m.setattr(store_to_backend, "apply_async", lambda args, **k: held.append(args))
        r = await client.put(_url(model, rel) + "&allow_duplicate=true", content=data)
        assert r.status_code == 201, r.text
        m.setattr(LocalStorageBackend, "write_new", _boom)
        with contextlib.suppress(RuntimeError):
            store_to_backend(*held[0])
    return r.json()["file_id"], held[0][0]


def _boom(*a, **k):
    raise RuntimeError("boom")


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT], ids=["full", "quota"])
async def test_a_full_drive_is_waited_for(
    authenticated_client, db_session, drive, monkeypatch, code
):
    model = await _model(authenticated_client, "benchy")

    def full(*a, **k):
        raise OSError(code, "no room")

    with monkeypatch.context() as m:
        m.setattr(LocalStorageBackend, "write_new", full)
        r = await authenticated_client.put(_url(model), content=_stl("mine"))
    assert r.status_code == 201, r.text
    job = await db_session.scalar(select(Job).where(Job.type == "store_to_backend"))
    assert job.state == "queued" and "drive is full" in job.error, job.error
    _reap()
    await _stored(db_session, r.json()["file_id"], drive.root)


async def test_failed_uploads_hold_the_data_volume_reserve_until_deleted(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    file_id, job_id = await _failed_upload(
        authenticated_client, model, monkeypatch, "a.stl", _stl("a")
    )
    total, free = 10 * 2**30, 2**20
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(total, total - free, free)
    )
    r = await authenticated_client.put(_url(model, "b.stl"), content=_stl("b"))
    assert r.status_code == 507, r.text

    assert (await authenticated_client.delete(f"/api/files/{file_id}")).status_code == 204
    _reap()

    assert job_id not in _spool_files()
    r = await authenticated_client.put(_url(model, "b.stl"), content=_stl("b"))
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("how", ["file", "model", "trash", "duplicates"])
async def test_deleting_a_failed_upload_frees_its_space(
    authenticated_client, db_session, drive, monkeypatch, how
):
    client = authenticated_client
    model = await _model(client, "benchy")
    file_id, job_id = await _failed_upload(client, model, monkeypatch, "a.stl", _stl("a"))
    _reap()
    assert job_id in _spool_files()  # still the only copy

    if how == "file":
        r = await client.delete(f"/api/files/{file_id}")
    elif how == "duplicates":
        other = await _model(client, "other")
        keep, _ = await _failed_upload(client, other, monkeypatch, "a.stl", _stl("a"))
        choice = {"blob_hash": blake3(_stl("a")).hexdigest(), "file_id": keep}
        r = await client.post("/api/reports/duplicates/resolve", json={"keep": [choice]})
    else:  # into the trash, then delete that model for good or empty the trash
        r = await client.post("/api/models/bulk-delete", json={"ids": [model["id"]]})
        assert r.is_success, r.text
        _reap()
        assert job_id in _spool_files()  # in the trash it can still be restored
        if how == "model":
            r = await client.post("/api/trash/purge", json={"ids": [model["id"]]})
        else:
            r = await client.post("/api/trash/purge-all")
    assert r.is_success, r.text
    _reap()

    assert job_id not in _spool_files()


@pytest.mark.parametrize("seed", range(5))
async def test_the_sweep_never_removes_a_spool_file_still_needed(
    authenticated_client, db_session, drive, seed
):
    rng = random.Random(seed)
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("x"))
    base_file = await db_session.get(File, r.json()["file_id"])
    spool.ensure_spool_dir(get_settings())
    needed, old_junk, fresh = set(), set(), set()
    for n in range(40):
        token = uuid.uuid4()
        path = spool.spool_path(get_settings(), token)
        path.write_bytes(b"x")
        hours = rng.choice([0, 2, 10])
        then = time.time() - hours * 3600
        os.utime(path, (then, then))
        state = rng.choice(["queued", "running", "failed", "dead", "done", "no job"])
        has_file = rng.random() < 0.6
        if state != "no job":
            subject = base_file.id if has_file else 10**9 + n
            db_session.add(
                Job(
                    id=token,
                    celery_id=str(token),
                    type="store_to_backend",
                    subject_type="file",
                    subject_id=subject,
                    state=state,
                )
            )
        name = str(token)
        if state not in ("done", "no job") and has_file:
            needed.add(name)
        elif hours == 0 or (state == "no job" and hours < 6):
            fresh.add(name)
        else:
            old_junk.add(name)
    await db_session.commit()

    with base.sync_session() as s:
        file_reaper._sweep_spool(s, get_settings(), datetime.now(UTC))

    left = _spool_files()
    assert needed | fresh <= left
    assert not old_junk & left


async def test_a_name_reused_before_the_delete_ran_replaces_the_deleted_bytes(
    authenticated_client, db_session, drive, monkeypatch
):
    model = await _model(authenticated_client, "benchy")
    r = await authenticated_client.put(_url(model), content=_stl("old"))
    with monkeypatch.context() as m:  # the delete is queued and does not run yet
        m.setattr(pending_deletes, "purge_async", _nothing)
        gone = await authenticated_client.delete(f"/api/files/{r.json()['file_id']}")
    assert gone.status_code == 204 and (drive.root / KEY).read_bytes() == _stl("old")

    r = await authenticated_client.put(_url(model), content=_stl("new"))
    file, data = await _stored(db_session, r.json()["file_id"], drive.root)

    assert (file.rel_path, data) == ("part.stl", _stl("new"))
    assert sorted(_files(drive.root)) == ["benchy/.3dmm.json", KEY]


async def _nothing(*a, **k):
    return None
