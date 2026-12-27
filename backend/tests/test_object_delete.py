"""Every way found to lose a library object's bytes: aliased and nested
backends, deletes overtaken by a re-upload, a re-download racing a user, and
case-folding shares."""

from __future__ import annotations

import asyncio
import errno
import re
import threading
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.config import get_settings
from app.models import File, FileLocation, PendingStorageDelete, Revision
from app.services import library, pending_deletes
from app.services import storage_backends as sb
from app.storage.config import LocalConfig
from app.storage.local import LocalStorageBackend
from app.tasks import base, ingest
from app.tasks.importing import redownload_model
from app.tasks.relocate import _relocate_one_file
from tests import corpus
from tests.test_redownload import _seed_redownload_job, _seed_source_model
from tests.test_relocate import _make_backend, _seed_model_with_file

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")

USER_KEY = "widget/rev-001_imported/user.stl"


async def _rows(db_session) -> list[File]:
    query = select(File).execution_options(populate_existing=True)
    return list((await db_session.scalars(query)).all())


@pytest.mark.parametrize("how", ["replica", "primary"])
async def test_redownload_over_an_aliased_backend_keeps_the_new_file(
    db_session, backend, fake_import, how
) -> None:
    model, _, f = await _seed_source_model(db_session, backend)
    alias = await sb.create_backend(
        db_session, get_settings(), "alias", LocalConfig(root=str(backend.root))
    )
    if how == "replica":
        db_session.add(FileLocation(file_id=f.id, backend_id=alias.id, verified_at=f.verified_at))
    else:
        f.backend_id = alias.id
    await db_session.commit()
    fake_import.files = {"part.stl": corpus.box_stl()}

    redownload_model(await _seed_redownload_job(db_session, model.id), model.id, "replace")

    rows = await _rows(db_session)
    assert rows and all(backend.exists(r.storage_path) for r in rows)


async def test_delete_on_a_nested_backend_keeps_the_shared_object(db_session, tmp_path) -> None:
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    b = await sb.create_backend(
        db_session, get_settings(), "nest", LocalConfig(root=str(tmp_path / "one" / "sub"))
    )
    m, rev, f = await _seed_model_with_file(db_session, sa, a.id)
    sa.write("sub/w/r/x.stl", [b"hello-world"])
    r2 = Revision(model_id=m.id, number=2, name="n", dir_name="r2")
    db_session.add(r2)
    await db_session.flush()
    common = {"blob_hash": f.blob_hash, "verified_at": f.verified_at}
    f1 = File(
        revision_id=rev.id,
        rel_path="q.stl",
        storage_path="sub/w/r/x.stl",
        backend_id=a.id,
        **common,
    )
    f2 = File(
        revision_id=r2.id, rel_path="x.stl", storage_path="w/r/x.stl", backend_id=b.id, **common
    )
    db_session.add_all([f1, f2])
    await db_session.commit()

    await library._hard_delete_file_row(db_session, get_settings(), file=f2, model=m)

    assert sa.exists("sub/w/r/x.stl")
    # The last row using it goes: now the object does too.
    await library._hard_delete_file_row(db_session, get_settings(), file=f1, model=m)
    assert not sa.exists("sub/w/r/x.stl")
    assert not list(await db_session.scalars(select(PendingStorageDelete)))


async def test_reupload_during_a_slow_delete_survives(
    authenticated_client, db_session, backend, monkeypatch
) -> None:
    c = authenticated_client
    m = (await c.post("/api/models", json={"name": "W"})).json()
    rid = m["current_revision"]["id"] if m.get("current_revision") else m["current_revision_id"]

    async def up():
        url = f"/api/uploads?model_id={m['id']}&revision_id={rid}&rel_path=a.stl"
        return await c.put(url + "&allow_duplicate=true", content=corpus.box_stl())

    r = await up()
    assert r.status_code < 300, r.text
    started, go = threading.Event(), threading.Event()
    real = pending_deletes.delete_collecting

    def slow(targets):
        started.set()
        go.wait(20)
        return real(targets)

    monkeypatch.setattr(pending_deletes, "delete_collecting", slow)
    deleting = asyncio.create_task(c.delete(f"/api/files/{r.json()['file_id']}"))
    assert await asyncio.to_thread(started.wait, 20)
    uploading = asyncio.create_task(up())
    await asyncio.sleep(0.5)
    assert not uploading.done()  # it waits for the delete to finish
    go.set()
    assert (await deleting).status_code < 300
    assert (await uploading).status_code < 300

    rows = await _rows(db_session)
    assert rows and all(backend.exists(r.storage_path) for r in rows)


@pytest.mark.parametrize("settled", [False, True])
async def test_redownload_ignores_a_concurrent_user_upload(
    db_session, backend, fake_import, monkeypatch, settled
) -> None:
    fake_import.files = {"part.stl": corpus.box_stl()}
    model, rev, f = await _seed_source_model(db_session, backend)
    rid, blob_hash, backend_id = rev.id, f.blob_hash, f.backend_id
    if settled:
        backend.write(USER_KEY, [b"old-bytes"])
    real = ingest.store_to_backend

    def racing(*args, **kwargs):
        with base.sync_session() as s:
            s.add(
                File(
                    revision_id=rid,
                    blob_hash=blob_hash,
                    rel_path="user.stl",
                    storage_path=USER_KEY,
                    verified_at=datetime.now(UTC) if settled else None,
                    backend_id=backend_id if settled else None,
                )
            )
            s.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(ingest, "store_to_backend", racing)
    redownload_model(await _seed_redownload_job(db_session, model.id), model.id, "replace")

    rows = await _rows(db_session)
    assert "user.stl" in [r.rel_path for r in rows]
    assert not any(".replaced-" in r.rel_path for r in rows)
    assert all(backend.exists(r.storage_path) for r in rows if r.verified_at)


async def test_queued_delete_spares_a_case_twin_on_a_folding_share(
    db_session, tmp_path, monkeypatch
) -> None:
    resolve = LocalStorageBackend._resolve
    monkeypatch.setattr(LocalStorageBackend, "_resolve", lambda self, k: resolve(self, k.lower()))
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    _, _, f = await _seed_model_with_file(db_session, sa, a.id)
    folder, name = f.storage_path.rsplit("/", 1)
    db_session.add(PendingStorageDelete(backend_id=a.id, key=f"{folder}/{name.upper()}"))
    await db_session.commit()

    with base.sync_session() as s:
        assert pending_deletes.retry_sync(s, get_settings()) == 1

    assert sa.exists(f.storage_path)


async def test_delete_is_put_off_while_the_object_is_being_written(db_session, tmp_path) -> None:
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    sa.write("m/r/part.stl", [b"x"])
    with base.sync_session() as s:
        queued = pending_deletes.queue_sync(s, [(a.id, "m/r/part.stl")])
        s.commit()

    with pending_deletes.holding(["other/PART.stl"]):
        assert pending_deletes.purge(get_settings(), queued) == 0
    assert sa.exists("m/r/part.stl")

    assert pending_deletes.purge(get_settings(), queued) == 1
    assert not sa.exists("m/r/part.stl")


async def test_new_version_keeps_long_names_the_storage_holds(
    authenticated_client, db_session, backend, monkeypatch
) -> None:
    """S3 and SMB store names local disk can't; a short name stands in."""
    m = (await authenticated_client.post("/api/models", json={"name": "Long"})).json()
    rid = m["current_revision"]["id"]
    r = await authenticated_client.put(
        f"/api/uploads?model_id={m['id']}&revision_id={rid}&rel_path=a.stl",
        content=corpus.box_stl(),
    )
    assert r.status_code == 201, r.text
    monkeypatch.setattr(library, "segment_too_long", lambda path: True)

    r = await authenticated_client.post(f"/api/models/{m['id']}/revisions", json={})

    assert r.status_code == 201, r.text
    assert len(await _rows(db_session)) == 2


@pytest.mark.parametrize(
    "name", ["plain.stl", "İÇ PARÇA.stl", "ΒΑΣΗΣ v2.stl", "ÉÀ.stl", "a_b%c.stl"]
)
async def test_a_queued_delete_spares_an_object_in_use_whatever_its_name(
    db_session, tmp_path, name
) -> None:
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    _, rev, f = await _seed_model_with_file(db_session, sa, a.id)
    key = f"m/r/{name}"
    sa.write(key, [b"x"])
    db_session.add(
        File(
            revision_id=rev.id,
            blob_hash=f.blob_hash,
            rel_path=name,
            storage_path=key,
            backend_id=a.id,
            verified_at=f.verified_at,
        )
    )
    db_session.add(PendingStorageDelete(backend_id=a.id, key=key))
    await db_session.commit()

    with base.sync_session() as s:
        pending_deletes.retry_sync(s, get_settings())

    assert sa.exists(key)


@pytest.mark.parametrize(
    ("row_name", "queued_name"),
    [("\u00e9.stl", "e\u0301.stl"), ("ΒΑΣΗΣ.stl", "βασησ.stl")],
)
async def test_folding_share_twins_are_spared(
    db_session, tmp_path, monkeypatch, row_name, queued_name
) -> None:
    def fold(key: str) -> str:
        return unicodedata.normalize("NFC", key).casefold()

    resolve = LocalStorageBackend._resolve
    monkeypatch.setattr(LocalStorageBackend, "_resolve", lambda self, k: resolve(self, fold(k)))
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    _, rev, f = await _seed_model_with_file(db_session, sa, a.id)
    sa.write(f"m/r/{row_name}", [b"x"])
    db_session.add(
        File(
            revision_id=rev.id,
            blob_hash=f.blob_hash,
            rel_path=row_name,
            storage_path=f"m/r/{row_name}",
            backend_id=a.id,
            verified_at=f.verified_at,
        )
    )
    db_session.add(PendingStorageDelete(backend_id=a.id, key=f"m/r/{queued_name}"))
    await db_session.commit()

    with base.sync_session() as s:
        pending_deletes.retry_sync(s, get_settings())

    assert sa.exists(f"m/r/{row_name}")


@pytest.mark.parametrize("full", [False, True])
async def test_move_off_a_full_disk_frees_the_source(
    db_session, tmp_path, monkeypatch, full
) -> None:
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    b, target = await _make_backend(db_session, tmp_path, "two")
    _, _, f = await _seed_model_with_file(db_session, sa, a.id)
    key, file_id, target_id = f.storage_path, f.id, b.id
    real = LocalStorageBackend.write

    def write(self, k, chunks):
        if full and self.root == sa.root:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, k, chunks)

    monkeypatch.setattr(LocalStorageBackend, "write", write)
    with base.sync_session() as s:
        _relocate_one_file(s, get_settings(), file_id, target_id, target, "move")

    assert target.exists(key) and not sa.exists(key)
    left = [p.name for root in (sa.root, target.root) for p in root.rglob(".tdmm-*")]
    assert not left


async def test_an_offline_backend_keeps_the_delete_queued_for_thirty_days(
    db_session, tmp_path, monkeypatch
) -> None:
    a, sa = await _make_backend(db_session, tmp_path, "one", is_default=True)
    sa.write("m/r/a.stl", [b"x"])
    row = PendingStorageDelete(backend_id=a.id, key="m/r/a.stl", attempts=1000)
    db_session.add(row)
    await db_session.commit()

    def offline(self, key):
        raise OSError(errno.EHOSTUNREACH, "no route to host")

    monkeypatch.setattr(LocalStorageBackend, "exists", offline)
    with base.sync_session() as s:
        assert pending_deletes.retry_sync(s, get_settings()) == 0
        s.execute(update(PendingStorageDelete).values(created_at=func.now() - timedelta(days=31)))
        s.commit()
        assert pending_deletes.retry_sync(s, get_settings()) == 1


async def test_upload_blocked_by_a_delete_is_a_503(authenticated_client, monkeypatch) -> None:
    monkeypatch.setattr(pending_deletes, "_WRITER_WAIT", "200ms")
    m = (await authenticated_client.post("/api/models", json={"name": "Busy"})).json()
    url = f"/api/uploads?model_id={m['id']}&revision_id={m['current_revision']['id']}"

    with base.sync_session() as s:
        s.execute(pending_deletes._EXCLUSIVE, {"name": pending_deletes._lock_name("a.stl")})
        r = await authenticated_client.put(url + "&rel_path=a.stl", content=corpus.box_stl())

    assert r.status_code == 503, r.text
    assert "try again" in r.json()["detail"]


def test_only_pending_deletes_deletes_library_objects() -> None:
    app = Path(__file__).parents[1] / "app"
    # probe and backup objects are not library files
    allowed = {"services/pending_deletes.py", "services/storage_probe.py", "services/backup.py"}
    call = re.compile(r"(backend\w*|\bbe|\bb|\ba|source|target|holder|dest|\))\.delete\b(?!\()?")
    found = [
        f"{path.relative_to(app)}:{number}: {line.strip()}"
        for path in app.rglob("*.py")
        if path.relative_to(app).as_posix() not in allowed
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if call.search(line) and "@" not in line and "``" not in line
    ]
    assert not found, "delete library objects through services.pending_deletes: " + str(found)


def test_library_writes_go_through_the_write_guard() -> None:
    """A new backend write must call ``pending_deletes.ensure_free``/``shared``
    first; then count it here."""
    app = Path(__file__).parents[1] / "app"
    expected = {
        "services/backup.py": 2,  # backup objects, not library files
        "services/storage_probe.py": 1,  # probe objects
        "services/pending_deletes.py": 2,  # probe objects
        "services/mesh_combine.py": 1,  # an array, not storage
        "services/layout.py": 1,  # sidecar, behind sidecar_shared
        "services/library.py": 1,  # revision copy
        "tasks/ingest.py": 1,
        "tasks/migrate.py": 1,  # whole-tree copy; overlapping targets are refused
        "tasks/relocate.py": 2,
    }
    call = re.compile(
        r"(backend\w*|\bbe|\bb|\ba|source|target|holder|dest|\))\.(write|copy|move)\b(?!\()?"
    )
    found: dict[str, int] = {}
    for path in app.rglob("*.py"):
        name = path.relative_to(app).as_posix()
        if name.startswith("storage/"):
            continue
        for line in path.read_text().splitlines():
            if call.search(line) and "``" not in line and not line.lstrip().startswith("#"):
                found[name] = found.get(name, 0) + 1
    assert found == expected
