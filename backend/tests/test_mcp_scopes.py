"""Key scopes, the tools each connection gets, and the history they need."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import mcp_tools
from app.models import SlicerVersion
from app.services import mcp_guard
from tests.test_mcp import app, connect, make_key, rest  # noqa: F401 (fixtures)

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
        (["library", "profiles", "queue"], 422),
        (["library", "files", "control"], 422),
    ],
)
async def test_scope_mix(make_user, login_as, scopes, status):
    session = await login_as(await make_user("member"))
    assert (await _mint(session, *scopes)).status_code == status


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
            @tool("x")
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

    @server._registrar("files")("x")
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
