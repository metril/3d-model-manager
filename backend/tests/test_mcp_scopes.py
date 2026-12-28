"""Key scopes, the tools each connection gets, and the history they need."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from mcp.server.mcpserver import Context
from sqlalchemy import select

from app import mcp_tools
from app.mcp_tools.common import request_state
from app.models import Model, PrintQueueEntry, SlicerProfile, SlicerVersion
from app.models.enums import ProfileKind, ProfileSource
from app.services import api_tokens, mcp_guard, queue, slicer_history
from app.services.slicer_profiles import ParsedProfile, upsert_profiles
from app.services.storage_backends import bounded
from tests.test_ext_v2 import CREATE, IDLE, printerd_stub, rds, set_state  # noqa: F401 (fixtures)
from tests.test_mcp import app, connect, make_key, rest  # noqa: F401 (fixtures)
from tests.test_queue_api import _recipe

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

SNAPSHOT = Path(__file__).parent / "snapshots" / "mcp_tools_library.json"
KEYS = "/api/settings/api-keys"


async def _mint(session, *scopes):
    return await session.post(KEYS, json={"label": "k", "scopes": list(scopes)})


async def test_library_key_gets_the_same_tools_as_before(app, make_key):  # noqa: F811
    _, h = await make_key()
    async with connect(app, h) as client:
        tools = (await client.list_tools()).tools
    got = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
    assert got == json.loads(SNAPSHOT.read_text())


@pytest.mark.parametrize(
    ("scopes", "status"),
    [
        (["library", "read", "profiles", "inventory", "slice", "files"], 201),
        (["library", "slice"], 201),
        (["slice"], 422),
        (["read", "profiles"], 422),
        (["library", "profiles", "queue"], 201),
        (["library", "files", "control", "upload"], 201),
        (["queue", "files"], 422),
    ],
)
async def test_scope_mix(make_user, login_as, scopes, status):
    session = await login_as(await make_user("admin"))
    assert (await _mint(session, *scopes)).status_code == status


async def test_a_key_with_every_scope_only_has_the_library_over_mcp(
    app,  # noqa: F811
    rest,  # noqa: F811
    make_user,
    login_as,
    printer_enabled,
    printerd_stub,  # noqa: F811
    set_state,  # noqa: F811
):
    other = await login_as(await make_user("member"))
    r = await other.post("/api/models", json={"name": "Theirs"})
    theirs = r.json()["id"]

    admin = await login_as(await make_user("admin"))
    printer = (await admin.post("/api/printers", json=CREATE)).json()["id"]
    every = await _mint(admin, *api_tokens.SCOPES)
    assert every.status_code == 201, every.text
    h = {"X-API-Key": every.json()["key"]}
    areas = await _mint(admin, "library", *api_tokens.AREA_ORDER)

    server = app.state.mcp.server

    @server._registrar("library")("probe", title="Probe")
    async def probe(ctx: Context) -> str:
        auth = request_state(ctx)["mcp_auth"]
        return json.dumps(sorted(auth.ctx.perms))

    async def tools(headers):
        async with connect(app, headers) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert await tools(h) == await tools({"X-API-Key": areas.json()["key"]})
    async with connect(app, h) as client:
        result = await client.call_tool("probe", {})
    assert json.loads(result.content[0].text) == ["inventory:write", "library:write"]

    # The library API: own models only, though the owner is an admin.
    r = await rest.patch(f"/api/ext/v2/library/models/{theirs}", json={"name": "x"}, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "not_owner", r.text

    # The same key prints, queues and controls through REST.
    set_state(printer, **IDLE)
    received = printerd_stub(printer)
    r = await rest.post(
        f"/api/ext/v2/printers/{printer}/control/light", json={"on": True}, headers=h
    )
    assert r.status_code == 200, r.text
    assert received
    r = await rest.post("/api/ext/v2/queue", json={"model_id": theirs}, headers=h)
    assert r.status_code == 201, r.text
    assert (await rest.delete(f"/api/ext/v2/queue/{r.json()['id']}", headers=h)).status_code == 204


async def test_slice_needs_print_permission_but_never_gets_it(
    app,  # noqa: F811
    rest,  # noqa: F811
    make_user,
    login_as,
    db_session,
    monkeypatch,
):
    viewer = await login_as(await make_user("viewer"))
    assert (await _mint(viewer, "library", "slice")).status_code == 403

    user = await make_user("member")
    r = await _mint(await login_as(user), "library", "slice")
    h = {"X-API-Key": r.json()["key"]}
    assert (await rest.get("/api/ext/v2/queue", headers=h)).status_code == 403
    r = await rest.post("/api/ext/v2/queue", json={"model_id": 1}, headers=h)
    assert r.status_code == 403

    # A stand-in for a slicing tool: none exists yet.
    class Module:
        SCOPE = "slice"

        @staticmethod
        def register(tool, app):
            @tool("x", title="X")
            async def probe() -> str:
                mcp_guard.deny_over_mcp()
                return "ran"

    server = app.state.mcp.server
    Module.register(server._registrar(Module.SCOPE), app)

    async def names(client):
        return {t.name for t in (await client.list_tools()).tools}

    async with connect(app, h) as client:
        assert "probe" in await names(client)
        # The tool runs, and the guard stops it: the flag reaches tool code.
        result = await client.call_tool("probe", {})
        assert result.is_error

        user.role = "viewer"
        await db_session.commit()
        assert "probe" not in await names(client)
        result = await client.call_tool("probe", {})
        assert result.is_error and "missing scope: slice" in result.content[0].text


async def test_key_without_the_scope_cannot_call(app, make_key):  # noqa: F811
    _, h = await make_key()
    server = app.state.mcp.server

    @server._registrar("files")("x", title="X")
    async def probe() -> str:
        return "ran"

    async with connect(app, h) as client:
        assert "probe" not in {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool("probe", {})
    assert result.is_error and "missing scope: files" in result.content[0].text
    assert isinstance(server, mcp_tools.ScopedServer)


async def test_web_edits_of_profiles_and_recipes_are_kept(authenticated_client, db_session):
    ids = {}
    for kind in ("printer", "process"):
        r = await authenticated_client.post(
            "/api/profiles", json={"name": f"v {kind}", "kind": kind, "data": {"a": "1"}}
        )
        ids[kind] = r.json()["id"]
    r = await authenticated_client.post(
        "/api/recipes",
        json={
            "name": "v recipe",
            "printer_profile_id": ids["printer"],
            "process_profile_id": ids["process"],
            "filament_profile_ids": [],
            "bed_type": "textured_plate",
            "options": {},
        },
    )
    assert r.status_code == 201, r.text
    recipe_id = r.json()["id"]

    url = f"/api/profiles/{ids['process']}"
    for _ in range(2):  # the second changes nothing
        r = await authenticated_client.patch(url, json={"data": {"a": "2"}})
        assert r.status_code == 200, r.text
    r = await authenticated_client.patch(f"/api/recipes/{recipe_id}", json={"name": "renamed"})
    assert r.status_code == 200, r.text

    rows = list(await db_session.scalars(select(SlicerVersion).order_by(SlicerVersion.id)))
    assert [(v.profile_id, v.recipe_id, v.via) for v in rows] == [
        (ids["process"], None, "app"),
        (None, recipe_id, "app"),
    ]
    assert rows[0].snapshot["data"] == {"a": "1"} and rows[0].user_id is not None
    assert rows[1].snapshot["name"] == "v recipe"


@pytest.mark.parametrize("scope", ["library", "profiles", "inventory", "slice", "files"])
async def test_a_lost_permission_closes_the_scope(
    app,  # noqa: F811
    make_user,
    login_as,
    db_session,
    scope,
):
    user = await make_user("member")
    r = await _mint(await login_as(user), *{"library", scope})
    h = {"X-API-Key": r.json()["key"]}
    server = app.state.mcp.server
    register = server._registrar(scope)

    @register("x", title="X")
    async def probe() -> str:
        return "ran"

    async def seen(client):
        listed = "probe" in {t.name for t in (await client.list_tools()).tools}
        return listed, (await client.call_tool("probe", {})).is_error

    async with connect(app, h) as client:
        assert await seen(client) == (True, False)
        user.role = "viewer"
        await db_session.commit()
        # The library tools stay, for reading; its writes are refused by name.
        assert await seen(client) == ((True, False) if scope == "library" else (False, True))
        if scope == "library":
            result = await client.call_tool("create_model", {"model": {"name": "m"}})
            assert result.is_error and "no_permission" in result.content[0].text


async def test_a_tool_needs_a_scope(app, make_key):  # noqa: F811
    server = app.state.mcp.server

    async def stray() -> str:
        return "ran"

    with pytest.raises(ValueError, match="no key scope"):
        server.tool()(stray)
    with pytest.raises(ValueError, match="no key scope"):
        server.add_tool(stray)
    # Even one slipped past registration is neither listed nor run.
    server._tool_manager.add_tool(stray)
    _, h = await make_key()
    async with connect(app, h) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "stray" not in names and "get_model" in names
        assert (await client.call_tool("stray", {})).is_error


def test_flag_follows_the_storage_timeout_thread():
    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException):
        bounded("mcp-flag", mcp_guard.deny_over_mcp, 5)


async def _profile(client, name="p", **data) -> int:
    body = {"name": name, "kind": "process", "data": data}
    r = await client.post("/api/profiles", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _versions(db) -> list[SlicerVersion]:
    return list(await db.scalars(select(SlicerVersion).order_by(SlicerVersion.version)))


async def test_edits_at_the_same_time_all_leave_a_version(authenticated_client, db_session):
    url = f"/api/profiles/{await _profile(authenticated_client, a='0')}"
    edits = [authenticated_client.patch(url, json={"data": {"a": str(i)}}) for i in range(1, 9)]
    assert {r.status_code for r in await asyncio.gather(*edits)} == {200}
    rows = await _versions(db_session)
    final = (await authenticated_client.get(url)).json()["data"]["a"]
    assert [v.version for v in rows] == list(range(1, 9))
    assert sorted([v.snapshot["data"]["a"] for v in rows] + [final]) == list("012345678")


async def test_history_keeps_no_secrets_no_noise_and_only_the_newest(
    authenticated_client, db_session, monkeypatch
):
    secrets = {"printhost_apikey": "k", "print_host": "u:pw@h", "post_process": ["sh"]}
    url = f"/api/profiles/{await _profile(authenticated_client, a='0', **secrets)}"
    # Only a secret changes: nothing to keep.
    await authenticated_client.patch(url, json={"data": {"a": "0", "printhost_apikey": "n"}})
    assert await _versions(db_session) == []
    monkeypatch.setattr(slicer_history, "KEEP", 3)
    for i in range(1, 6):
        await authenticated_client.patch(url, json={"data": {"a": str(i), **secrets}})
    rows = await _versions(db_session)
    assert [v.version for v in rows] == [3, 4, 5]
    assert all(set(v.snapshot["data"]) == {"a"} for v in rows)


async def test_sync_writes_no_history_and_over_mcp_nothing_is_overwritten(db_session):
    def parsed(a):
        return [ParsedProfile(ProfileKind.PROCESS, "s", None, None, {"a": a})]

    def run(s, a, source):
        return upsert_profiles(s, parsed(a), None, source)

    await db_session.run_sync(run, "1", ProfileSource.SYNCED)
    await db_session.run_sync(run, "2", ProfileSource.SYNCED)
    assert await _versions(db_session) == []
    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException):
        await db_session.run_sync(run, "3", None)
    await db_session.rollback()
    row = await db_session.scalar(select(SlicerProfile).where(SlicerProfile.name == "s"))
    assert row.data == {"a": "2"}


async def test_mcp_cannot_retarget_a_recipe_prints_wait_on(db_session):
    recipe = await _recipe(db_session)
    with mcp_guard.over_mcp(mcp_guard.Origin("key")):
        await queue.requeue_retargeted(db_session, recipe.id, None)  # nothing waits
    model = Model(name="m", slug="retarget")
    db_session.add(model)
    await db_session.flush()
    db_session.add(PrintQueueEntry(model_id=model.id, recipe_id=recipe.id, position=1))
    await db_session.commit()
    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException) as exc:
        await queue.requeue_retargeted(db_session, recipe.id, None)
    assert exc.value.status_code == 409
    assert "save a copy" in exc.value.detail
