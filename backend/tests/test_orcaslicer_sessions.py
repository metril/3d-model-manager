"""OrcaSlicer sessions API + exchange ingest/sweeper (launcher mocked with respx)."""

from __future__ import annotations

import io
import json
import os
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import redis as redis_lib
import respx
from pydantic import SecretStr
from sqlalchemy import select

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import File, Model, Revision
from app.models.enums import PrinterKind
from app.models.printing import Printer
from app.printers.base import state_key
from app.services import orcaslicer_sessions as ss
from app.services import server_config as sc
from app.services.storage_backends import resolve_backend_for_file
from app.tasks.orcaslicer_exchange import scan_orcaslicer_exchange

LAUNCHER = "http://launcher.test:3010"
pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


@pytest.fixture
def exchange(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "exchange"
    root.mkdir()
    monkeypatch.setenv("ORCASLICER_EXCHANGE_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def rds(redis_url: str) -> Iterator[redis_lib.Redis]:
    c = redis_lib.Redis.from_url(redis_url)
    yield c
    c.close()


async def _model(db, seed_file, slug: str, rel_path: str = "part.stl"):
    model = Model(slug=slug, name=slug)
    db.add(model)
    await db.flush()
    rev = Revision(model_id=model.id, number=1, dir_name="rev-001_init")
    db.add(rev)
    await db.commit()
    await db.refresh(rev)
    f = await seed_file(model, rev, rel_path, b"solid x\nendsolid x\n")
    return model, rev, f


async def _enable() -> None:
    async with get_sessionmaker()() as db:
        cfg = await sc.get_server_config(db)
        await sc.set_server_config(
            db,
            cfg.model_copy(
                update={
                    "orcaslicer_enabled": True,
                    "orcaslicer_launcher_url": LAUNCHER,
                    "orcaslicer_launcher_token": SecretStr("tok"),
                }
            ),
        )


def _plant(rds, token: str, model: Model, rev: Revision, file: File) -> None:
    rec = {
        "model_id": model.id,
        "model_slug": model.slug,
        "revision_id": rev.id,
        "files": [{"id": file.id, "name": file.rel_path, "source_hash": file.blob_hash}],
        "user_id": 1,
        "created_at": datetime.now(UTC).isoformat(),
    }
    rds.set(ss.session_key(token), json.dumps(rec), ex=3600)


def _drop(path: Path, data: bytes = b"returned", age: float = 3600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    old = time.time() - age
    os.utime(path, (old, old))
    return path


@respx.mock
async def test_create_session(authenticated_client, db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-create")
    await _enable()
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["iframe_path"] == "/slicer/" and body["replaced_session"] is False
    assert body["files"] == [{"id": f.id, "name": "part.stl"}]
    token = body["token"]
    assert (exchange / token / "in" / "part.stl").read_bytes() == b"solid x\nendsolid x\n"
    assert route.calls.last.request.headers["X-Launcher-Token"] == "tok"
    assert json.loads(route.calls.last.request.content) == {
        "paths": [f"/exchange/{token}/in/part.stl"],
        "printer_id": None,
    }
    assert rds.get(ss.ACTIVE_KEY).decode() == token
    assert json.loads(rds.get(ss.session_key(token)))["files"] == [
        {"id": f.id, "name": "part.stl", "source_hash": f.blob_hash, "copy_hash": f.blob_hash}
    ]
    assert 0 < rds.ttl(ss.session_key(token)) <= ss.SESSION_TTL_S

    r2 = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r2.status_code == 201 and r2.json()["replaced_session"] is True
    assert rds.get(ss.ACTIVE_KEY).decode() == r2.json()["token"]


async def test_create_rejects(authenticated_client, db_session, seed_file, exchange) -> None:
    model, _, f = await _model(db_session, seed_file, "st-rej")
    url = f"/api/models/{model.slug}/files/{f.id}/orcaslicer"
    r = await authenticated_client.post(url)  # disabled by default
    assert r.status_code == 409 and r.json()["detail"]["code"] == "orcaslicer_disabled"
    assert (
        await authenticated_client.post(f"/api/models/{model.slug}/files/999999/orcaslicer")
    ).status_code == 404
    _, _, g = await _model(db_session, seed_file, "st-gc", "a.gcode")
    await _enable()
    assert (
        await authenticated_client.post(f"/api/models/st-gc/files/{g.id}/orcaslicer")
    ).status_code == 400


@respx.mock
async def test_launcher_down_leaves_no_state(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, _, f = await _model(db_session, seed_file, "st-down")
    await _enable()
    respx.post(f"{LAUNCHER}/open").mock(side_effect=httpx.ConnectError("nope"))
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r.status_code == 502 and r.json()["detail"]["code"] == "launcher_unreachable"
    assert rds.get(ss.ACTIVE_KEY) is None
    assert rds.keys("tdmm:orcaslicer:session:*") == []
    # only the provision dir (written on every open) may remain
    assert [p.name for p in exchange.iterdir()] == [".provision"]


@respx.mock
async def test_get_and_delete_session(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    assert (await authenticated_client.get("/api/orcaslicer/session")).status_code == 204
    model, rev, f = await _model(db_session, seed_file, "st-get")
    await _enable()
    respx.post(f"{LAUNCHER}/open").respond(202, json={})
    respx.get(f"{LAUNCHER}/health").respond(200, json={"ok": True, "orcaslicer_running": True})
    stop = respx.post(f"{LAUNCHER}/stop").respond(200, json={"ok": True})
    token = (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    ).json()["token"]

    r = await authenticated_client.get("/api/orcaslicer/session")
    assert r.status_code == 200
    b = r.json()
    assert b["token"] == token and b["model_slug"] == model.slug and b["model_id"] == model.id
    assert b["revision_id"] == rev.id and b["files"] == [{"id": f.id, "name": "part.stl"}]
    assert b["orcaslicer_running"] is True and b["created_at"] < b["expires_at"]

    assert (await authenticated_client.delete("/api/orcaslicer/session")).status_code == 204
    assert stop.called and stop.calls.last.request.headers["X-Launcher-Token"] == "tok"
    assert rds.get(ss.ACTIVE_KEY) is None
    assert rds.get(ss.session_key(token)) is not None  # kept so a late save still lands
    assert (exchange / token / "in" / "part.stl").exists()  # left for the sweeper
    assert (await authenticated_client.get("/api/orcaslicer/session")).status_code == 204


async def test_scan_attaches_returned_file(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-scan")
    await _enable()
    _plant(rds, "tokAxxxxxxxxxxxxxxxxxx", model, rev, f)
    pubsub = rds.pubsub()
    pubsub.subscribe("tdmm:events")
    out = _drop(exchange / "tokAxxxxxxxxxxxxxxxxxx" / "result.3mf", b"3mf-bytes-1")
    _drop(
        exchange / "tokAxxxxxxxxxxxxxxxxxx" / "in" / "part.stl", b"solid x\nendsolid x\n"
    )  # input copy is never scanned
    _drop(exchange / "tokAxxxxxxxxxxxxxxxxxx" / "fresh.3mf", age=0)  # unstable
    _drop(exchange / "tokAxxxxxxxxxxxxxxxxxx" / "x.3mf.tmp")  # temp name

    scan_orcaslicer_exchange()

    assert (
        not out.exists()
        and (exchange / "tokAxxxxxxxxxxxxxxxxxx" / ".imported" / "result.3mf").exists()
    )
    assert (exchange / "tokAxxxxxxxxxxxxxxxxxx" / "fresh.3mf").exists() and (
        exchange / "tokAxxxxxxxxxxxxxxxxxx" / "x.3mf.tmp"
    ).exists()
    assert (exchange / "tokAxxxxxxxxxxxxxxxxxx" / "in" / "part.stl").exists()
    names = set(
        (
            await db_session.execute(select(File.rel_path).where(File.revision_id == rev.id))
        ).scalars()
    )
    assert names == {"part.stl", "result.3mf"}
    new = (await db_session.execute(select(File).where(File.rel_path == "result.3mf"))).scalar_one()
    events = []
    while (m := pubsub.get_message(timeout=1)) is not None:
        if m["type"] == "message":
            events.append(json.loads(m["data"]))
    ev = [e for e in events if e["type"] == "orcaslicer.file_returned"]
    assert ev == [
        {
            "type": "orcaslicer.file_returned",
            "model_slug": model.slug,
            "model_id": model.id,
            "file_id": new.id,
            "name": "result.3mf",
            "sliced": False,
        }
    ]


async def test_scan_sliced_and_duplicate(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-dup")
    await _enable()
    _plant(rds, "tokBxxxxxxxxxxxxxxxxxx", model, rev, f)
    _drop(exchange / "tokBxxxxxxxxxxxxxxxxxx" / "plate.gcode.3mf", b"sliced-bytes")
    _drop(
        exchange / "tokBxxxxxxxxxxxxxxxxxx" / "same.stl", b"solid x\nendsolid x\n"
    )  # == seeded blob

    scan_orcaslicer_exchange()

    imported = exchange / "tokBxxxxxxxxxxxxxxxxxx" / ".imported"
    assert (imported / "plate.gcode.3mf").exists() and (imported / "same.stl").exists()
    rows = (
        await db_session.execute(select(File.rel_path).where(File.revision_id == rev.id))
    ).scalars()
    assert set(rows) == {"part.stl", "plate.gcode.3mf"}


async def test_scan_renames_on_name_clash(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-clash")
    await _enable()
    _plant(rds, "tokCxxxxxxxxxxxxxxxxxx", model, rev, f)
    _drop(exchange / "tokCxxxxxxxxxxxxxxxxxx" / "part.stl", b"solid y\nendsolid y\n")

    scan_orcaslicer_exchange()

    rows = (
        await db_session.execute(select(File.rel_path).where(File.revision_id == rev.id))
    ).scalars()
    assert set(rows) == {"part.stl", "part (orcaslicer).stl"}


async def test_scan_unknown_token_and_unsupported(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-fail")
    await _enable()
    _plant(rds, "tokDxxxxxxxxxxxxxxxxxx", model, rev, f)
    _drop(exchange / ("g" * 22) / "a.3mf")
    _drop(exchange / "tokDxxxxxxxxxxxxxxxxxx" / "notes.txt")

    scan_orcaslicer_exchange()

    assert (exchange / ("g" * 22) / ".failed" / "a.3mf").exists()
    assert (exchange / "tokDxxxxxxxxxxxxxxxxxx" / ".failed" / "notes.txt").exists()


async def test_scan_noop_when_disabled(db_session, exchange) -> None:
    out = _drop(exchange / "tokExxxxxxxxxxxxxxxxxx" / "a.3mf")
    scan_orcaslicer_exchange()
    assert out.exists()


async def test_sweeper_removes_expired_dirs(db_session, exchange) -> None:
    await _enable()
    old, new = exchange / ("o" * 22), exchange / ("n" * 22)
    _drop(old / "in" / "a.stl")
    _drop(new / "in" / "a.stl")
    past = time.time() - ss.SESSION_TTL_S - 60
    os.utime(old, (past, past))

    scan_orcaslicer_exchange()

    assert not old.exists() and new.exists()


def _tok(c: str) -> str:
    return c * 22


async def test_sweeper_ignores_non_token_dirs(db_session, exchange) -> None:
    await _enable()
    past = time.time() - ss.SESSION_TTL_S - 60
    keep = [exchange / "important", exchange / "short", exchange / ("a" * 30), exchange / ".hidden"]
    for d in keep:
        _drop(d / "f.txt")
        os.utime(d, (past, past))
    scan_orcaslicer_exchange()
    assert all(d.exists() for d in keep)


async def test_input_save_is_ingested_once_and_kept(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-save")
    await _enable()
    tok = _tok("s")
    _plant(rds, tok, model, rev, f)
    inp = exchange / tok / "in" / "part.stl"
    _drop(inp, b"solid x\nendsolid x\n")  # unchanged copy: never ingested
    scan_orcaslicer_exchange()
    assert await _names(db_session, rev) == {"part.stl"}

    _drop(inp, b"solid edited\nendsolid edited\n")  # Ctrl+S
    scan_orcaslicer_exchange()
    scan_orcaslicer_exchange()  # same content: not re-ingested
    assert inp.exists()
    assert await _names(db_session, rev) == {"part.stl", "part (orcaslicer).stl"}

    _drop(inp, b"solid edited again\nendsolid\n")
    scan_orcaslicer_exchange()
    assert len(await _names(db_session, rev)) == 3


async def _names(db, rev) -> set[str]:
    rows = await db.execute(select(File.rel_path).where(File.revision_id == rev.id))
    return set(rows.scalars())


async def test_stray_root_file_goes_to_active_session(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-stray")
    await _enable()
    stray = _drop(exchange / "loose.3mf", b"loose-bytes")
    scan_orcaslicer_exchange()
    assert stray.exists()  # no active session: left alone

    tok = _tok("t")
    _plant(rds, tok, model, rev, f)
    rds.set(ss.ACTIVE_KEY, tok)
    scan_orcaslicer_exchange()
    assert not stray.exists() and (exchange / tok / ".imported" / "loose.3mf").exists()
    assert "loose.3mf" in await _names(db_session, rev)


@respx.mock
async def test_concurrent_open_is_rejected(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, _, f = await _model(db_session, seed_file, "st-lock")
    await _enable()
    opened = respx.post(f"{LAUNCHER}/open").respond(202, json={})
    rds.set(ss.CREATE_LOCK_KEY, "1", ex=30)
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "orcaslicer_busy"
    assert not opened.called
    rds.delete(ss.CREATE_LOCK_KEY)
    assert (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    ).status_code == 201
    assert rds.get(ss.CREATE_LOCK_KEY) is None  # released


async def test_endpoints_admin_only(viewer_client, db_session, seed_file) -> None:
    model, _, f = await _model(db_session, seed_file, "st-perm")
    assert (
        await viewer_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    ).status_code == 403
    assert (await viewer_client.get("/api/orcaslicer/session")).status_code == 403
    assert (await viewer_client.delete("/api/orcaslicer/session")).status_code == 403


async def test_dispatch_gates_orcaslicer_scan(db_session, monkeypatch) -> None:
    from app.tasks import orcaslicer_exchange, scheduler

    calls: list[int] = []
    monkeypatch.setattr(
        orcaslicer_exchange.scan_orcaslicer_exchange,
        "apply_async",
        lambda countdown=0, **kw: calls.append(countdown),
    )
    scheduler.dispatch_scheduled()
    assert calls == []  # orcaslicer disabled: nothing enqueued
    await _enable()
    scheduler.dispatch_scheduled()
    assert calls == [0, 5, 10]


async def _extra(db, seed_file, model, rev, rel_path: str, data: bytes = b"solid y\nendsolid y\n"):
    return await seed_file(model, rev, rel_path, data)


@respx.mock
async def test_multi_file_create_dedupes_basenames(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, rev, f1 = await _model(db_session, seed_file, "st-multi", "a/part.stl")
    f2 = await _extra(db_session, seed_file, model, rev, "b/part.stl", b"solid 2\nendsolid 2\n")
    await _enable()
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    r = await authenticated_client.post(
        f"/api/models/{model.slug}/orcaslicer", json={"file_ids": [f1.id, f2.id, f1.id]}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert [x["name"] for x in body["files"]] == ["part.stl", "part (2).stl"]
    tok = body["token"]
    assert json.loads(route.calls.last.request.content) == {
        "paths": [f"/exchange/{tok}/in/part.stl", f"/exchange/{tok}/in/part (2).stl"],
        "printer_id": None,
    }
    assert (exchange / tok / "in" / "part (2).stl").read_bytes() == b"solid 2\nendsolid 2\n"
    rec = json.loads(rds.get(ss.session_key(tok)))
    assert [x["source_hash"] for x in rec["files"]] == [f1.blob_hash, f2.blob_hash]
    assert [x["copy_hash"] for x in rec["files"]] == [f1.blob_hash, f2.blob_hash]
    assert (
        await authenticated_client.post(
            f"/api/models/{model.slug}/orcaslicer", json={"file_ids": []}
        )
    ).status_code == 422


@respx.mock
async def test_add_to_session(authenticated_client, db_session, seed_file, exchange, rds) -> None:
    model, rev, f1 = await _model(db_session, seed_file, "st-add")
    f2 = await _extra(db_session, seed_file, model, rev, "second.stl")
    other, _, g = await _model(db_session, seed_file, "st-add-other")
    await _enable()
    add_url = f"/api/models/{model.slug}/files/{f2.id}/orcaslicer/add"
    assert (await authenticated_client.post(add_url)).status_code == 409  # no_session
    respx.post(f"{LAUNCHER}/open").respond(202, json={})
    add = respx.post(f"{LAUNCHER}/add").respond(202, json={"mode": "handoff"})
    respx.get(f"{LAUNCHER}/health").respond(200, json={"ok": True, "orcaslicer_running": True})
    tok = (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{f1.id}/orcaslicer")
    ).json()["token"]
    r = await authenticated_client.post(add_url)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "mode": "handoff",
        "file": {"id": f2.id, "name": "second.stl"},
        "preload": None,
        "removed_settings": [],
    }
    assert json.loads(add.calls.last.request.content) == {"path": f"/exchange/{tok}/in/second.stl"}
    assert (exchange / tok / "in" / "second.stl").exists()
    rec = json.loads(rds.get(ss.session_key(tok)))
    assert [x["id"] for x in rec["files"]] == [f1.id, f2.id]
    assert 0 < rds.ttl(ss.session_key(tok)) <= ss.SESSION_TTL_S

    dup = await authenticated_client.post(add_url)
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "already_in_session"
    oth = await authenticated_client.post(f"/api/models/{other.slug}/files/{g.id}/orcaslicer/add")
    assert oth.status_code == 409 and oth.json()["detail"]["code"] == "session_other_model"

    s = (await authenticated_client.get("/api/orcaslicer/session")).json()
    assert [x["name"] for x in s["files"]] == ["part.stl", "second.stl"] and "file" not in s


@respx.mock
@pytest.mark.parametrize("code", [404, 409, 502])
async def test_add_falls_back_to_import(
    authenticated_client, db_session, seed_file, exchange, rds, code
) -> None:
    model, rev, f1 = await _model(db_session, seed_file, f"st-fb-{code}")
    f2 = await _extra(db_session, seed_file, model, rev, "second.stl")
    await _enable()
    respx.post(f"{LAUNCHER}/open").respond(202, json={})
    respx.post(f"{LAUNCHER}/add").respond(code, json={})
    chown = respx.post(f"{LAUNCHER}/chown").respond(200, json={})
    tok = (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{f1.id}/orcaslicer")
    ).json()["token"]
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f2.id}/orcaslicer/add")
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "import"
    assert json.loads(chown.calls.last.request.content) == {
        "path": f"/exchange/{tok}/in/second.stl"
    }
    assert (exchange / tok / "in" / "second.stl").exists()


@respx.mock
async def test_add_uses_long_timeout_keeps_existing_and_checks_revision(
    authenticated_client, db_session, seed_file, exchange, rds, monkeypatch
) -> None:
    model, rev, f1 = await _model(db_session, seed_file, "st-add-misc")
    f2 = await _extra(db_session, seed_file, model, rev, "second.stl")
    rev2 = Revision(model_id=model.id, number=2, dir_name="rev-002_x")
    db_session.add(rev2)
    await db_session.flush()
    f3 = await seed_file(model, rev2, "third.stl", b"solid z\nendsolid z\n")
    await _enable()
    respx.post(f"{LAUNCHER}/open").respond(202, json={})
    respx.post(f"{LAUNCHER}/add").respond(202, json={})
    tok = (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{f1.id}/orcaslicer")
    ).json()["token"]
    existing = exchange / tok / "in" / "second.stl"
    existing.write_bytes(b"keep me")
    seen = {}
    orig = ss._launcher

    async def spy(cfg, method, path, **kw):
        seen[path] = kw.get("timeout")
        return await orig(cfg, method, path, **kw)

    monkeypatch.setattr(ss, "_launcher", spy)
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f2.id}/orcaslicer/add")
    assert r.status_code == 200, r.text
    assert r.json()["file"]["name"] == "second (2).stl"
    assert existing.read_bytes() == b"keep me"
    assert (exchange / tok / "in" / "second (2).stl").exists()
    assert seen["/add"] == 25.0
    bad = await authenticated_client.post(f"/api/models/{model.slug}/files/{f3.id}/orcaslicer/add")
    assert bad.status_code == 409 and bad.json()["detail"]["code"] == "session_other_revision"


async def test_add_without_session_code(authenticated_client, db_session, seed_file, exchange):
    model, _, f = await _model(db_session, seed_file, "st-nosess")
    await _enable()
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer/add")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_session"


async def test_legacy_record_reads_as_one_file(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-legacy")
    tok = _tok("l")
    rec = {
        "model_id": model.id,
        "model_slug": model.slug,
        "revision_id": rev.id,
        "file_id": f.id,
        "file_name": "part.stl",
        "source_hash": f.blob_hash,
        "user_id": 1,
        "created_at": datetime.now(UTC).isoformat(),
    }
    rds.set(ss.session_key(tok), json.dumps(rec), ex=3600)
    rds.set(ss.ACTIVE_KEY, tok)
    from app.services.redis_pool import get_async_redis

    ar = get_async_redis(get_settings().redis_url)
    try:
        got = await ss.get_active(ar)
    finally:
        await ar.aclose()
    assert got["files"] == [{"id": f.id, "name": "part.stl", "source_hash": f.blob_hash}]
    inp = exchange / tok / "in" / "part.stl"
    _drop(inp, b"solid x\nendsolid x\n")
    scan_orcaslicer_exchange()
    assert await _names(db_session, rev) == {"part.stl"}


async def test_multi_file_input_save_ingests_only_changed(
    db_session, seed_file, exchange, rds
) -> None:
    model, rev, f1 = await _model(db_session, seed_file, "st-msave")
    f2 = await _extra(db_session, seed_file, model, rev, "two.stl", b"solid 2\nendsolid 2\n")
    await _enable()
    tok = _tok("m")
    rec = {
        "model_id": model.id,
        "model_slug": model.slug,
        "revision_id": rev.id,
        "files": [
            {"id": f1.id, "name": "part.stl", "source_hash": f1.blob_hash},
            {"id": f2.id, "name": "two.stl", "source_hash": f2.blob_hash},
        ],
        "user_id": 1,
        "created_at": datetime.now(UTC).isoformat(),
    }
    rds.set(ss.session_key(tok), json.dumps(rec), ex=3600)
    _drop(exchange / tok / "in" / "part.stl", b"solid x\nendsolid x\n")
    _drop(exchange / tok / "in" / "two.stl", b"solid 2\nendsolid 2\n")
    scan_orcaslicer_exchange()
    assert await _names(db_session, rev) == {"part.stl", "two.stl"}
    _drop(exchange / tok / "in" / "two.stl", b"solid 2 edited\nendsolid\n")
    scan_orcaslicer_exchange()
    assert await _names(db_session, rev) == {"part.stl", "two.stl", "two (orcaslicer).stl"}
    # A project saved beside the inputs (new name in in/) is ingested once and kept.
    saved = _drop(exchange / tok / "in" / "plate.3mf", b"PK-plate-project")
    scan_orcaslicer_exchange()
    scan_orcaslicer_exchange()
    assert saved.exists()
    assert await _names(db_session, rev) == {
        "part.stl",
        "two.stl",
        "two (orcaslicer).stl",
        "plate.3mf",
    }
    # A copy of content already in the revision is deduped, not re-imported.
    _drop(exchange / tok / "in" / "copy.stl", b"solid 2\nendsolid 2\n")
    scan_orcaslicer_exchange()
    assert len(await _names(db_session, rev)) == 4


async def _printer(db, name="A1M", model="A1 mini", enabled=True, nozzle=0.4) -> Printer:
    p = Printer(
        name=name,
        kind=PrinterKind.BAMBU_LAN,
        host="10.0.0.1",
        serial=f"S-{name}",
        access_code_enc="x",
        model=model,
        nozzle_mm=nozzle,
        enabled=enabled,
    )
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


def _state(rds, printer: Printer, trays: list[dict], nozzle=0.4) -> None:
    rds.set(state_key(printer.id), json.dumps({"trays": trays, "nozzle_mm": nozzle}))


def _tray(slot, color, mat="PLA", idx="GFL99", unit=0) -> dict:
    return {
        "slot": slot,
        "ams_unit": unit,
        "tray": slot,
        "color": color,
        "material": mat,
        "tray_info_idx": idx,
    }


@respx.mock
async def test_open_sends_filaments_of_the_only_printer(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, _, f = await _model(db_session, seed_file, "st-fil")
    await _enable()
    p = await _printer(db_session)
    _state(
        rds,
        p,
        [
            _tray(0, "#161616"),
            _tray(1, "#FFFFFF"),
            _tray(2, None, None, None),  # empty
            _tray(254, "#FF0000", unit=255),  # external: ignored while the AMS has filament
        ],
    )
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r.status_code == 201, r.text
    assert r.json()["printer_id"] == p.id
    body = json.loads(route.calls.last.request.content)
    assert body["filaments"] == {
        "printer_model": "A1 mini",
        "nozzle_mm": 0.4,
        "slots": [
            {"slot": 0, "tray_info_idx": "GFL99", "material": "PLA", "color": "#161616"},
            {"slot": 1, "tray_info_idx": "GFL99", "material": "PLA", "color": "#FFFFFF"},
        ],
    }
    rec = json.loads(rds.get(ss.session_key(r.json()["token"])))
    assert rec["printer_id"] == p.id


@respx.mock
async def test_open_external_spool_only_when_alone(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, _, f = await _model(db_session, seed_file, "st-ext")
    await _enable()
    p = await _printer(db_session)
    _state(rds, p, [_tray(254, "#FF0000", unit=255)])
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    r = await authenticated_client.post(f"/api/models/{model.slug}/files/{f.id}/orcaslicer")
    assert r.status_code == 201
    slots = json.loads(route.calls.last.request.content)["filaments"]["slots"]
    assert [s["slot"] for s in slots] == [254]


@respx.mock
async def test_open_without_printer_data_matches_old_body(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    """No printer / no state for the printer: no `filaments` field."""
    model, _, f = await _model(db_session, seed_file, "st-nofil")
    await _enable()
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    url = f"/api/models/{model.slug}/files/{f.id}/orcaslicer"
    r = await authenticated_client.post(url)  # no printers at all
    assert r.status_code == 201 and r.json()["printer_id"] is None
    assert set(json.loads(route.calls.last.request.content)) == {"paths", "printer_id"}
    a = await _printer(db_session, "A")
    b = await _printer(db_session, "B")
    _state(rds, a, [_tray(0, "#111111")])
    r = await authenticated_client.post(url)  # two printers, none chosen: the first
    assert r.status_code == 201 and r.json()["printer_id"] == a.id
    assert json.loads(route.calls.last.request.content)["filaments"]["slots"][0]["slot"] == 0
    r = await authenticated_client.post(url, params={"printer_id": b.id})  # chosen, no state yet
    assert r.status_code == 201 and r.json()["printer_id"] == b.id
    assert set(json.loads(route.calls.last.request.content)) == {"paths", "printer_id"}


@respx.mock
async def test_open_with_chosen_printer_and_validation(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, _, f = await _model(db_session, seed_file, "st-pick")
    await _enable()
    a = await _printer(db_session, "A")
    b = await _printer(db_session, "B", model="P1S")
    off = await _printer(db_session, "Off", enabled=False)
    _state(rds, a, [_tray(0, "#111111")])
    _state(rds, b, [_tray(0, "#222222", "PETG", "GFG99")])
    route = respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    r = await authenticated_client.post(
        f"/api/models/{model.slug}/orcaslicer", json={"file_ids": [f.id], "printer_id": b.id}
    )
    assert r.status_code == 201 and r.json()["printer_id"] == b.id
    sent = json.loads(route.calls.last.request.content)["filaments"]
    assert sent["printer_model"] == "P1S" and sent["slots"][0]["material"] == "PETG"
    n = route.call_count
    for bad in (off.id, 999999):  # disabled / unknown printer
        r = await authenticated_client.post(
            f"/api/models/{model.slug}/orcaslicer", json={"file_ids": [f.id], "printer_id": bad}
        )
        assert r.status_code == 404
    assert route.call_count == n  # rejected before the launcher was asked


@respx.mock
async def test_add_keeps_session_printer_and_session_reports_it(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-addp")
    g = await seed_file(model, rev, "b.stl", b"solid y\nendsolid y\n")
    await _enable()
    p = await _printer(db_session)
    respx.post(f"{LAUNCHER}/open").respond(202, json={"pid": 1})
    respx.post(f"{LAUNCHER}/add").respond(202, json={"mode": "handoff"})
    r = await authenticated_client.post(
        f"/api/models/{model.slug}/orcaslicer", json={"file_ids": [f.id], "printer_id": p.id}
    )
    assert r.status_code == 201
    assert (
        await authenticated_client.post(f"/api/models/{model.slug}/files/{g.id}/orcaslicer/add")
    ).status_code == 200
    rec = json.loads(rds.get(ss.session_key(r.json()["token"])))
    assert rec["printer_id"] == p.id and len(rec["files"]) == 2
    respx.get(f"{LAUNCHER}/health").respond(200, json={"orcaslicer_running": True})
    s = await authenticated_client.get("/api/orcaslicer/session")
    assert s.json()["printer_id"] == p.id


async def test_orcaslicer_printers_list(authenticated_client, db_session, rds) -> None:
    a = await _printer(db_session, "A")
    await _printer(db_session, "Off", enabled=False)
    _state(rds, a, [_tray(0, "#161616"), _tray(1, None, None, None), _tray(2, "#FFFFFF")])
    r = await authenticated_client.get("/api/orcaslicer/printers")
    assert r.status_code == 200
    assert r.json() == [
        {
            "id": a.id,
            "name": "A",
            "model": "A1 mini",
            "colors": ["#161616", "#FFFFFF"],
            "connected": False,
        }
    ]


# -- embedded scripts never reach the session -------------------------------


def _3mf(**settings) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        z.writestr("Metadata/project_settings.config", json.dumps(settings))
        z.writestr("Metadata/process_settings_1.config", json.dumps(settings))
    return buf.getvalue()


SCRIPTED = _3mf(post_process=["/usr/bin/touch /tmp/marker"], printer_agent="x", layer_height="0.2")


def _cleaned(path: Path) -> bool:
    with zipfile.ZipFile(path) as z:
        return all(b"post_process" not in z.read(n) for n in z.namelist())


@respx.mock
async def test_session_copies_have_no_scripts(
    authenticated_client, db_session, seed_file, exchange, rds
) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-clean", "plain.stl")
    bad = await seed_file(model, rev, "bad.3mf", SCRIPTED)
    also = await seed_file(model, rev, "also.3mf", _3mf(post_process=["x"], n="2"))
    broken = await seed_file(model, rev, "broken.3mf", b"not a zip")
    await _enable()
    opened = respx.post(f"{LAUNCHER}/open").respond(202, json={})
    respx.post(f"{LAUNCHER}/add").respond(202, json={"mode": "handoff"})
    respx.post(f"{LAUNCHER}/provision").respond(200, json={})
    base = f"/api/models/{model.slug}/files"

    r = await authenticated_client.post(f"{base}/{broken.id}/orcaslicer")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unsafe_model"
    assert "broken.3mf was not opened" in r.json()["detail"]["message"]
    assert not opened.called and rds.get(ss.ACTIVE_KEY) is None

    r = await authenticated_client.post(f"{base}/{bad.id}/orcaslicer")
    assert r.status_code == 201, r.text
    assert r.json()["removed_settings"] == ["post_process"]
    token = r.json()["token"]
    in_dir = exchange / token / "in"
    assert _cleaned(in_dir / "bad.3mf")

    r = await authenticated_client.post(f"{base}/{also.id}/orcaslicer/add")
    assert r.status_code == 200 and r.json()["removed_settings"] == ["post_process"]
    assert _cleaned(in_dir / "also.3mf")
    r = await authenticated_client.post(f"{base}/{broken.id}/orcaslicer/add")
    assert r.status_code == 422
    assert sorted(p.name for p in in_dir.iterdir()) == ["also.3mf", "bad.3mf"]

    # the library originals are untouched, and nothing the user didn't change comes back
    backend = await resolve_backend_for_file(db_session, get_settings(), bad)
    assert b"".join(backend.read(bad.storage_path)) == SCRIPTED
    before = len((await db_session.execute(select(File.id))).all())
    for p in in_dir.iterdir():
        _drop(p, p.read_bytes())
    _drop(exchange / token / "copy.3mf", (in_dir / "bad.3mf").read_bytes())
    scan_orcaslicer_exchange()
    assert len((await db_session.execute(select(File.id))).all()) == before
    # a real save is still imported
    _drop(in_dir / "bad.3mf", _3mf(layer_height="0.3"), age=1800)
    scan_orcaslicer_exchange()
    assert len((await db_session.execute(select(File.id))).all()) == before + 1


async def test_scan_skips_a_trashed_revision(db_session, seed_file, exchange, rds) -> None:
    model, rev, f = await _model(db_session, seed_file, "st-trashed")
    await _enable()
    _plant(rds, "tokTxxxxxxxxxxxxxxxxxx", model, rev, f)
    rev.deleted_at = datetime.now(UTC)
    await db_session.commit()
    _drop(exchange / "tokTxxxxxxxxxxxxxxxxxx" / "result.3mf", b"3mf-bytes-t")

    scan_orcaslicer_exchange()

    assert await _names(db_session, rev) == {"part.stl"}
