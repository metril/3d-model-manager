"""Ownership, path safety, replace/delete safety and listing rules of the library."""

from __future__ import annotations

import io
import shutil
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest
import trimesh
from PIL import ImageChops
from sqlalchemy import select, text

from app.config import get_settings
from app.models import Derivative, File, FileLocation
from app.models.enums import DerivativeKind, DerivativeStatus
from app.services import api_tokens, derivatives, layout, storage_backends
from app.services import jobs as jobs_service
from app.storage.config import LocalConfig
from app.storage.local import LocalStorageBackend
from app.tasks.importing import redownload_model
from tests import corpus
from tests.test_redownload import _add_stored_file, _seed_redownload_job, _seed_source_model

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def _model(client: httpx.AsyncClient, name: str = "Widget") -> dict:
    r = await client.post("/api/models", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def _upload(client, model: dict, rel_path: str, content: bytes, **params):
    return await client.put(
        "/api/uploads",
        params={
            "model_id": model["id"],
            "revision_id": model["current_revision"]["id"],
            "rel_path": rel_path,
            "allow_duplicate": True,
            **params,
        },
        content=content,
    )


async def _files(db_session, model: dict) -> dict[str, File]:
    rows = await db_session.scalars(
        select(File)
        .where(File.revision_id == model["current_revision"]["id"])
        .execution_options(populate_existing=True)
    )
    return {f.rel_path: f for f in rows}


def _stored(library_root: Path, file: File) -> bytes:
    return (library_root / file.storage_path).read_bytes()


# -- slicer intake ----------------------------------------------------------


async def test_member_slicer_token_cannot_write_into_another_users_model(
    client, admin_user, authenticated_client, member, db_session, library_root
) -> None:
    theirs = await _model(authenticated_client, "Benchy")
    assert (await _upload(authenticated_client, theirs, "Benchy.stl", b"theirs")).status_code == 201
    token, _ = await api_tokens.mint(db_session, user_id=member.id, label="slicer")

    r = await client.post(
        "/api/slicer/intake",
        params={"filename": "Benchy.stl"},
        content=b"mine",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 201, r.text
    assert r.json()["model_id"] != theirs["id"]
    assert r.json()["action"] == "created"
    assert _stored(library_root, (await _files(db_session, theirs))["Benchy.stl"]) == b"theirs"


# -- paths ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel_path", "status"),
    [
        ("./part.stl", 400),
        ("a//part.stl", 400),
        ("_snapshots/cover.png", 400),
        ("x\x00.stl", 422),
        ("x" * 260 + ".stl", 422),
        ("é" * 130 + ".stl", 422),
    ],
)
async def test_upload_rejects_unsafe_paths(authenticated_client, rel_path, status) -> None:
    model = await _model(authenticated_client)
    r = await _upload(authenticated_client, model, rel_path, b"x")
    assert r.status_code == status, r.text


async def test_case_only_twin_is_refused_but_replace_works(authenticated_client) -> None:
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "Part.stl", b"1")).status_code == 201
    for replace in (False, True):
        r = await _upload(authenticated_client, model, "part.stl", b"2", replace=replace)
        assert r.status_code == 409, r.text
    r = await _upload(authenticated_client, model, "Part.stl", b"3", replace=True)
    assert r.status_code == 201, r.text


async def test_deleting_an_alias_row_keeps_the_original_bytes(
    authenticated_client, db_session, library_root
) -> None:
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "a.stl", b"keep")).status_code == 201
    original = (await _files(db_session, model))["a.stl"]
    alias = File(
        revision_id=original.revision_id,
        blob_hash=original.blob_hash,
        rel_path="./a.stl",
        storage_path=original.storage_path.replace("a.stl", "./a.stl"),
        backend_id=original.backend_id,
        verified_at=original.verified_at,
    )
    db_session.add(alias)
    await db_session.commit()

    assert (await authenticated_client.delete(f"/api/files/{alias.id}")).status_code == 204
    assert _stored(library_root, original) == b"keep"


async def test_never_stored_long_name_does_not_block_delete_or_new_revision(
    authenticated_client, db_session
) -> None:
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "a.stl", b"1")).status_code == 201
    good = (await _files(db_session, model))["a.stl"]
    name = "x" * 300 + ".stl"
    bad = File(
        revision_id=good.revision_id,
        blob_hash=good.blob_hash,
        rel_path=name,
        storage_path=good.storage_path.replace("a.stl", name),
        verified_at=None,
    )
    db_session.add(bad)
    await db_session.commit()

    r = await authenticated_client.post(f"/api/models/{model['id']}/revisions", json={})
    assert r.status_code == 201, r.text
    assert [f["rel_path"] for f in r.json()["files"]] == ["a.stl"]
    await db_session.execute(
        text("update models set current_revision_id = :r where id = :m"),
        {"r": good.revision_id, "m": model["id"]},
    )
    await db_session.commit()
    assert (await authenticated_client.delete(f"/api/files/{bad.id}")).status_code == 204


async def test_delete_removes_replicas(
    authenticated_client, db_session, library_root, tmp_path
) -> None:
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "a.stl", b"1")).status_code == 201
    file = (await _files(db_session, model))["a.stl"]
    settings = get_settings()
    root = tmp_path / "replica"
    row = await storage_backends.create_backend(
        db_session, settings, "replica", LocalConfig(root=str(root)), is_default=False
    )
    replica = LocalStorageBackend(root)
    db_session.add(FileLocation(file_id=file.id, backend_id=row.id))
    await db_session.commit()
    replica.write(file.storage_path, [b"1"])

    assert (await authenticated_client.delete(f"/api/files/{file.id}")).status_code == 204
    assert not replica.exists(file.storage_path)
    assert not (library_root / file.storage_path).exists()


# -- names and patches ------------------------------------------------------


async def test_long_model_name_is_422_and_long_titles_still_get_a_folder(
    authenticated_client,
) -> None:
    r = await authenticated_client.post("/api/models", json={"name": "n" * 300})
    assert r.status_code == 422, r.text
    model = await _model(authenticated_client, "模" * 255)
    assert len(model["slug"]) <= 100


@pytest.mark.parametrize(
    "body", [{"name": None}, {"favorite": None}, {"is_archived": None}, {"name": "a\x00b"}]
)
async def test_patch_with_null_or_nul_is_422_and_leaves_the_sidecar(
    authenticated_client, library_root, body
) -> None:
    model = await _model(authenticated_client)
    sidecar = library_root / layout.sidecar_key(model["slug"])
    before = sidecar.read_bytes()
    r = await authenticated_client.patch(f"/api/models/{model['slug']}", json=body)
    assert r.status_code == 422, r.text
    assert sidecar.read_bytes() == before


async def test_name_sort_ignores_case_across_pages(authenticated_client) -> None:
    for name in ("banana", "Cherry", "apple", "Apple"):
        await _model(authenticated_client, name)
    names, cursor = [], None
    while True:
        params = {"sort": "name", "limit": 1, **({"cursor": cursor} if cursor else {})}
        page = (await authenticated_client.get("/api/models", params=params)).json()
        names += [m["name"] for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert names == ["apple", "Apple", "banana", "Cherry"]


# -- owner checks -----------------------------------------------------------


async def test_member_cannot_tag_cover_or_redownload_another_users_model(
    authenticated_client, member_client
) -> None:
    m = await _model(authenticated_client)
    r = await authenticated_client.post(f"/api/models/{m['id']}/tags", json={"name": "keep"})
    assert r.status_code == 201, r.text
    for response in (
        await member_client.post(f"/api/models/{m['id']}/tags", json={"name": "mine"}),
        await member_client.delete(f"/api/models/{m['id']}/tags/keep"),
        await member_client.post(f"/api/models/{m['slug']}/cover", content=b"\x89PNG\r\n\x1a\n"),
        await member_client.post(f"/api/models/{m['slug']}/redownload", json={"mode": "revision"}),
    ):
        assert response.status_code == 403, response.text


# -- cover snapshot ---------------------------------------------------------


async def test_cover_snapshot_is_not_counted_as_a_file(authenticated_client) -> None:
    png = _png()
    one, two = await _model(authenticated_client, "One"), await _model(authenticated_client, "Two")
    for m in (one, two):
        r = await authenticated_client.post(f"/api/models/{m['slug']}/cover", content=png)
        assert r.status_code == 200, r.text
    r = await _upload(authenticated_client, one, "a.stl", corpus.box_stl())
    assert r.status_code == 201, r.text

    items = (await authenticated_client.get("/api/models")).json()["items"]
    counts = {m["name"]: (m["file_count"], m["formats"]) for m in items}
    assert counts == {"One": (1, ["stl"]), "Two": (0, [])}
    filtered = await authenticated_client.get("/api/models", params={"format": "png"})
    assert filtered.json()["items"] == []
    revs = (await authenticated_client.get(f"/api/models/{two['id']}/revisions")).json()
    assert revs[0]["file_count"] == 0
    assert (await authenticated_client.get("/api/reports/duplicates")).json()["groups"] == []
    for m in (one, two):
        await authenticated_client.delete(f"/api/models/{m['slug']}")
    trash = (await authenticated_client.get("/api/trash")).json()
    assert {i["name"]: i["file_count"] for i in trash["items"]} == {"One": 1, "Two": 0}


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


# -- storage tree and zip ---------------------------------------------------


async def test_storage_tree_hides_trash_and_uses_the_real_slug(
    authenticated_client, db_session
) -> None:
    model = await _model(authenticated_client, "Adopted")
    assert (await _upload(authenticated_client, model, "a.stl", b"1")).status_code == 201
    # As the scanner leaves it: the folder's name is not the model's slug.
    await db_session.execute(
        text("update files set storage_path = replace(storage_path, 'adopted/', 'My Folder/')")
    )
    await db_session.commit()

    tree = (
        await authenticated_client.get(
            "/api/storage/tree", params={"path": "My Folder/rev-001_initial"}
        )
    ).json()
    assert tree["files"][0]["model_slug"] == "adopted"
    assert tree["model"]["slug"] == "adopted"

    await authenticated_client.delete("/api/models/adopted")
    root = (await authenticated_client.get("/api/storage/tree")).json()
    assert root["dirs"] == [] and root["files"] == []


async def test_zip_lists_files_missing_from_storage(
    authenticated_client, db_session, library_root
) -> None:
    model = await _model(authenticated_client)
    for name in ("a.stl", "b.stl"):
        assert (await _upload(authenticated_client, model, name, name.encode())).status_code == 201
    (library_root / (await _files(db_session, model))["a.stl"].storage_path).unlink()

    r = await authenticated_client.get(f"/api/models/{model['slug']}/zip")
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert zf.read(f"{model['slug']}/b.stl") == b"b.stl"
    assert "a.stl" in zf.read(f"{model['slug']}/MISSING-FILES.txt").decode()


def test_zip_does_not_call_an_unanswered_file_missing() -> None:
    import errno

    from app.services.zip_export import _stored

    class Backend:
        def __init__(self, code: int) -> None:
            self.code = code

        def exists(self, key: str) -> bool:
            raise OSError(self.code, "failed")

    assert _stored(Backend(errno.ENAMETOOLONG), "a.stl") is False
    with pytest.raises(OSError):
        _stored(Backend(errno.EHOSTUNREACH), "a.stl")


# -- derivatives ------------------------------------------------------------


async def test_missing_thumbnail_file_is_rebuilt_on_request(
    authenticated_client, db_session
) -> None:
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "a.png", _png())).status_code == 201
    blob_hash = (await _files(db_session, model))["a.png"].blob_hash
    url = f"/api/blobs/{blob_hash}/thumb"
    assert (await authenticated_client.get(url)).status_code == 200

    shutil.rmtree(Path(get_settings().data_dir) / "derivatives")
    assert (await authenticated_client.get(url)).status_code == 404
    assert (await authenticated_client.get(url)).status_code == 200
    rows = await db_session.scalars(
        select(Derivative.status)
        .where(Derivative.blob_hash == blob_hash, Derivative.kind == DerivativeKind.THUMB_256)
        .execution_options(populate_existing=True)
    )
    assert list(rows) == [DerivativeStatus.OK]
    assert derivatives.derivative_path(get_settings(), blob_hash, DerivativeKind.THUMB_256).exists()


# -- re-download in place ---------------------------------------------------


async def test_redownload_replace_keeps_user_files(db_session, backend, fake_import) -> None:
    fake_import.files = {"part.stl": corpus.box_stl()}
    model, revision, old = await _seed_source_model(db_session, backend)
    mine = await _add_stored_file(
        db_session, backend, model=model, revision=revision, rel_path="mine.png", content=b"mine"
    )
    job_id = await _seed_redownload_job(db_session, model.id)

    redownload_model(job_id, model.id, "replace")

    job = await jobs_service.get_job_or_404(db_session, uuid.UUID(job_id))
    await db_session.refresh(job)
    assert job.state == "done", job.error
    names = await db_session.scalars(select(File.rel_path).where(File.revision_id == revision.id))
    assert sorted(names) == ["mine.png", "part.stl"]
    assert b"".join(backend.read(mine.storage_path)) == b"mine"
    assert b"".join(backend.read(old.storage_path)) == corpus.box_stl()


async def test_redownload_replace_failed_store_keeps_old_files(
    db_session, backend, fake_import, monkeypatch
) -> None:
    fake_import.files = {"part.stl": corpus.box_stl()}
    model, revision, old = await _seed_source_model(db_session, backend)
    old_id, key = old.id, old.storage_path
    job_id = await _seed_redownload_job(db_session, model.id)

    def _fail(self, key, chunks):
        raise OSError("disk full")

    monkeypatch.setattr(LocalStorageBackend, "write", _fail)
    redownload_model(job_id, model.id, "replace")

    job = await jobs_service.get_job_or_404(db_session, uuid.UUID(job_id))
    await db_session.refresh(job)
    assert job.state == "failed"
    rows = (
        await db_session.execute(
            select(File.id, File.rel_path).where(File.revision_id == revision.id)
        )
    ).all()
    assert rows == [(old_id, "part.stl")]
    assert b"".join(backend.read(key)) == b"old-bytes"


# -- imported names ---------------------------------------------------------


def test_imported_names_are_made_storable() -> None:
    from app.services.library import _importable_rel_path

    assert _importable_rel_path("./a//b.stl", []) == "a/b.stl"
    assert _importable_rel_path("_snapshots/cover.png", []) == "snapshots/cover.png"
    assert _importable_rel_path("part.stl", ["Part.stl"]) == "part (2).stl"
    long = _importable_rel_path("é" * 200 + ".gcode.3mf", [])
    assert long.endswith(".gcode.3mf") and len(long.encode()) <= 255


async def test_flat_part_thumbnail_is_not_edge_on(authenticated_client, db_session) -> None:
    from PIL import Image

    stl = trimesh.creation.box((100, 60, 2)).export(file_type="stl")
    model = await _model(authenticated_client)
    assert (await _upload(authenticated_client, model, "plate.stl", stl)).status_code == 201
    blob_hash = (await _files(db_session, model))["plate.stl"].blob_hash
    r = await authenticated_client.get(f"/api/blobs/{blob_hash}/thumb", params={"size": 1024})
    assert r.status_code == 200, r.text
    image = Image.open(io.BytesIO(r.content)).convert("RGB")
    flat = Image.new("RGB", image.size, image.getpixel((0, 0)))
    left, top, right, bottom = ImageChops.difference(image, flat).getbbox()
    assert bottom - top > image.height / 4
