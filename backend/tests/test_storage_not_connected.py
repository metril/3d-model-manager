"""A local folder that is missing, or an empty mount point, takes no writes."""

from __future__ import annotations

import shutil

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import FileLocation, PendingStorageDelete, ScanRun
from app.services import pending_deletes, scanner
from app.services import storage_backends as sb
from app.storage.config import LocalConfig
from app.storage.errors import StorageNotConnected
from app.storage.local import LocalStorageBackend
from app.tasks import base
from tests import corpus
from tests.test_write_guard import _model, _url

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


async def _drive(db_session, tmp_path):
    root = tmp_path / "drive"
    await sb.create_backend(
        db_session, get_settings(), "nas", LocalConfig(root=str(root)), is_default=True
    )
    return root


async def test_missing_root_refuses_uploads(authenticated_client, db_session, tmp_path):
    root = await _drive(db_session, tmp_path)
    model = await _model(authenticated_client)
    shutil.rmtree(root, ignore_errors=True)

    r = await authenticated_client.put(_url(model), content=corpus.box_stl())

    assert r.status_code == 503 and "not connected" in r.json()["detail"], r.text
    assert not root.exists()


async def test_empty_mount_point_refuses_uploads(authenticated_client, db_session, tmp_path):
    root = await _drive(db_session, tmp_path)
    model = await _model(authenticated_client)
    assert (
        await authenticated_client.put(_url(model), content=corpus.box_stl())
    ).status_code == 201
    shutil.rmtree(root)
    root.mkdir()

    r = await authenticated_client.put(
        _url(model, "b.stl") + "&allow_duplicate=true", content=corpus.box_stl()
    )

    assert r.status_code == 503 and "not connected" in r.json()["detail"], r.text
    assert list(root.iterdir()) == []


async def _stored(client, db_session, tmp_path):
    root = await _drive(db_session, tmp_path)
    model = await _model(client)
    body = corpus.box_stl()
    r = await client.put(_url(model), content=body)
    assert r.status_code == 201, r.text
    row = (await sb.list_backends(db_session))[0]
    await db_session.refresh(row)
    return root, model, row, r.json()["file_id"], body


def _again(model, rel="b.stl"):
    return _url(model, rel) + "&allow_duplicate=true"


async def test_leftovers_do_not_make_a_mount_point_connected(
    authenticated_client, db_session, tmp_path
):
    root, model, row, _, body = await _stored(authenticated_client, db_session, tmp_path)
    shutil.rmtree(root)
    root.mkdir()
    (root / "lost+found").mkdir()
    (root / ".tdmm-probe-1").write_bytes(b"x")
    r = await authenticated_client.put(_again(model), content=body)
    assert r.status_code == 503, r.text

    # The way forward for someone who means to start empty.
    (root / "start").mkdir()
    r = await authenticated_client.put(_again(model), content=body)
    assert r.status_code == 201, r.text


async def test_restore_before_the_files(authenticated_client, db_session, tmp_path):
    root, model, row, file_id, body = await _stored(authenticated_client, db_session, tmp_path)
    root.rename(tmp_path / "elsewhere")
    root.mkdir()
    url = f"/api/files/{file_id}/download"
    assert (await authenticated_client.get(url)).status_code == 503
    assert (await authenticated_client.put(_again(model), content=body)).status_code == 503
    root.rmdir()
    (tmp_path / "elsewhere").rename(root)
    assert (await authenticated_client.get(url)).content == body
    assert (await authenticated_client.put(_again(model), content=body)).status_code == 201


async def test_emptied_library_and_new_backend_take_writes(
    authenticated_client, db_session, tmp_path
):
    root, model, row, file_id, body = await _stored(authenticated_client, db_session, tmp_path)
    r = await authenticated_client.delete(f"/api/files/{file_id}")
    assert r.status_code in (200, 204), r.text
    for child in root.iterdir():
        shutil.rmtree(child)
    await db_session.rollback()
    if not await db_session.scalar(select(FileLocation.file_id).limit(1)):
        r = await authenticated_client.put(_again(model), content=body)
        assert r.status_code == 201, r.text
    r = await authenticated_client.post(
        "/api/settings/storage/backends",
        json={"name": "new", "config": {"backend": "local", "root": str(tmp_path / "new")}},
    )
    assert r.status_code == 201, r.text
    assert (tmp_path / "new").is_dir()


async def test_first_run_creates_the_default_folder(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARY_ROOT", str(tmp_path / "fresh"))
    get_settings.cache_clear()
    await sb.prepare_first_run(db_session, get_settings())
    assert (tmp_path / "fresh").is_dir()


async def test_purge_keeps_its_row_while_disconnected(authenticated_client, db_session, tmp_path):
    root, model, row, _, _ = await _stored(authenticated_client, db_session, tmp_path)
    queued = PendingStorageDelete(backend_id=row.id, key="gone/x.stl")
    db_session.add(queued)
    await db_session.commit()
    queued_id = queued.id
    shutil.rmtree(root)

    pending_deletes.purge(get_settings(), [queued_id])

    await db_session.rollback()
    assert await db_session.get(PendingStorageDelete, queued_id) is not None
    assert not root.exists()


async def test_scan_says_not_connected_instead_of_marking_missing(
    authenticated_client, db_session, tmp_path
):
    root, model, row, file_id, _ = await _stored(authenticated_client, db_session, tmp_path)
    shutil.rmtree(root)
    other = tmp_path / "other"
    await sb.create_backend(db_session, get_settings(), "usb", LocalConfig(root=str(other)))
    (other / "dropped").mkdir()
    (other / "dropped" / "new.stl").write_bytes(corpus.box_stl())

    with base.sync_session() as s:
        run_id = _scan_run(s).id
        scanner.run_scan_all_backends(s, get_settings(), run_id)
        run = s.get(ScanRun, run_id)

    assert run.state == "done" and run.missing == 0 and run.adopted == 1, run.report
    assert [e["storage_path"] for e in run.report["errors"]] == ["storage backend 'nas'"]
    assert not root.exists()


async def test_status_and_list_show_it(authenticated_client, db_session, tmp_path):
    root, _, row, _, _ = await _stored(authenticated_client, db_session, tmp_path)
    shutil.rmtree(root)
    listed = (await authenticated_client.get("/api/settings/storage/backends")).json()
    assert [b["connected"] for b in listed] == [False]


def _move(client, row, root, **params):
    return client.put(
        f"/api/settings/storage/backends/{row.id}",
        json={"config": {"backend": "local", "root": str(root)}},
        params=params,
    )


async def test_moved_by_hand_then_edited(authenticated_client, db_session, tmp_path):
    root, model, row, file_id, body = await _stored(authenticated_client, db_session, tmp_path)
    moved = tmp_path / "moved"
    root.rename(moved)
    assert (await authenticated_client.put(_again(model), content=body)).status_code == 503

    r = await _move(authenticated_client, row, moved)
    assert r.status_code == 200, r.text
    assert (await authenticated_client.get(f"/api/files/{file_id}/download")).content == body
    assert (await authenticated_client.put(_again(model), content=body)).status_code == 201


async def test_mistyped_path_asks_and_creates_nothing(authenticated_client, db_session, tmp_path):
    _, _, row, _, _ = await _stored(authenticated_client, db_session, tmp_path)
    typo = tmp_path / "tpyo"
    r = await _move(authenticated_client, row, typo)
    assert r.status_code == 409 and r.json()["code"] == "files_not_found", r.text
    r = await _move(authenticated_client, row, typo, confirm="true")
    assert r.status_code == 200, r.text
    assert not typo.exists()


@pytest.mark.parametrize("same_size", [True, False])
async def test_same_names_with_other_contents_ask(
    authenticated_client, db_session, tmp_path, same_size
):
    root, _, row, _, body = await _stored(authenticated_client, db_session, tmp_path)
    other = tmp_path / "other"
    shutil.copytree(root, other)
    for path in other.rglob("part.stl"):
        path.write_bytes(bytes(len(body) if same_size else 3))
    r = await _move(authenticated_client, row, other)
    assert r.status_code == 409, r.text


async def test_partial_move_saves(authenticated_client, db_session, tmp_path):
    root, model, row, _, body = await _stored(authenticated_client, db_session, tmp_path)
    assert (await authenticated_client.put(_again(model), content=body)).status_code == 201
    part = tmp_path / "part"
    shutil.copytree(root, part)
    next(part.rglob("b.stl")).unlink()
    r = await _move(authenticated_client, row, part)
    assert r.status_code == 200, r.text


def _scan_run(session):
    run = ScanRun(state="running")
    session.add(run)
    session.commit()
    return run


@pytest.mark.parametrize(
    "op",
    [
        lambda b: b.write("m/a.stl", [b"x"]),
        lambda b: b.move("m/a.stl", "m/b.stl"),
        lambda b: b.copy("m/a.stl", "m/b.stl"),
        lambda b: b.mkdirs("m/v2"),
        lambda b: b.delete("m/a.stl"),
        lambda b: b.exists("m/a.stl"),
    ],
    ids=["write", "rename", "replicate", "folder", "delete", "exists"],
)
def test_every_operation_refuses_a_missing_root(tmp_path, op):
    backend = LocalStorageBackend(tmp_path / "gone")
    with pytest.raises(StorageNotConnected):
        op(backend)
    assert not backend.root.exists()
