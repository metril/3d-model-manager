"""Data-safety regressions: overlapping storage backends, backups that stay
findable, recycle-bin scanning, adopted-file renames and odd file names."""

from __future__ import annotations

import subprocess

import pytest

from app.config import get_settings
from app.models import BackupRun, File, FileLocation, Revision, ScanRun, Setting
from app.services import backup as svc
from app.services import file_reaper, git_backup, scanner
from app.services import storage_backends as sb
from app.storage.config import LocalConfig, S3Config, SmbConfig
from app.storage.local import LocalStorageBackend
from app.storage.location import location_of
from app.tasks import base
from app.tasks.ops import backup_run
from app.tasks.relocate import move_model_files, relocate_all_models, relocate_model_storage
from app.tasks.scan import scan_library
from tests.test_relocate import _make_backend, _seed_model_with_file, _seed_relocate_job

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


@pytest.fixture
def fake_pg_dump(monkeypatch):
    def _run(cmd, stdout=None, **kw):
        stdout.write(b"PGDMP-fake")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(svc.subprocess, "run", _run)


async def _alias_backend(db_session, name, root):
    # Straight through the service: a row the API would now refuse.
    return await sb.create_backend(db_session, get_settings(), name, LocalConfig(root=str(root)))


# -- same location -------------------------------------------------------


def test_location_identity(tmp_path) -> None:
    s = get_settings()
    (tmp_path / "a").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "a")
    a = location_of(s, LocalConfig(root=str(tmp_path / "a")))
    assert a.same(location_of(s, LocalConfig(root=str(tmp_path / "link"))))
    child = location_of(s, LocalConfig(root=str(tmp_path / "a" / "b")))
    assert a.overlaps(child) and a.prefix_to(child) == "b/" and child.prefix_to(a) is None
    s3 = {"bucket": "x", "access_key": "k", "secret_key": "s", "prefix": "lib"}
    one = location_of(s, S3Config(**s3, endpoint_url="http://Minio:80/"))
    assert one.same(location_of(s, S3Config(**s3, endpoint_url="http://minio")))
    assert not one.overlaps(location_of(s, S3Config(**{**s3, "prefix": "libs"})))
    smb = {"share": "S", "username": "u", "password": "p"}
    nas = location_of(s, SmbConfig(**smb, host="NAS", root="Lib"))
    assert nas.same(location_of(s, SmbConfig(**{**smb, "share": "s"}, host="nas", root="lib/")))


@pytest.mark.parametrize("mode", ["move", "replicate"])
async def test_relocate_onto_the_same_folder_keeps_the_file(db_session, tmp_path, mode) -> None:
    row, store = await _make_backend(db_session, tmp_path, "one", is_default=True)
    (tmp_path / "link").symlink_to(tmp_path / "one")
    alias = await _alias_backend(db_session, "alias", tmp_path / "link")
    model, _, file = await _seed_model_with_file(db_session, store, row.id)

    relocate_model_storage(await _seed_relocate_job(db_session, model.id), model.id, alias.id, mode)

    assert b"".join(store.read(file.storage_path)) == b"hello-world"
    await db_session.refresh(file)
    assert file.backend_id == (alias.id if mode == "move" else row.id)


async def test_move_all_detects_an_alias_the_config_cannot(
    db_session, tmp_path, monkeypatch
) -> None:
    """Two addresses for one store: only the probe can tell."""
    from app.storage import location as loc
    from app.tasks import relocate

    row, store = await _make_backend(db_session, tmp_path, "one", is_default=True)
    alias = await _alias_backend(db_session, "alias", tmp_path / "one")
    monkeypatch.setattr(
        relocate,
        "location_for_id_sync",
        lambda s, settings, backend_id: loc.Location(("fake", str(backend_id)), ()),
    )
    model, _, file = await _seed_model_with_file(db_session, store, row.id)

    relocate_all_models(await _seed_relocate_job(db_session, model.id), alias.id, "move")

    assert b"".join(store.read(file.storage_path)) == b"hello-world"
    await db_session.refresh(file)
    assert file.backend_id == alias.id
    assert await db_session.get(FileLocation, (file.id, row.id)) is None
    assert [e.key for e in store.walk("")] == [file.storage_path]


async def test_api_refuses_overlapping_backends(authenticated_client, tmp_path) -> None:
    c = authenticated_client
    first = {"backend": "local", "root": str(tmp_path / "lib")}
    r = await c.post("/api/settings/storage/backends", json={"name": "a", "config": first})
    assert r.status_code == 201, r.text
    for root in ("lib", "lib/sub", ""):
        cfg = {"backend": "local", "root": str(tmp_path / root)}
        r = await c.post("/api/settings/storage/backends", json={"name": "b", "config": cfg})
        assert r.status_code == 409, r.text
    other = {"backend": "local", "root": str(tmp_path / "other")}
    r = await c.post("/api/settings/storage/backends", json={"name": "b", "config": other})
    bid = r.json()["id"]
    r = await c.put(f"/api/settings/storage/backends/{bid}", json={"config": first})
    assert r.status_code == 409, r.text


# -- S3 endpoint / scan errors --------------------------------------------


async def test_s3_endpoint_without_scheme(authenticated_client, db_session) -> None:
    c = authenticated_client
    cfg = {"bucket": "b", "access_key": "k", "secret_key": "s", "endpoint_url": "minio:9000"}
    r = await c.post(
        "/api/settings/storage/backends", json={"name": "s3", "config": {"backend": "s3", **cfg}}
    )
    assert r.status_code == 422, r.text
    r = await c.post("/api/settings/storage/test", json={"backend": "s3", "config": cfg})
    assert r.status_code == 200 and r.json()["ok"] is False, r.text

    row = await sb.create_backend(db_session, get_settings(), "bad", S3Config(**cfg))
    r = await c.post(f"/api/settings/storage/backends/{row.id}/test")
    assert r.status_code == 200 and r.json()["ok"] is False, r.text

    with base.sync_session() as s:
        run = ScanRun(state="queued")
        s.add(run)
        s.commit()
        run_id = run.id
    with pytest.raises(ValueError):
        scan_library(run_id)
    with base.sync_session() as s:
        run = s.get(ScanRun, run_id)
        assert run.state == "failed"
        assert "storage backend 'bad'" in run.report["error"]


# -- scanner --------------------------------------------------------------


def _scan() -> ScanRun:
    with base.sync_session() as s:
        run = ScanRun(state="running")
        s.add(run)
        s.commit()
        scanner.run_scan_all_backends(s, get_settings(), run.id)
        s.refresh(run)
        s.expunge(run)
        return run


async def test_scan_skips_system_folders_but_keeps_tracked_files(db_session, tmp_path) -> None:
    row, store = await _make_backend(db_session, tmp_path, "lib", is_default=True)
    _, _, file = await _seed_model_with_file(db_session, store, row.id, rel_path=".hidden/part.stl")
    for key in (
        "#recycle/a.stl",
        "@eaDir/b.stl",
        ".deleted/c.stl",
        "$RECYCLE.BIN/d.stl",
        "m/System Volume Information/e.stl",
        "m/.tdmm-probe-1",
        "m/x.stl.tdmm-mv-ab",
        "m/.tdmm-mv-cd",
    ):
        store.write(key, [key.encode()])

    run = _scan()

    assert run.adopted == 0 and run.missing == 0, run.report
    await db_session.refresh(file)
    assert file.storage_path.endswith(".hidden/part.stl")


async def test_scan_of_nested_backends_does_not_adopt_twice(db_session, tmp_path) -> None:
    row, store = await _make_backend(db_session, tmp_path, "lib", is_default=True)
    inner_row, inner = await _make_backend(db_session, tmp_path / "lib", "inner")
    await _seed_model_with_file(db_session, store, row.id, slug="outer")
    await _seed_model_with_file(db_session, inner, inner_row.id, slug="nested", content=b"two")

    run = _scan()

    assert run.adopted == 0 and run.missing == 0, run.report


# -- rename of an adopted file ---------------------------------------------


@pytest.mark.parametrize("key", ["dropped/part.stl", "loose.stl"])
async def test_rename_adopted_file(db_session, tmp_path, key) -> None:
    _, store = await _make_backend(db_session, tmp_path, "lib", is_default=True)
    store.write(key, [b"mesh"])
    _scan()
    with base.sync_session() as s:
        file = s.query(File).one()
        file_id = file.id
        model_id = s.get(Revision, file.revision_id).model_id

    job = await _seed_relocate_job(db_session, model_id)
    move_model_files.apply(args=[job, model_id, [[file_id, "new.stl"]]]).get()

    expected = key.rsplit("/", 1)[0] + "/new.stl" if "/" in key else "new.stl"
    file = await db_session.get(File, file_id)
    assert (file.storage_path, file.rel_path) == (expected, "new.stl")
    assert store.exists(expected) and not store.exists(key)


# -- reaper / long names ----------------------------------------------------


async def test_reaper_leaves_user_names_containing_replaced(db_session, tmp_path) -> None:
    row, store = await _make_backend(db_session, tmp_path, "lib", is_default=True)
    _, _, file = await _seed_model_with_file(
        db_session, store, row.id, rel_path="gear.replaced-v2.stl"
    )
    with base.sync_session() as s:
        file_reaper.reap_unverified_files_sync(s, get_settings())
    await db_session.refresh(file)
    assert file.rel_path == "gear.replaced-v2.stl"


def test_long_file_name_writes_and_copies(tmp_path) -> None:
    store = LocalStorageBackend(tmp_path)
    name = "n" * 250 + ".stl"
    store.write(name, [b"x"])
    store.copy(name, "sub/" + name)
    assert store.exists("sub/" + name)


# -- backups -----------------------------------------------------------------


def _backup() -> int:
    with base.sync_session() as s:
        run_id = svc.new_run(s, "manual", None).id
    backup_run.delay(run_id).get()
    return run_id


@pytest.mark.parametrize("recorded", [True, False])
async def test_restore_and_prune_after_default_changed(
    db_session, tmp_path, fake_pg_dump, recorded
) -> None:
    first, store = await _make_backend(db_session, tmp_path, "one", is_default=True)
    second, _ = await _make_backend(db_session, tmp_path, "two")
    with base.sync_session() as s:
        s.add(Setting(key="ops", value={"backup_retention": 1}))
        s.commit()
    old_id = _backup()
    with base.sync_session() as s:
        run = s.get(BackupRun, old_id)
        assert run.backend_id == first.id
        location = run.location
        if not recorded:
            run.backend_id = None
            s.commit()
    await sb.set_default_backend(db_session, second.id)

    with base.sync_session() as s:
        assert svc.restore_settings(s, get_settings(), s.get(BackupRun, old_id)) >= 1
    _backup()
    assert list(store.walk(location)) == []
    with base.sync_session() as s:
        assert s.get(BackupRun, old_id).status == "pruned"


async def test_restore_with_missing_object_is_409(authenticated_client, fake_pg_dump) -> None:
    run_id = _backup()
    with base.sync_session() as s:
        s.get(BackupRun, run_id).location = "backups/gone"
        s.commit()
    r = await authenticated_client.post(f"/api/admin/backups/{run_id}/restore-settings")
    assert r.status_code == 409, r.text
    assert "missing" in r.json()["detail"]


def test_backup_failure_is_notified(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(
        "app.services.notify.events.emit", lambda ev, pid=None, payload=None: sent.append(ev)
    )
    monkeypatch.setattr(
        svc.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b"boom")
    )
    _backup()
    assert sent == ["backup_failed"]


def test_oversized_dump_is_reported(monkeypatch, fake_pg_dump) -> None:
    pushed = []
    monkeypatch.setattr(git_backup, "MAX_FILE_BYTES", 1)
    monkeypatch.setattr(git_backup, "push_file", lambda **kw: pushed.append(kw["path"]))
    with base.sync_session() as s:
        cfg = {"git_provider": "github", "git_repo": "o/r", "git_token_enc": "t"}
        s.add(Setting(key="ops", value=cfg))
        s.commit()
    run_id = _backup()
    with base.sync_session() as s:
        run = s.get(BackupRun, run_id)
        assert run.status == "ok" and run.git_pushed and run.git_dump_skipped, run.error
        assert "left out the database" in run.error
    assert [p.rsplit("/", 1)[1] for p in pushed] == ["settings.json"]
