"""The ``slice``, ``inventory`` and ``files`` MCP tools: what they do and, above
all, what they refuse."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from sqlalchemy import func, select

from app.models import File, Model, PrintQueueEntry, SliceJob
from app.models.inventory import Spool
from app.services import slice_jobs
from app.tasks import slicing
from tests.assembly_helpers import BASE, file_id, make_model, upload
from tests.server_helpers import set_server
from tests.test_mcp import app, call, connect, rest  # noqa: F401 (fixtures)
from tests.test_queue_api import _recipe
from tests.test_slice_jobs import FakeClient

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

ALL = ["library", "inventory", "slice", "files"]


@pytest.fixture
def person(make_user, login_as, rest):  # noqa: F811
    async def _make(role="member", scopes=ALL):
        user = await make_user(role)
        session = await login_as(user)
        r = await session.post("/api/settings/api-keys", json={"label": "k", "scopes": scopes})
        assert r.status_code == 201, r.text
        return user, {"X-API-Key": r.json()["key"]}

    return _make


@pytest.fixture
def held(monkeypatch):
    """Slices stay queued: nothing runs them."""
    monkeypatch.setattr(slicing.slice_job, "apply_async", lambda *a, **kw: None)


async def _model(rest, db, h, path="part.stl") -> tuple[int, int, int]:  # noqa: F811
    mid, vid = await make_model(rest, h)
    await upload(rest, h, vid, path)
    return mid, vid, await file_id(db, vid, path)


async def _files(db) -> set[tuple[int, str, str]]:
    rows = await db.execute(select(File.id, File.rel_path, File.blob_hash))
    return set(rows.tuples().all())


async def _count(db, table) -> int:
    return await db.scalar(select(func.count()).select_from(table))


async def test_each_scope_lists_its_own_tools(app, person):  # noqa: F811
    expected = {
        "inventory": {"list_spools", "save_spool", "list_materials", "create_material"},
        "slice": {"start_slice", "get_slice", "cancel_slice", "compare_slices"},
        "files": {"move_files", "copy_file", "set_cover", "create_category"},
    }
    for scope, tools in expected.items():
        _, h = await person(scopes=["library", scope])
        async with connect(app, h) as client:
            names = {t.name for t in (await client.list_tools()).tools}
        assert len(names) == 17 + len(tools) and tools <= names


async def test_slice_limits_hold_against_parallel_calls(app, rest, person, db_session, held):  # noqa: F811
    user, h = await person()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    _, _, fid = await _model(rest, db_session, h)
    recipe = await _recipe(db_session)
    args = {"file_id": fid, "recipe_id": recipe.id}
    async with connect(app, h) as client:
        out = await asyncio.gather(*(call(client, "start_slice", **args) for _ in range(6)))
    started = [o for o, e in out if e is None]
    assert len(started) == slice_jobs.MCP_MAX_ACTIVE
    assert {e["status"] for _, e in out if e} == {429}
    assert await _count(db_session, SliceJob) == 2
    assert await _count(db_session, PrintQueueEntry) == 0
    rows = list(await db_session.scalars(select(SliceJob)))
    assert all(r.pipeline_id is None and r.via == "key" for r in rows)

    # Another key of the same person shares the limit; a finished one frees it.
    async with connect(app, h) as client:
        for row in rows:
            _, err = await call(client, "cancel_slice", job_id=str(row.id))
            assert err is None
        old = datetime.now(UTC) - timedelta(minutes=5)
        db_session.add_all(
            SliceJob(
                file_id=fid,
                state="done",
                via="connection",
                created_by_user_id=user.id,
                created_at=old,
            )
            for _ in range(slice_jobs.MCP_MAX_PER_HOUR - 2)
        )
        await db_session.commit()
        _, err = await call(client, "start_slice", **args)
    assert err["status"] == 429 and "an hour" in err["detail"]


async def test_slice_refuses_others_models_and_printers(
    app,  # noqa: F811
    rest,  # noqa: F811
    person,
    db_session,
    held,
    printer_row,  # noqa: F811
):
    _, owner = await person()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    _, _, fid = await _model(rest, db_session, owner)
    recipe = await _recipe(db_session)
    for role in ("member", "admin"):
        _, h = await person(role)
        async with connect(app, h) as client:
            _, err = await call(client, "start_slice", file_id=fid, recipe_id=recipe.id)
        assert err["status"] == 403
    async with connect(app, owner) as client:
        _, err = await call(
            client, "start_slice", file_id=fid, recipe_id=recipe.id, printer_id=printer_row.id
        )
        assert err["status"] == 403 and "printer" in err["detail"]
        _, err = await call(client, "start_slice", file_id=fid)
        assert err["status"] == 422
    assert await _count(db_session, SliceJob) == 0


async def test_get_compare_and_cancel(
    app,  # noqa: F811
    rest,  # noqa: F811
    person,
    db_session,
    monkeypatch,
    sliced_3mf_bytes,  # noqa: F811
):
    user, h = await person()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    _, _, fid = await _model(rest, db_session, h)
    recipe = await _recipe(db_session)
    before = await _files(db_session)
    queued: list[str] = []
    monkeypatch.setattr(slicing.slice_job, "apply_async", lambda args, **kw: queued.append(args[0]))
    monkeypatch.setattr(slicing, "client_from_config", lambda c: FakeClient(sliced_3mf_bytes))
    monkeypatch.setattr(
        "app.services.derivatives.fetch_blob_to_temp",
        lambda s, st, digest, dest, suffix: _write(dest / f"x{suffix}"),
    )
    ids = []
    async with connect(app, h) as client:
        for _ in range(2):
            out, err = await call(client, "start_slice", file_id=fid, recipe_id=recipe.id)
            assert err is None, err
            ids.append(out["id"])
        # The worker, outside the MCP request.
        for job_id in queued:
            await anyio.to_thread.run_sync(slicing.slice_job, job_id)
        result = await client.call_tool("get_slice", {"job_id": ids[0]})
        data = json.loads(result.content[0].text)
        assert data["state"] == "done", data
        assert data["sliced_file_id"] and data["print_time_s"] and len(result.content) == 2
        compared, err = await call(client, "compare_slices", job_ids=ids)
        assert err is None and len(compared["slices"]) == 2
        out, err = await call(client, "cancel_slice", job_id=ids[0])
        assert out["state"] == "done"

        # A slice started in the app is not MCP's to cancel.
        web = SliceJob(file_id=fid, created_by_user_id=user.id)
        db_session.add(web)
        await db_session.commit()
        _, err = await call(client, "cancel_slice", job_id=str(web.id))
        assert err["status"] == 403
        _, err = await call(client, "cancel_slice", job_id=str(uuid.uuid4()))
        assert err["status"] == 404
    # Only new files; nothing queued.
    assert before < await _files(db_session)
    assert await _count(db_session, PrintQueueEntry) == 0

    _, other = await person()
    async with connect(app, other) as client:
        _, err = await call(client, "get_slice", job_id=ids[0])
    assert err["status"] == 404


def _write(path):
    path.write_bytes(b"solid")
    return path


async def test_pipelines_are_refused_over_mcp(db_session):
    from fastapi import HTTPException

    from app.config import get_settings
    from app.schemas.slicing import SliceJobIn
    from app.services import mcp_guard

    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException) as exc:
        await slice_jobs.create_job(db_session, get_settings(), 1, SliceJobIn(), 1, pipeline_id=1)
    assert exc.value.status_code == 403


async def test_a_slice_key_cannot_print_or_queue(rest, person, db_session):  # noqa: F811
    _, h = await person(scopes=["library", "slice"])
    for method, path, body in [
        ("GET", "/api/ext/v2/queue", None),
        ("POST", "/api/ext/v2/queue", {"model_id": 1}),
        ("POST", "/api/ext/v2/printers/1/print", {"file_id": 1}),
        ("POST", "/api/ext/v2/files/1/slice", {}),
    ]:
        r = await rest.request(method, path, json=body, headers=h)
        assert r.status_code in (403, 404, 405), (path, r.text)
        if "queue" in path:
            assert r.status_code == 403


async def test_spools(app, person, db_session):  # noqa: F811
    user, h = await person()
    other, _ = await person()
    theirs = Spool(material_type="PLA", created_by_user_id=other.id)
    loose = Spool(material_type="PLA")
    db_session.add_all([theirs, loose])
    await db_session.commit()
    async with connect(app, h) as client:
        mine, err = await call(client, "save_spool", spool={"material_type": "PETG"})
        assert err is None and mine["editable"], err
        out, err = await call(
            client, "save_spool", spool_id=mine["id"], spool={"weight_used_g": 100}
        )
        assert out["remaining_g"] == 900
        for spool_id in (theirs.id, loose.id):
            _, err = await call(client, "save_spool", spool_id=spool_id, spool={"brand": "x"})
            assert err["status"] == 403
        for field in ("tray_uuid", "tray_info_idx", "orca_preset", "nozzle_temp_max", "slot"):
            _, err = await call(client, "save_spool", spool_id=mine["id"], spool={field: "1"})
            assert err["status"] == 422 and field in err["detail"]
        for bad in (
            {"archived": True},
            {"material_type": None},
            {"weight_used_g": "nan"},
            {"created_by_user_id": other.id},
        ):
            _, err = await call(client, "save_spool", spool_id=mine["id"], spool=bad)
            assert err["status"] == 422, bad
        listed, _ = await call(client, "list_spools")
        assert [s["editable"] for s in listed["items"]] == [False, False, True]

        made, err = await call(client, "create_material", material={"name": "Silk"})
        assert err is None and made["name"] == "Silk"
        _, err = await call(client, "create_material", material={"name": "SILK"})
        assert err["status"] == 409
    row = await db_session.get(Spool, mine["id"])
    assert row.tray_uuid is None and row.created_by_user_id == user.id


async def test_move_copy_and_cover(app, rest, person, db_session):  # noqa: F811
    user, h = await person()
    mid, vid, fid = await _model(rest, db_session, h)
    await upload(rest, h, vid, "Other.stl")
    await upload(rest, h, vid, "waiting.stl")
    waiting = await db_session.get(File, await file_id(db_session, vid, "waiting.stl"))
    waiting.verified_at = None
    await db_session.commit()
    before = await _files(db_session)
    async with connect(app, h) as client:
        for path in ("Other.stl", "OTHER.STL", "PART.stl", "waiting.stl", "other.stl/a.stl"):
            _, err = await call(client, "move_files", moves=[{"file_id": fid, "path": path}])
            assert err["status"] == 409, path
            _, err = await call(client, "copy_file", file_id=fid, path=path)
            assert err["status"] == 409, path
        for path in ("../x.stl", "_snapshots/x.png", "a:b.stl"):
            _, err = await call(client, "move_files", moves=[{"file_id": fid, "path": path}])
            assert err["status"] in (400, 422), path
            _, err = await call(client, "copy_file", file_id=fid, path=path)
            assert err["status"] == 422, path
        for tool in ("move_files", "copy_file"):
            args = {"file_id": waiting.id, "path": "new.stl"}
            _, err = await call(
                client, tool, **({"moves": [args]} if tool == "move_files" else args)
            )
            assert err["status"] == 409, tool
        # Two of one batch onto one name.
        other = await file_id(db_session, vid, "Other.stl")
        moves = [{"file_id": fid, "path": "n.stl"}, {"file_id": other, "path": "N.stl"}]
        _, err = await call(client, "move_files", moves=moves)
        assert err["status"] == 409
        assert await _files(db_session) == before

        out, err = await call(client, "copy_file", file_id=fid, path="copies/part.stl")
        assert err is None, err
        copy = await file_id(db_session, vid, "copies/part.stl")
        row = await db_session.get(File, copy)
        assert row.created_by_user_id == user.id and row.verified_at is not None
        assert before < await _files(db_session)

        out, err = await call(client, "move_files", moves=[{"file_id": copy, "path": "moved.stl"}])
        assert err is None, err
        listed = await rest.get(f"{BASE}/versions/{vid}", headers=h)
        assert "moved.stl" in [f["path"] for f in listed.json()["files"]]

        _, err = await call(client, "set_cover", model_id=mid, file_id=fid)
        assert err["status"] == 422
        made, err = await call(client, "create_category", category={"name": "Toys"})
        assert err is None, err
        _, err = await call(client, "create_category", category={"name": "toys"})
        assert err["status"] == 409

    _, intruder = await person()
    async with connect(app, intruder) as client:
        _, err = await call(client, "copy_file", file_id=fid, path="x.stl")
    assert err["status"] == 403


async def test_cover_only_from_the_models_images(app, rest, person, db_session):  # noqa: F811
    _, h = await person()
    mid, vid, _ = await _model(rest, db_session, h)
    await upload(rest, h, vid, "a.png", b"\x89PNG a")
    image = await file_id(db_session, vid, "a.png")
    other_mid, other_vid = await make_model(rest, h)
    await upload(rest, h, other_vid, "b.png", b"\x89PNG b")
    foreign = await file_id(db_session, other_vid, "b.png")
    before = await _files(db_session)
    async with connect(app, h) as client:
        _, err = await call(client, "set_cover", model_id=mid, file_id=foreign)
        assert err["status"] == 404
        _, err = await call(client, "set_cover", model_id=mid, file_id=image)
        assert err is None, err
    model = await db_session.get(Model, mid, populate_existing=True)
    assert model.cover_blob_hash == (await db_session.get(File, image)).blob_hash
    assert await _files(db_session) == before
