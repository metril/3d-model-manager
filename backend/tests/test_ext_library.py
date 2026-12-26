"""``/api/ext/v2/library``: scope, ownership, never overwriting, audit."""

from __future__ import annotations

import asyncio
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
import redis as redis_lib
from sqlalchemy import func, select, text

from app.config import get_settings
from app.main import create_app
from app.models import AuditLog, File, Model, Tag
from app.services import file_reaper, spool
from app.tasks import base as tasks_base
from app.tasks.ingest import store_to_backend

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

BASE = "/api/ext/v2/library"


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


def _h(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


async def _mint(session, *scopes, **body) -> str:
    r = await session.post(
        "/api/settings/api-keys",
        json={"label": "k", "scopes": list(scopes or ["library"]), **body},
    )
    assert r.status_code == 201, r.text
    return r.json()["key"]


@pytest.fixture
def make_key(make_user, login_as):
    """A fresh user's ``(user, library key headers)``."""

    async def _make(role="member", *scopes):
        user = await make_user(role)
        return user, _h(await _mint(await login_as(user), *scopes))

    return _make


async def _model(client, h, **body) -> dict:
    body.setdefault("name", "Panel")
    r = await client.post(f"{BASE}/models", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def _put(client, h, vid, path, content=b"data", **params):
    return await client.put(
        f"{BASE}/versions/{vid}/files",
        params={"path": path, **params},
        content=content,
        headers=h,
    )


async def _new_version(client, h, model_id, base, **body):
    return await client.post(
        f"{BASE}/models/{model_id}/versions", json={"base_version_id": base, **body}, headers=h
    )


async def _paths(client, h, vid) -> list[str]:
    r = await client.get(f"{BASE}/versions/{vid}", headers=h)
    return [f["path"] for f in r.json()["files"]]


# -- scope ----------------------------------------------------------------------


async def test_library_scope_combines_only_with_read(authenticated_client):
    for scopes in (["library", "upload"], ["library", "queue"], ["library", "read", "control"]):
        r = await authenticated_client.post(
            "/api/settings/api-keys", json={"label": "x", "scopes": scopes}
        )
        assert r.status_code == 422, scopes
    await _mint(authenticated_client, "library", "read")


async def test_scope_needs_library_write(viewer_client):
    r = await viewer_client.post(
        "/api/settings/api-keys", json={"label": "x", "scopes": ["library"]}
    )
    assert r.status_code == 403


def _operations(*, library: bool) -> list[tuple[str, str]]:
    out = []
    for path, ops in create_app().openapi()["paths"].items():
        if not path.startswith("/api/ext/v2/") or path == "/api/ext/v2/ping":
            continue
        if path.startswith(BASE + "/") is not library:
            continue
        url = path
        while "{" in url:
            start = url.index("{")
            url = url[:start] + "1" + url[url.index("}") + 1 :]
        out += [(method.upper(), url) for method in ops]
    return out


async def test_library_key_is_refused_everywhere_else(client, make_key):
    _, h = await make_key("admin")
    operations = _operations(library=False)
    assert len(operations) > 15
    for method, url in operations:
        r = await client.request(method, url, headers=h, json={})
        assert r.status_code == 403, (method, url, r.status_code, r.text)


@pytest.mark.parametrize("scope", ["read", "upload"])
async def test_other_keys_are_refused_on_every_library_route(client, make_key, scope):
    _, h = await make_key("admin", scope)
    operations = _operations(library=True)
    assert len(operations) >= 11
    for method, url in operations:
        r = await client.request(method, url, headers=h, json={})
        assert r.status_code == 403, (method, url, r.text)
        assert r.json()["code"] == "missing_scope"


async def test_bad_key_and_error_shape(client, make_key):
    r = await client.get(f"{BASE}/models", headers=_h("tdmm_nope"))
    assert r.status_code == 401 and r.json()["code"] == "unauthorized"
    _, h = await make_key()
    r = await client.get(f"{BASE}/models/999", headers=h)
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    r = await client.get(f"{BASE}/models?page_size=101", headers=h)
    assert r.status_code == 422 and r.json()["code"] == "invalid" and r.json()["detail"]


async def test_demoted_owner_loses_writes(client, db_session, make_key):
    user, h = await make_key()
    model = await _model(client, h)
    row = await db_session.get(type(user), user.id)
    row.role = "viewer"
    await db_session.commit()
    r = await client.patch(f"{BASE}/models/{model['id']}", json={"name": "x"}, headers=h)
    assert r.status_code == 403
    assert (await client.get(f"{BASE}/models/{model['id']}", headers=h)).status_code == 200


# -- ownership --------------------------------------------------------------------


async def test_only_the_creator_writes(client, db_session, make_key):
    _, mine = await make_key()
    _, admin = await make_key("admin")
    model = await _model(client, mine, tags=["own"])
    mid, vid = model["id"], model["current_version_id"]

    async def refused(h):
        for r in (
            await client.patch(f"{BASE}/models/{mid}", json={"name": "x"}, headers=h),
            await _new_version(client, h, mid, vid),
            await _put(client, h, vid, "a.txt"),
        ):
            assert r.status_code == 403 and r.json()["code"] == "not_owner", r.text

    # no admin bypass; reads stay open
    await refused(admin)
    r = await client.get(f"{BASE}/models/{mid}", headers=admin)
    assert r.status_code == 200 and r.json()["editable"] is False

    # a model without a creator is nobody's, even the admin's
    row = await db_session.get(Model, mid)
    row.created_by_user_id = None
    await db_session.commit()
    await refused(admin)
    await refused(mine)


async def test_trashed_model_is_gone(client, db_session, make_key):
    _, h = await make_key()
    model = await _model(client, h)
    mid, vid = model["id"], model["current_version_id"]
    file_id = (await _put(client, h, vid, "a.txt")).json()["file_id"]
    row = await db_session.get(Model, mid)
    row.deleted_at = datetime.now(UTC)
    await db_session.commit()
    for url in (f"models/{mid}", f"versions/{vid}", f"files/{file_id}/content"):
        assert (await client.get(f"{BASE}/{url}", headers=h)).status_code == 404
    assert (await _put(client, h, vid, "b.txt")).status_code == 404


async def test_ownership_is_rechecked_after_the_body(client, db_session, make_key, make_user):
    _, h = await make_key()
    model = await _model(client, h)
    other = await make_user()

    async def body():
        yield b"first"
        row = await db_session.get(Model, model["id"])
        row.created_by_user_id = other.id
        await db_session.commit()
        yield b"second"

    r = await _put(client, h, model["current_version_id"], "a.txt", body())
    assert r.status_code == 403 and r.json()["code"] == "not_owner"
    assert (await db_session.execute(select(File))).first() is None


# -- never overwrite --------------------------------------------------------------


async def test_path_aliases_and_clashes(client, make_key):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]
    nfc = unicodedata.normalize("NFC", "é.txt")
    for i, path in enumerate(("a", "dir/b.txt", nfc)):
        assert (await _put(client, h, vid, path, f"v{i}".encode())).status_code == 201

    clashes = ("a", "A", "a/b", "dir", "DIR/B.TXT", "Dir", unicodedata.normalize("NFD", nfc))
    for path in clashes:
        r = await _put(client, h, vid, path, b"new")
        assert r.status_code == 409 and r.json()["code"] == "path_exists", (path, r.text)
    bad = ("./a", "a//c", "c/", "/c", "../c", "c\\d", "_snapshots/x", "a.", "c ", "c\x00", "")
    for path in bad:
        r = await _put(client, h, vid, path, b"new")
        assert r.status_code == 422, (path, r.text)
    r = await _put(client, h, vid, "c.txt", b"new", replace="true")
    assert r.status_code == 422


async def test_stray_bytes_on_storage_are_not_overwritten(client, make_key, backend, db_session):
    _, h = await make_key()
    model = await _model(client, h)
    revision_dir = f"{model['slug']}/rev-001_initial"
    backend.write(f"{revision_dir}/stray.txt", [b"by hand"])
    r = await _put(client, h, model["current_version_id"], "stray.txt", b"new")
    assert r.status_code == 409 and r.json()["code"] == "path_exists"
    assert b"".join(backend.read(f"{revision_dir}/stray.txt")) == b"by hand"


async def test_upload_of_a_path_taken_while_streaming(client, make_key):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]

    async def body():
        yield b"slow"
        assert (await _put(client, h, vid, "A.txt", b"fast")).status_code == 201
        yield b"slow"

    r = await _put(client, h, vid, "a.txt", body())
    assert r.status_code == 409 and r.json()["code"] == "path_exists"
    assert await _paths(client, h, vid) == ["A.txt"]


@pytest.mark.parametrize("second", ["a.txt", "A.TXT"])
async def test_concurrent_uploads_to_one_path(client, make_key, monkeypatch, second):
    # The eager store job would block the event loop while the other request
    # holds the model lock.
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]
    results = await asyncio.gather(
        _put(client, h, vid, "a.txt", b"one"), _put(client, h, vid, second, b"two")
    )
    assert sorted(r.status_code for r in results) == [201, 409], [r.text for r in results]
    assert len(await _paths(client, h, vid)) == 1


async def test_upload_racing_a_new_version(client, make_key):
    _, h = await make_key()
    model = await _model(client, h)
    mid, vid = model["id"], model["current_version_id"]

    async def body():
        yield b"one"
        assert (await _new_version(client, h, mid, vid)).status_code == 201
        yield b"two"

    r = await _put(client, h, vid, "a.txt", body())
    assert r.status_code == 409 and r.json()["code"] == "not_current"
    assert await _paths(client, h, vid) == []


# -- versions ---------------------------------------------------------------------


async def test_replace_paths(client, make_key, backend):
    _, h = await make_key()
    model = await _model(client, h)
    mid, v1 = model["id"], model["current_version_id"]
    for path in ("keep.txt", "out.3mf"):
        assert (await _put(client, h, v1, path, path.encode())).status_code == 201

    r = await _new_version(client, h, mid, v1, replace_paths=["nope"])
    assert r.status_code == 422 and r.json()["code"] == "unknown_path"
    r = await _new_version(client, h, mid, v1, name="B", replace_paths=["out.3mf"])
    assert r.status_code == 201, r.text
    created = r.json()
    v2 = created["id"]
    assert created["awaiting_paths"] == ["out.3mf"] and created["is_current"] is True
    assert await _paths(client, h, v2) == ["keep.txt"]
    assert await _paths(client, h, v1) == ["keep.txt", "out.3mf"]

    assert (await _put(client, h, v2, "out.3mf", b"changed")).status_code == 201
    old = backend.read(f"{model['slug']}/rev-001_initial/out.3mf")
    assert b"".join(old) == b"out.3mf"

    r = await _new_version(client, h, mid, v1)
    assert r.status_code == 409 and r.json()["code"] == "not_current"
    r = await _put(client, h, v1, "late.txt")
    assert r.status_code == 409 and r.json()["code"] == "not_current"
    versions = (await client.get(f"{BASE}/models/{mid}/versions", headers=h)).json()
    assert [(v["number"], v["is_current"]) for v in versions] == [(1, False), (2, True)]


async def test_new_version_while_a_file_is_storing(client, make_key, monkeypatch):
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    _, h = await make_key()
    model = await _model(client, h)
    mid, v1 = model["id"], model["current_version_id"]
    file_id = (await _put(client, h, v1, "a.txt")).json()["file_id"]
    r = await _new_version(client, h, mid, v1)
    assert r.status_code == 409 and r.json()["code"] == "store_pending"
    assert r.headers["Retry-After"] == "2"
    r = await client.get(f"{BASE}/files/{file_id}/content", headers=h)
    assert r.status_code == 409 and r.json()["code"] == "processing"


# -- files and models ----------------------------------------------------------------


async def test_upload_read_and_download(client, make_key, corpus):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]
    content = corpus.box_stl.read_bytes()
    assert (await _put(client, h, vid, "box.stl", content)).status_code == 201
    # unknown extensions are accepted
    assert (await _put(client, h, vid, "cad/part.sc", b"source")).status_code == 201
    assert (await _put(client, h, vid, "empty.sc", b"")).status_code == 400

    version = (await client.get(f"{BASE}/versions/{vid}", headers=h)).json()
    assert version["editable"] is True
    stl, source = version["files"]
    assert stl["conversion"] == {"state": "ready", "parts": "single", "error": None}
    assert source["conversion"]["state"] == "none" and source["format"] == "other"
    assert source["design_source"] is None and source["size"] == 6
    r = await client.get(f"{BASE}/files/{stl['id']}/content", headers=h)
    assert r.status_code == 200 and r.content == content


async def test_duplicate_content(client, make_key):
    _, h = await make_key()
    first = (await _model(client, h))["current_version_id"]
    second = (await _model(client, h, name="Other"))["current_version_id"]
    assert (await _put(client, h, first, "a.txt", b"same")).status_code == 201
    r = await _put(client, h, second, "a.txt", b"same")
    assert r.status_code == 409 and r.json()["code"] == "duplicate" and r.json()["existing"]
    r = await _put(client, h, second, "a.txt", b"same", allow_duplicate="true")
    assert r.status_code == 201


async def test_create_patch_and_list(client, db_session, make_key):
    _, h = await make_key()
    _, other = await make_key()
    db_session.add(Tag(name="Shared", color="#ff0000"))
    await db_session.commit()
    theirs = await _model(client, other, name="Theirs", tags=["shared"], metadata={"a": "1"})
    mine = await _model(client, h, name="Mine", tags=["SHARED", "new"], metadata={"b": "2"})
    assert mine["tags"] == ["new", "Shared"] and mine["editable"] is True

    r = await client.patch(
        f"{BASE}/models/{mine['id']}",
        json={"name": "Renamed", "tags": ["only"], "metadata": {"c": "3"}},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == ["only"] and r.json()["metadata"] == {"c": "3"}
    # nothing of the other user's moved
    r = await client.get(f"{BASE}/models/{theirs['id']}", headers=other)
    assert r.json()["tags"] == ["Shared"] and r.json()["metadata"] == {"a": "1"}
    tags = (await client.get(f"{BASE}/tags", headers=h)).json()
    assert [t["name"] for t in tags] == ["new", "only", "Shared"]
    color = await db_session.scalar(select(Tag.color).where(Tag.name == "Shared"))
    assert color == "#ff0000"

    for field in ("is_archived", "favorite", "review_state", "cover_blob_hash", "print_tips"):
        r = await client.patch(f"{BASE}/models/{mine['id']}", json={field: True}, headers=h)
        assert r.status_code == 422, field
    for body in ({"name": None}, {"tags": None}, {"category_id": 999}):
        r = await client.patch(f"{BASE}/models/{mine['id']}", json=body, headers=h)
        assert r.status_code == 422, body

    page = (await client.get(f"{BASE}/models?mine=true", headers=h)).json()
    assert page["total"] == 1 and page["items"][0]["name"] == "Renamed"
    page = (await client.get(f"{BASE}/models?page_size=1&page=2", headers=h)).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    page = (await client.get(f"{BASE}/models?q=thei&tag=shared", headers=h)).json()
    assert [m["id"] for m in page["items"]] == [theirs["id"]]
    assert (await client.get(f"{BASE}/categories", headers=h)).json() == []


# -- audit and rate limit ---------------------------------------------------------------


async def test_audit_rows(client, db_session, make_key):
    _, h = await make_key()
    _, other = await make_key()
    model = await _model(client, h)
    await client.get(f"{BASE}/models", headers=h)
    r = await client.patch(f"{BASE}/models/{model['id']}", json={"name": "x"}, headers=other)
    assert r.status_code == 403
    # a failed call is not recorded as an accepted one
    r = await client.patch(f"{BASE}/models/{model['id']}", json={"favorite": True}, headers=h)
    assert r.status_code == 422
    r = await client.patch(f"{BASE}/models/999", json={"name": "x"}, headers=h)
    assert r.status_code == 404

    rows = (
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action.like("api_key:%")).order_by(AuditLog.id)
        )
    ).all()
    assert [(r.action, r.payload["model_id"]) for r in rows] == [
        ("api_key:post", model["id"]),
        ("api_key:denied", model["id"]),
    ]
    assert rows[1].payload["reason"] and rows[1].payload["key_label"] == "k"


async def test_rate_limit(client, make_user, login_as):
    session = await login_as(await make_user())
    h = _h(await _mint(session, rate_limit_per_min=1))
    assert (await client.get(f"{BASE}/tags", headers=h)).status_code == 200
    r = await client.get(f"{BASE}/tags", headers=h)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert r.headers["Retry-After"]


# -- version copies survive the reaper --------------------------------------------


def _reap() -> int:
    with tasks_base.sync_session() as s:
        return file_reaper.reap_unverified_files_sync(s, get_settings())


async def _age(db) -> None:
    then = datetime.now(UTC) - timedelta(hours=2)
    await db.execute(text("update files set created_at = :t"), {"t": then})
    await db.execute(text("update jobs set created_at = :t"), {"t": then})
    await db.commit()


@pytest.mark.parametrize("route", ["session", "library"])
async def test_version_copies_are_not_reaped(
    client, authenticated_client, db_session, backend, admin_user, route
):
    h = _h(await _mint(authenticated_client))
    model = await _model(client, h)
    mid, v1 = model["id"], model["current_version_id"]
    assert (await _put(client, h, v1, "keep.txt", b"k")).status_code == 201
    if route == "session":
        r = await authenticated_client.post(f"/api/models/{mid}/revisions", json={})
    else:
        r = await _new_version(client, h, mid, v1)
    assert r.status_code == 201, r.text
    v2 = r.json()["id"]
    await _age(db_session)
    assert _reap() == 0
    assert await _paths(client, h, v1) == await _paths(client, h, v2) == ["keep.txt"]
    assert len([e for e in backend.walk(model["slug"]) if e.key.endswith("keep.txt")]) == 2


async def test_reaper_repairs_copies_left_unverified(client, make_key, db_session):
    _, h = await make_key()
    model = await _model(client, h)
    v1 = model["current_version_id"]
    await _put(client, h, v1, "keep.txt", b"k")
    await _new_version(client, h, model["id"], v1)
    # the state existing installs are in
    await db_session.execute(
        text(
            "update files set verified_at = null where id not in "
            "(select subject_id from jobs where subject_type = 'file')"
        )
    )
    await db_session.commit()
    await _age(db_session)
    assert _reap() == 0
    db_session.expire_all()
    assert all(f.verified_at for f in (await db_session.scalars(select(File))).all())


# -- upload lifetime ----------------------------------------------------------------


async def test_no_connection_is_held_while_streaming(client, make_key, db_session):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]

    async def body():
        yield b"a"
        idle = await db_session.scalar(
            text(
                "select count(*) from pg_stat_activity where state = 'idle in transaction' "
                "and datname = current_database() and pid <> pg_backend_pid()"
            )
        )
        await db_session.commit()
        assert idle == 0
        yield b"b"

    assert (await _put(client, h, vid, "a.txt", body())).status_code == 201


async def test_stalled_body_times_out(client, make_key, monkeypatch):
    monkeypatch.setattr(spool, "STALL_TIMEOUT_S", 0.1)
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]

    async def body():
        yield b"a"
        await asyncio.sleep(5)

    r = await _put(client, h, vid, "a.txt", body())
    assert r.status_code == 408 and r.json()["code"] == "timeout"
    assert await _paths(client, h, vid) == []


@pytest.mark.parametrize(
    "change,expected",
    [
        ("delete from api_tokens", 401),
        ("update api_tokens set expires_at = now() - interval '1 minute'", 401),
        ("update users set is_active = false", 401),
        ("update users set role = 'viewer'", 403),
    ],
)
async def test_rights_lost_mid_upload(client, make_key, db_session, change, expected):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]

    async def body():
        yield b"a"
        await db_session.execute(text(change))
        await db_session.commit()
        yield b"b"

    r = await _put(client, h, vid, "a.txt", body())
    assert r.status_code == expected, r.text
    assert (await db_session.execute(select(File))).first() is None


# -- storage collisions ---------------------------------------------------------------


async def test_reserved_names(client, make_key):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]
    for path in ("a.replaced-abc", "d.replaced-x/a", ".tdmm-tmp-x", "d/.TDMM-pub", "a:b"):
        r = await _put(client, h, vid, path)
        assert r.status_code == 422, (path, r.text)


async def test_stray_folders_are_skipped(client, make_key, backend):
    backend.write("panel/.3dmm.json", [b"foreign"])
    _, h = await make_key()
    model = await _model(client, h)
    assert model["slug"] == "panel-2"
    assert b"".join(backend.read("panel/.3dmm.json")) == b"foreign"

    v1 = model["current_version_id"]
    await _put(client, h, v1, "keep.txt", b"k")
    backend.write("panel-2/rev-002_rev/keep.txt", [b"by hand"])
    r = await _new_version(client, h, model["id"], v1)
    assert r.status_code == 201, r.text
    assert b"".join(backend.read("panel-2/rev-002_rev/keep.txt")) == b"by hand"
    assert b"".join(backend.read("panel-2/rev-002_rev-2/keep.txt")) == b"k"


# -- small ------------------------------------------------------------------------------


async def test_refused_duplicate_is_not_audited_as_success(client, db_session, make_key):
    _, h = await make_key()
    first = (await _model(client, h))["current_version_id"]
    second = (await _model(client, h, name="B"))["current_version_id"]
    await _put(client, h, first, "a.txt", b"same")
    before = await db_session.scalar(select(func.count(AuditLog.id)))
    assert (await _put(client, h, second, "a.txt", b"same")).status_code == 409
    assert await db_session.scalar(select(func.count(AuditLog.id))) == before


async def test_new_version_after_a_failed_store(client, make_key, monkeypatch, db_session):
    monkeypatch.setattr(store_to_backend, "apply_async", lambda *a, **k: None)
    _, h = await make_key()
    model = await _model(client, h)
    mid, v1 = model["id"], model["current_version_id"]
    await _put(client, h, v1, "a.txt", b"x")
    await db_session.execute(text("update jobs set state = 'failed'"))
    await db_session.commit()
    r = await _new_version(client, h, mid, v1)
    assert r.status_code == 409 and r.json()["code"] == "store_failed", r.text
    assert (await _new_version(client, h, mid, v1, replace_paths=["a.txt"])).status_code == 201


async def test_oversized_ids(client, make_key):
    _, h = await make_key()
    huge = 10**20
    for url, expected in (
        (f"models/{huge}", 404),
        (f"models/{huge}/versions", 404),
        (f"versions/{huge}", 404),
        (f"files/{huge}/content", 404),
        (f"models?category_id={huge}", 422),
        ("models?q=%00", 422),
    ):
        assert (await client.get(f"{BASE}/{url}", headers=h)).status_code == expected, url
    r = await client.post(f"{BASE}/models", json={"name": "x", "category_id": huge}, headers=h)
    assert r.status_code == 422


async def test_conversion_error_has_no_server_paths(client, make_key, db_session):
    _, h = await make_key()
    vid = (await _model(client, h))["current_version_id"]
    await _put(client, h, vid, "bad.stl", b"garbage" * 20)
    await db_session.execute(
        text(
            "update derivatives set status = 'failed', "
            "error = 'cannot read /tmp/tdmm-pipe-x/in.stl: bad' where kind = 'glb'"
        )
    )
    await db_session.commit()
    version = (await client.get(f"{BASE}/versions/{vid}", headers=h)).json()
    assert version["files"][0]["conversion"]["error"] == "cannot read in.stl: bad"
