"""Storing never replaces bytes a row did not put there."""

from __future__ import annotations

import random
import uuid
from pathlib import Path

import pytest
from blake3 import blake3
from sqlalchemy import select

from app.config import get_settings
from app.importers.download import StagedFile
from app.models import File, Model, Revision
from app.models.library import BlobFormat, BlobKind
from app.services import library, spool
from app.services import storage_backends as sb
from app.storage import local
from app.tasks import base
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
