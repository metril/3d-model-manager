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

from app.mcp_tools import files as mcp_files
from app.mcp_tools import inventory as mcp_inventory
from app.models import File, Job, Model, PrintBatch, PrintQueueEntry, SliceJob
from app.models.inventory import Spool, SpoolSlot, StorageLocation
from app.services import file_ops, jobs, library, slice_jobs, spool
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
        "inventory": {
            "list_spools",
            "save_spool",
            "list_materials",
            "create_material",
            "add_hardware",
            "update_hardware",
            "get_hardware_cad_upload",
            "set_hardware_cad_pose",
            "list_hardware_stock",
            "save_hardware_stock",
            "list_hardware_packs",
            "preview_hardware_import",
            "get_hardware_import_upload",
            "get_hardware_import",
            "apply_hardware_import",
        },
        "slice": {"start_slice", "get_slice", "cancel_slice", "compare_slices", "list_recipes"},
        "files": {"move_files", "copy_file", "set_cover", "create_category"},
    }
    for scope, tools in expected.items():
        _, h = await person(scopes=["library", scope])
        async with connect(app, h) as client:
            names = {t.name for t in (await client.list_tools()).tools}
        assert len(names) == 26 + len(tools) and tools <= names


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


async def test_copies_are_limited_and_need_room(app, rest, person, db_session, monkeypatch):  # noqa: F811
    _, h = await person()
    _, vid, fid = await _model(rest, db_session, h)
    monkeypatch.setattr(file_ops, "MAX_COPIES_PER_HOUR", 2)
    async with connect(app, h) as client:
        monkeypatch.setattr(spool, "free_above_reserve", lambda s: 0)
        _, err = await call(client, "copy_file", file_id=fid, path="full.stl")
        assert err["status"] == 507
        monkeypatch.undo()
        monkeypatch.setattr(file_ops, "MAX_COPIES_PER_HOUR", 2)

        waiting = await db_session.get(File, fid)
        job = Job(
            type="store_to_backend",
            subject_type="file",
            subject_id=waiting.id,
            state="queued",
            error=jobs.WAITING_FOR_STORAGE + "gone",
        )
        db_session.add(job)
        await db_session.commit()
        _, err = await call(client, "copy_file", file_id=fid, path="wait.stl")
        assert err["status"] == 507 and "waiting" in err["detail"]
        await db_session.delete(job)
        await db_session.commit()

        out = await asyncio.gather(
            *(call(client, "copy_file", file_id=fid, path=f"c{i}.stl") for i in range(5))
        )
    assert sum(e is None for _, e in out) == 2
    assert {e["status"] for _, e in out if e} == {429}


async def test_sliced_files_are_not_copied_and_copies_are_marked(app, rest, person, db_session):  # noqa: F811
    _, h = await person()
    _, vid, fid = await _model(rest, db_session, h)
    _, _, printable = await _model(rest, db_session, h, "p.gcode.3mf")
    async with connect(app, h) as client:
        for new in ("q.gcode.3mf", "q.3mf"):
            _, err = await call(client, "copy_file", file_id=printable, path=new)
            assert err["code"] == "not_allowed", err
        _, err = await call(client, "copy_file", file_id=fid, path="second.stl")
        assert err is None, err
    row = await db_session.get(File, await file_id(db_session, vid, "second.stl"))
    assert library.is_ai_made(row.source_meta)


async def test_the_extension_stays_and_queued_files_stay_put(app, rest, person, db_session):  # noqa: F811
    _, h = await person()
    mid, _, fid = await _model(rest, db_session, h)
    async with connect(app, h) as client:
        for tool, args in (
            ("move_files", {"moves": [{"file_id": fid, "path": "full.txt"}]}),
            ("copy_file", {"file_id": fid, "path": "full.3mf"}),
        ):
            _, err = await call(client, tool, **args)
            assert err["code"] == "extension_changed", err
        db_session.add(PrintQueueEntry(model_id=mid, file_id=fid, position=1))
        await db_session.commit()
        _, err = await call(client, "move_files", moves=[{"file_id": fid, "path": "moved.stl"}])
        assert err["status"] == 409 and err["code"] == "queued", err


async def test_a_copy_never_takes_another_name(app, rest, person, db_session, library_root):  # noqa: F811
    _, h = await person()
    _, vid, fid = await _model(rest, db_session, h)
    source = await db_session.get(File, fid)
    (library_root / source.storage_path).with_name("rogue.stl").write_bytes(b"not ours")
    async with connect(app, h) as client:
        out, err = await call(client, "copy_file", file_id=fid, path="rogue.stl")
        assert err is None, err
    job = await db_session.get(Job, uuid.UUID(out["job_id"]))
    assert job.state == "failed" and "already at 'rogue.stl'" in job.error
    paths = await db_session.scalars(select(File.rel_path).where(File.revision_id == vid))
    assert not [p for p in paths if p.startswith("rogue")]


async def test_bad_text_and_too_long_text_are_refused(app, rest, person, db_session):  # noqa: F811
    _, h = await person()
    _, _, fid = await _model(rest, db_session, h)
    async with connect(app, h) as client:
        for tool, args in (
            ("copy_file", {"file_id": fid, "path": "a\u0000.stl"}),
            ("move_files", {"moves": [{"file_id": fid, "path": "a\n.stl"}]}),
            ("save_spool", {"spool": {"material_type": "PL\u0000A"}}),
            ("create_material", {"material": {"name": "m", "notes": "a\u0000"}}),
            ("create_category", {"category": {"name": "c\u0007"}}),
        ):
            _, err = await call(client, tool, **args)
            assert err["status"] == 422 and "control character" in err["detail"], (tool, err)
        for tool, args in (
            ("create_material", {"material": {"name": "m", "notes": "n" * 4001}}),
            ("create_category", {"category": {"name": "c" * 101}}),
        ):
            _, err = await call(client, tool, **args)
            assert err["status"] == 422, (tool, err)
    r = await rest.post("/api/materials", json={"name": "n" * 129}, headers=h)
    assert r.status_code in (401, 422)


async def test_new_shared_entries_are_limited(app, person, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_files, "MAX_NEW_PER_HOUR", 1)
    monkeypatch.setattr(mcp_inventory, "MAX_NEW_PER_HOUR", 1)
    _, h = await person()
    async with connect(app, h) as client:
        for tool, key in (("create_material", "material"), ("create_category", "category")):
            _, err = await call(client, tool, **{key: {"name": f"{tool}-a"}})
            assert err is None, err
            _, err = await call(client, tool, **{key: {"name": f"{tool}-b"}})
            assert err["status"] == 429, err
        out, err = await call(client, "list_materials", page=2)
        assert out == {"items": [], "total": 1}


async def test_a_loaded_spool_keeps_its_material(app, person, db_session, printer_row):  # noqa: F811
    _, h = await person()
    async with connect(app, h) as client:
        out, err = await call(client, "save_spool", spool={"material_type": "PLA"})
        assert err is None, err
        db_session.add(SpoolSlot(spool_id=out["id"], printer_id=printer_row.id, ams_unit=0, slot=0))
        await db_session.commit()
        _, err = await call(
            client, "save_spool", spool_id=out["id"], spool={"material_type": "PETG"}
        )
        assert err["code"] == "loaded", err
        same = {"material_type": "PLA", "color_hex": "#112233"}
        _, err = await call(client, "save_spool", spool_id=out["id"], spool=same)
        assert err is None, err


@pytest.mark.parametrize(
    ("areas", "listed"),
    [((), False), (("profiles",), True), (("slice",), True), (("profiles", "slice"), True)],
)
async def test_recipes_are_listed_with_either_area(app, person, db_session, areas, listed):  # noqa: F811
    _, h = await person(scopes=["library", *areas])
    await _recipe(db_session)
    async with connect(app, h) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert ("list_recipes" in names) == listed
        assert ("save_recipe" in names) == ("profiles" in areas)
        out, err = await call(client, "list_recipes")
    if listed:
        assert err is None and out["total"] == 1, err
    else:
        assert err["code"] == "missing_scope", err


@pytest.mark.parametrize("waiting", ["whole_model", "failed", "skipped", "batch"])
async def test_a_new_version_cannot_drop_what_waits_to_print(
    app,  # noqa: F811
    rest,  # noqa: F811
    person,
    db_session,
    waiting,
):
    _, h = await person()
    mid, vid, _ = await _model(rest, db_session, h)
    for name in ("old.gcode.3mf", "good.gcode.3mf"):
        await upload(rest, h, vid, name, name.encode())
    # A person's own slices, not a tool's.
    for row in await db_session.scalars(select(File).where(File.revision_id == vid)):
        row.source_meta, row.verified_at = None, row.verified_at or datetime.now(UTC)
    if waiting == "batch":
        db_session.add(PrintBatch(model_id=mid, name="b", quantity=1))
    else:
        state = "waiting" if waiting == "whole_model" else waiting  # failed: can be retried
        db_session.add(PrintQueueEntry(model_id=mid, position=1, state=state))
    await db_session.commit()
    body = {"base_version_id": vid, "replace_paths": ["good.gcode.3mf"]}
    async with connect(app, h) as client:
        _, err = await call(client, "create_version", model_id=mid, new_version=body)
        assert err["status"] == 409 and err["code"] == "queued", err
    r = await rest.post(f"{BASE}/models/{mid}/versions", json=body, headers=h)
    assert r.status_code == 409, r.text
    body["replace_paths"] = ["old.gcode.3mf"]  # not what would print
    r = await rest.post(f"{BASE}/models/{mid}/versions", json=body, headers=h)
    assert r.status_code == 201, r.text


async def test_control_characters_in_a_json_string_are_refused(app, person):  # noqa: F811
    _, h = await person()
    async with connect(app, h) as client:
        for tool, key, raw in (
            ("create_category", "category", '{"name": "a\\u0000b"}'),
            ("save_spool", "spool", '{"material_type": "PL\\u0000A"}'),
        ):
            _, err = await call(client, tool, **{key: raw})
            assert err["status"] == 422 and "control character" in err["detail"], (tool, err)


async def test_a_sliced_file_is_not_copied_whatever_its_name(
    app,  # noqa: F811
    rest,  # noqa: F811
    person,
    db_session,
    sliced_3mf_bytes,  # noqa: F811
):
    _, h = await person()
    _, vid, _ = await _model(rest, db_session, h)
    await upload(rest, h, vid, "x.3mf", sliced_3mf_bytes)
    fid = await file_id(db_session, vid, "x.3mf")
    async with connect(app, h) as client:
        _, err = await call(client, "copy_file", file_id=fid, path="y.3mf")
        assert err["code"] == "not_allowed", err


async def test_printers_and_places_are_listed_without_addresses(
    app,  # noqa: F811
    person,
    db_session,
    printer_row,  # noqa: F811
):
    _, h = await person(scopes=["library", "slice", "inventory"])
    db_session.add(StorageLocation(name="Shelf", name_key="shelf"))
    await db_session.commit()
    async with connect(app, h) as client:
        spools, _ = await call(client, "list_spools")
        assert [p["name"] for p in spools["locations"]] == ["Shelf"]
        out, _ = await call(client, "list_recipes")
        assert out["printers"] == []  # no access to any
    _, admin = await person("admin", scopes=["library", "slice"])
    async with connect(app, admin) as client:
        out, _ = await call(client, "list_recipes")
    for row in out["printers"]:
        assert set(row) == {"id", "name", "model", "can_print"}
