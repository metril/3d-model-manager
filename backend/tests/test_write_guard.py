"""Writes where two storage backends reach the same folder (saved before
overlaps were refused): no write may replace bytes another row uses."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import blake3
import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.config import get_settings
from app.importers.download import StagedFile, stage_local_file
from app.models import Blob, File, FileLocation, Job, Model, Revision
from app.models.enums import BlobFormat, BlobKind
from app.models.storage import StorageBackendRow
from app.services import jobs as jobs_service
from app.services import layout, library, pending_deletes, storage_config
from app.services import storage_backends as sb
from app.storage.config import LocalConfig
from app.storage.local import LocalStorageBackend
from app.storage.location import Location
from app.tasks import base, relocate
from app.tasks.importing import _replace_file
from app.tasks.ingest import store_to_backend
from app.tasks.migrate import migrate_storage
from app.tasks.relocate import move_model_files, relocate_model_storage
from app.tasks.slicer_watch import _import_one
from tests import corpus

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")

OWNER = b"solid owner\nendsolid owner\n"


@pytest.fixture(params=["alias", "nested"])
async def pair(request, db_session, tmp_path):
    """The default backend, a second one that reaches its folder, and a way to
    plant another model's row on the second at the object of a default key."""
    nested = request.param == "nested"
    other_root = tmp_path / "shared"
    root = other_root / "inner" if nested else other_root
    root.mkdir(parents=True)
    settings = get_settings()
    default = await sb.create_backend(
        db_session, settings, "main", LocalConfig(root=str(root)), is_default=True
    )
    other = await sb.create_backend(db_session, settings, "old", LocalConfig(root=str(other_root)))
    default_id, other_id = default.id, other.id
    there = LocalStorageBackend(other_root)
    prefix = "inner/" if nested else ""

    async def own(key: str, *, data: bytes = OWNER, written: bool = True) -> File:
        model = Model(slug=f"owner-{uuid.uuid4().hex[:6]}", name="owner")
        db_session.add(model)
        await db_session.flush()
        rev = Revision(model_id=model.id, number=1, name="one", dir_name="rev-001_one")
        db_session.add(rev)
        digest = blake3.blake3(data).hexdigest()
        if await db_session.get(Blob, digest) is None:
            db_session.add(
                Blob(hash=digest, size=len(data), kind=BlobKind.MESH, format=BlobFormat.STL)
            )
        await db_session.flush()
        if written:
            there.write(prefix + key, [data])
        now = datetime.now(UTC)
        row = File(
            revision_id=rev.id,
            blob_hash=digest,
            rel_path="owned.stl",
            storage_path=prefix + key,
            backend_id=other_id,
            verified_at=now,
        )
        db_session.add(row)
        await db_session.flush()
        db_session.add(FileLocation(file_id=row.id, backend_id=other_id, verified_at=now))
        await db_session.commit()
        return row

    def bytes_at(key: str) -> bytes:
        return b"".join(there.read(prefix + key))

    return SimpleNamespace(
        default_id=default_id, own=own, bytes_at=bytes_at, root=root, settings=settings
    )


async def _model(client, name="part") -> dict:
    return (await client.post("/api/models", json={"name": name})).json()


def _url(model: dict, rel: str = "part.stl") -> str:
    rev = model["current_revision"]["id"]
    return f"/api/uploads?model_id={model['id']}&revision_id={rev}&rel_path={rel}"


async def _key(db_session, model: dict, rel: str = "part.stl") -> str:
    rev = await db_session.get(Revision, model["current_revision"]["id"])
    return layout.file_key(model["slug"], rev.dir_name, rel)


async def _rows(db_session, model: dict) -> list[File]:
    db_session.expire_all()
    stmt = select(File).join(Revision).where(Revision.model_id == model["id"]).order_by(File.id)
    return list(await db_session.scalars(stmt))


async def test_upload_is_refused(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    key = await _key(db_session, model)
    await pair.own(key)

    r = await authenticated_client.put(_url(model), content=corpus.box_stl())

    assert r.status_code == 409 and "overlapping storage" in r.json()["detail"]
    assert await _rows(db_session, model) == []
    assert pair.bytes_at(key) == OWNER


async def test_same_bytes_are_accepted(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    data = corpus.box_stl()
    await pair.own(await _key(db_session, model), data=data)

    assert (
        await authenticated_client.put(_url(model) + "&allow_duplicate=true", content=data)
    ).status_code == 201


async def test_replace_is_refused_and_keeps_the_file(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    old = corpus.box_stl()
    assert (await authenticated_client.put(_url(model), content=old)).status_code == 201
    key = await _key(db_session, model)
    await pair.own(key, data=old)

    r = await authenticated_client.put(_url(model) + "&replace=true", content=OWNER + b" ")

    assert r.status_code == 409
    assert [f.rel_path for f in await _rows(db_session, model)] == ["part.stl"]
    assert pair.bytes_at(key) == old


async def test_background_import_takes_a_free_name(
    authenticated_client, db_session, pair, tmp_path
):
    """Watched folder; re-download, zip import, slice output and intake share
    this store path."""
    model = await _model(authenticated_client)
    key = await _key(db_session, model)
    await pair.own(key)
    entry = tmp_path / "part.stl"
    entry.write_bytes(corpus.box_stl())

    _import_one(get_settings(), entry)

    [file] = await _rows(db_session, model)
    assert file.rel_path != "part.stl" and file.verified_at is not None
    assert pair.bytes_at(key) == OWNER


async def test_redownload_replace(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    old = corpus.box_stl()
    assert (await authenticated_client.put(_url(model), content=old)).status_code == 201
    key = await _key(db_session, model)
    await pair.own(key, data=old)

    spool = get_settings().data_dir / "new.stl"
    spool.write_bytes(OWNER + b" ")

    staged = StagedFile(
        token=uuid.uuid4(),
        spool_path=spool,
        blob_hash=blake3.blake3(OWNER + b" ").hexdigest(),
        size=len(OWNER) + 1,
        rel_path="part.stl",
        kind=BlobKind.MESH,
        format_=BlobFormat.STL,
    )
    with base.sync_session() as s:
        row = s.get(Model, model["id"])
        rev = s.get(Revision, row.current_revision_id)
        [prior] = s.scalars(select(File).where(File.revision_id == rev.id))
        _replace_file(s, get_settings(), row, rev, staged, prior, None)

    [file] = await _rows(db_session, model)
    assert file.rel_path != "part.stl"
    assert pair.bytes_at(key) == old


async def test_store_job_does_not_write(authenticated_client, db_session, pair):
    """The other row appeared after this one was made."""
    model = await _model(authenticated_client)
    key = await _key(db_session, model)
    data = corpus.box_stl()
    spool = get_settings().data_dir / "pending"
    spool.write_bytes(data)
    digest = blake3.blake3(data).hexdigest()
    db_session.add(Blob(hash=digest, size=len(data), kind=BlobKind.MESH, format=BlobFormat.STL))
    file = File(
        revision_id=model["current_revision"]["id"],
        blob_hash=digest,
        rel_path="part.stl",
        storage_path=key,
    )
    db_session.add(file)
    await db_session.commit()
    job = await jobs_service.create_job(
        db_session,
        id=uuid.uuid4(),
        type="store_to_backend",
        subject_type="file",
        subject_id=file.id,
    )
    await pair.own(key)

    with pytest.raises(pending_deletes.SharedObject):
        store_to_backend(str(job.id), file.id, str(spool))

    assert pair.bytes_at(key) == OWNER
    await db_session.refresh(job)
    assert job.state == "failed" and "overlapping storage" in job.error


async def test_new_revision_is_refused(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    assert (
        await authenticated_client.put(_url(model), content=corpus.box_stl())
    ).status_code == 201
    dir_name = library._dir_name(2, "two")
    # No bytes: an occupied folder is already avoided.
    await pair.own(layout.file_key(model["slug"], dir_name, "part.stl"), written=False)

    r = await authenticated_client.post(
        f"/api/models/{model['id']}/revisions", json={"name": "two"}
    )

    assert r.status_code == 409, r.text
    assert len(await _rows(db_session, model)) == 1


async def test_move_fails_and_leaves_the_file(authenticated_client, db_session, pair):
    model = await _model(authenticated_client)
    assert (
        await authenticated_client.put(_url(model), content=corpus.box_stl())
    ).status_code == 201
    [file] = await _rows(db_session, model)
    file_id, old = file.id, file.storage_path
    await pair.own(await _key(db_session, model, "moved.stl"), written=False)
    job_id = uuid.uuid4()
    await jobs_service.create_job(
        db_session,
        id=job_id,
        type="move_model_files",
        subject_type="model",
        subject_id=model["id"],
    )

    with pytest.raises(pending_deletes.SharedObject):
        move_model_files.apply(args=[str(job_id), model["id"], [[file_id, "moved.stl"]]]).get()

    [file] = await _rows(db_session, model)
    assert file.storage_path == old
    job = await db_session.get(Job, job_id)
    assert job.state == "failed" and "overlapping storage" in job.error
    assert not (pair.root / old).with_name("moved.stl").exists()


@pytest.mark.parametrize("mode", ["replicate", "move"])
async def test_relocate_does_not_copy_over(authenticated_client, db_session, pair, tmp_path, mode):
    src_root = tmp_path / "src"
    src = await sb.create_backend(db_session, pair.settings, "src", LocalConfig(root=str(src_root)))
    model = await _model(authenticated_client)
    key = await _key(db_session, model)
    data = corpus.box_stl()
    LocalStorageBackend(src_root).write(key, [data])
    digest = blake3.blake3(data).hexdigest()
    db_session.add(Blob(hash=digest, size=len(data), kind=BlobKind.MESH, format=BlobFormat.STL))
    db_session.add(
        File(
            revision_id=model["current_revision"]["id"],
            blob_hash=digest,
            rel_path="part.stl",
            storage_path=key,
            backend_id=src.id,
            verified_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    await pair.own(key)
    job = await jobs_service.create_job(
        db_session,
        id=uuid.uuid4(),
        type="relocate_model_storage",
        subject_type="model",
        subject_id=model["id"],
    )

    with pytest.raises(pending_deletes.SharedObject):
        relocate_model_storage(str(job.id), model["id"], pair.default_id, mode)

    assert pair.bytes_at(key) == OWNER
    assert b"".join(LocalStorageBackend(src_root).read(key)) == data


async def test_migrate_onto_another_backend_is_refused(db_session, tmp_path):
    settings = get_settings()
    for name, default in (("main", True), ("other", False)):
        await sb.create_backend(
            db_session,
            settings,
            name,
            LocalConfig(root=str(tmp_path / name)),
            is_default=default,
        )
    with base.sync_session() as s:
        storage_config.set_active_config_sync(s, settings, LocalConfig(root=str(tmp_path / "main")))
    job = await jobs_service.create_job(
        db_session, id=uuid.uuid4(), type="migrate_storage", subject_type="storage", subject_id=None
    )
    target = {"backend": "local", "root": str(tmp_path / "other" / "in")}

    with pytest.raises(RuntimeError, match="overlaps storage backend 'other'"):
        migrate_storage(str(job.id), target)


async def test_sidecar_is_not_written_over_a_file(pair):
    await pair.own("thing/.3dmm.json")
    layout.write_sidecar(LocalStorageBackend(pair.root), 1, "thing", "Thing")
    assert pair.bytes_at("thing/.3dmm.json") == OWNER


async def test_writers_of_one_name_take_turns(pair, monkeypatch):
    monkeypatch.setattr(pending_deletes, "_WRITER_WAIT", "100ms")
    monkeypatch.setattr(pending_deletes, "_WRITER_BACKOFF_S", ())
    with base.sync_session() as first, base.sync_session() as second:
        pending_deletes.lock_sync(first, ["a/part.stl"])
        with pytest.raises(HTTPException):
            pending_deletes.lock_sync(second, ["b/part.stl"])


async def test_overlap_is_reported(authenticated_client, pair):
    rows = (await authenticated_client.get("/api/settings/storage/backends")).json()
    assert {r["name"]: r["overlaps"] for r in rows} == {"main": ["old"], "old": ["main"]}
    status = (await authenticated_client.get("/api/admin/status?refresh=true")).json()
    assert status["services"]["storage"]["state"] == "warn"
    assert "own folder" in status["services"]["storage"]["detail"]


async def test_separate_backends_are_untouched(authenticated_client, db_session, tmp_path):
    settings = get_settings()
    for name, default in (("main", True), ("other", False)):
        await sb.create_backend(
            db_session,
            settings,
            name,
            LocalConfig(root=str(tmp_path / name)),
            is_default=default,
        )
    model = await _model(authenticated_client)

    r = await authenticated_client.put(_url(model), content=corpus.box_stl())

    assert r.status_code == 201, r.text
    rows = (await authenticated_client.get("/api/settings/storage/backends")).json()
    assert [r["overlaps"] for r in rows] == [[], []]
    status = (await authenticated_client.get("/api/admin/status?refresh=true")).json()
    assert "storage" not in status["services"]
    with base.sync_session() as one, base.sync_session() as two:
        pending_deletes.lock_sync(one, ["a/part.stl"])
        pending_deletes.lock_sync(two, ["b/part.stl"])  # shared: no waiting


async def _two(db_session, tmp_path, second: bool = True):
    settings = get_settings()
    main = await sb.create_backend(
        db_session, settings, "main", LocalConfig(root=str(tmp_path / "a")), is_default=True
    )
    nas = None
    if second:
        nas = await sb.create_backend(
            db_session, settings, "nas", LocalConfig(root=str(tmp_path / "nas"))
        )
    return main, nas


async def test_hung_mount_does_not_stall_uploads(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    await _two(db_session, tmp_path)
    model = await _model(authenticated_client)
    release = threading.Event()
    real = sb.location_of

    def hang(settings, config):
        if getattr(config, "root", "").endswith("/nas"):
            release.wait(30)  # lstat of a dead mount
        return real(settings, config)

    monkeypatch.setattr(sb, "location_of", hang)
    # Long enough to stand out from a loaded machine's own pauses.
    monkeypatch.setattr(sb, "LOCATE_TIMEOUT_S", 4.0)
    # Eager tasks would run the whole processing pipeline on this loop.
    monkeypatch.setattr("app.api.uploads.store_to_backend.apply_async", lambda **_kw: None)
    gaps: list[float] = []

    async def tick():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.02)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()

    ticker = asyncio.create_task(tick())
    try:
        started = time.monotonic()
        first = await authenticated_client.put(_url(model), content=corpus.box_stl())
        rows = await authenticated_client.get("/api/settings/storage/backends")
        took = time.monotonic() - started
        second = await authenticated_client.put(
            _url(model, "b.stl") + "&allow_duplicate=true", content=corpus.box_stl()
        )
    finally:
        ticker.cancel()
        release.set()

    assert first.status_code == second.status_code == 201, first.text
    assert rows.status_code == 200
    assert took < 2 * sb.LOCATE_TIMEOUT_S  # waited for once, not per check
    assert max(gaps) < 0.8 * sb.LOCATE_TIMEOUT_S


async def test_unreadable_row_does_not_fail_uploads(authenticated_client, db_session, tmp_path):
    _main, nas = await _two(db_session, tmp_path)
    nas_id = nas.id
    model = await _model(authenticated_client)
    await db_session.execute(
        update(StorageBackendRow)
        .where(StorageBackendRow.id == nas_id)
        .values(scheme="smb", config={"host": "x"})
    )
    await db_session.commit()

    r = await authenticated_client.put(_url(model), content=corpus.box_stl())

    assert r.status_code == 201, r.text
    with base.sync_session() as s:
        pending_deletes.lock_sync(s, ["a/part.stl"])


@pytest.mark.parametrize("second", [False, True])
async def test_redownload_may_change_the_case_of_a_name(
    authenticated_client, db_session, tmp_path, monkeypatch, second
):
    resolve = LocalStorageBackend._resolve
    monkeypatch.setattr(
        LocalStorageBackend, "_resolve", lambda self, key: resolve(self, key.lower())
    )
    await _two(db_session, tmp_path, second)
    model = await _model(authenticated_client)
    r = await authenticated_client.put(_url(model, "Part.STL"), content=corpus.box_stl())
    assert r.status_code == 201, r.text
    source = tmp_path / "n.stl"
    source.write_bytes(corpus.box_stl() + b" ")
    staged = stage_local_file(get_settings(), source, rel_path="part.stl")

    with base.sync_session() as s:
        row = s.get(Model, model["id"])
        rev = s.get(Revision, row.current_revision_id)
        [prior] = s.scalars(select(File).where(File.revision_id == rev.id))
        _replace_file(s, get_settings(), row, rev, staged, prior, None)

    assert [f.rel_path for f in await _rows(db_session, model)] == ["part.stl"]


async def test_relocate_holds_no_name_lock_when_it_takes_the_model(
    authenticated_client, db_session, tmp_path, monkeypatch
):
    """An upload takes the model row and then the name lock."""
    shared = tmp_path / "shared"
    settings = get_settings()
    main = await sb.create_backend(
        db_session, settings, "main", LocalConfig(root=str(shared)), is_default=True
    )
    await sb.create_backend(db_session, settings, "old", LocalConfig(root=str(shared)))
    src = await sb.create_backend(
        db_session, settings, "src", LocalConfig(root=str(tmp_path / "src"))
    )
    main_id, src_id = main.id, src.id
    model = await _model(authenticated_client)
    key = await _key(db_session, model)
    data = corpus.box_stl()
    LocalStorageBackend(tmp_path / "src").write(key, [data])
    digest = blake3.blake3(data).hexdigest()
    db_session.add(Blob(hash=digest, size=len(data), kind=BlobKind.MESH, format=BlobFormat.STL))
    db_session.add(
        File(
            revision_id=model["current_revision"]["id"],
            blob_hash=digest,
            rel_path="part.stl",
            storage_path=key,
            backend_id=src_id,
            verified_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    job_id = uuid.uuid4()
    await jobs_service.create_job(
        db_session,
        id=job_id,
        type="relocate_model_storage",
        subject_type="model",
        subject_id=model["id"],
    )
    free: list[bool] = []
    real = relocate.lock_model_row_sync

    def lock_model(s, model_id):
        with base.sync_session() as other:
            name = pending_deletes._lock_name(key)
            free.append(other.scalar(pending_deletes._EXCLUSIVE, {"name": name}))
        return real(s, model_id)

    monkeypatch.setattr(relocate, "lock_model_row_sync", lock_model)

    relocate_model_storage(str(job_id), model["id"], main_id, "move")

    assert free == [True]
    [file] = await _rows(db_session, model)
    assert file.backend_id == main_id


@pytest.mark.parametrize("alias_of", ["main", "other"])
async def test_migrate_to_an_unnamed_alias_is_refused(db_session, tmp_path, monkeypatch, alias_of):
    """Two names for one folder, which the settings cannot show (a symlink
    with path resolution off stands in for two host names for one NAS)."""
    settings = get_settings()
    for name, default in (("main", True), ("other", False)):
        await sb.create_backend(
            db_session, settings, name, LocalConfig(root=str(tmp_path / name)), is_default=default
        )
        (tmp_path / name).mkdir(exist_ok=True)
    (tmp_path / "alias").symlink_to(tmp_path / alias_of)

    def by_name(_settings, config):
        return Location(("local",), tuple(str(config.root).split("/")))

    monkeypatch.setattr("app.tasks.migrate.location_of", by_name)
    monkeypatch.setattr(sb, "location_of", by_name)
    with base.sync_session() as s:
        storage_config.set_active_config_sync(s, settings, LocalConfig(root=str(tmp_path / "main")))
    job = await jobs_service.create_job(
        db_session, id=uuid.uuid4(), type="migrate_storage", subject_type="storage", subject_id=None
    )

    with pytest.raises(RuntimeError, match="the new location overlaps"):
        migrate_storage(str(job.id), {"backend": "local", "root": str(tmp_path / "alias")})
    assert not list((tmp_path / alias_of).glob(".tdmm-probe-*"))
