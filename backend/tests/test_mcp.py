"""``/mcp``: the library API as MCP tools, with the REST rules."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import random

import httpx
import httpx2
import pytest
import redis as redis_lib
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image as PILImage
from sqlalchemy import select

from app.config import get_settings
from app.main import create_app
from app.mcp_tools import answers
from app.mcp_tools import library as mcp_library
from app.models import ApiToken, AuditLog
from app.models.enums import DerivativeStatus
from app.services.server_config import get_server_config, set_server_config
from app.tasks import assembly_views as task
from tests.assembly_helpers import (
    BASE,
    NEW,
    component,
    file_id,
    make_model,
    match,
    mint,
    part,
    set_parts,
    upload,
)
from tests.test_assembly_views import _set_glb, _write_glbs

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

URL = "http://localhost/mcp"
ACCEPT = {"Accept": "application/json, text/event-stream"}
VERSIONS = ["2025-06-18", "2025-11-25", "2026-07-28"]
READ_TOOLS = {
    "search_models",
    "get_model",
    "list_versions",
    "get_version",
    "list_categories",
    "list_tags",
    "get_parts",
    "get_assembly",
    "get_design_source",
    "get_assembly_image",
    "get_guide_step_image",
    "get_assembly_guide",
    "find_hardware",
    "get_hardware",
    "get_assembly_holes",
    "list_hardware_kinds",
    "get_hardware_file",
    "get_upload_instructions",
    "get_download_url",
}
WRITE_TOOLS = {
    "create_model": False,
    "create_version": False,
    "update_model": True,
    "set_assembly": True,
    "set_part_colors": True,
    "set_design_source": True,
    "update_assembly_guide": False,
}
# Those that can change or remove what is there.
DESTRUCTIVE = {
    "update_model",
    "set_assembly",
    "set_part_colors",
    "set_design_source",
    "update_assembly_guide",
}


@pytest.fixture
async def app(migrated_db, redis_url):
    """The app with the MCP session manager running (ASGITransport has no
    lifespan), in one task: a fixture's setup and teardown are not."""
    app = create_app()
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.state.mcp.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    await started.wait()
    yield app
    stop.set()
    await task


@pytest.fixture
async def rest(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


@pytest.fixture
def make_key(make_user, login_as):
    async def _make(role="member"):
        user = await make_user(role)
        return user, await mint(await login_as(user))

    return _make


@contextlib.asynccontextmanager
async def connect(app, h, mode="auto"):
    transport = httpx2.ASGITransport(app=app)
    async with (
        httpx2.AsyncClient(transport=transport, headers=h) as http,
        Client(streamable_http_client(URL, http_client=http), mode=mode) as client,
    ):
        yield client


async def call(client, tool: str, **args):
    """``(result, None)`` or ``(None, error)``; every answer is one text."""
    result = await client.call_tool(tool, args)
    assert result.structured_content is None
    text = result.content[0].text
    if not result.is_error:
        return json.loads(text), None
    return None, json.loads(text[text.index("{") :])


async def audits(db) -> list[tuple[str, dict]]:
    rows = await db.scalars(
        select(AuditLog)
        .where(AuditLog.action.like("api_key:%"))
        .order_by(AuditLog.id)
        .execution_options(populate_existing=True)
    )
    return [(r.action, r.payload) for r in rows]


def rpc(method="tools/list", params=None):
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


# -- protocol and tools ---------------------------------------------------------


@pytest.mark.parametrize("version", VERSIONS)
async def test_protocol_versions(app, rest, make_key, version):
    _, h = await make_key()
    if version == "2025-06-18":
        headers = {**h, **ACCEPT, "MCP-Protocol-Version": version}
        r = await rest.post("/mcp", json=rpc("tools/call", {"name": "list_tags"}), headers=headers)
        assert r.status_code == 200 and r.headers["content-type"] == "application/json"
        assert r.json()["result"]["isError"] is False
        return
    async with connect(app, h, "legacy" if version == "2025-11-25" else version) as client:
        assert client.protocol_version == version
        assert await call(client, "list_tags") == ({"items": []}, None)


async def test_tool_list_and_hints(app, make_key):
    _, h = await make_key()
    async with connect(app, h) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert "replace_paths" in client.instructions
    assert set(tools) == READ_TOOLS | set(WRITE_TOOLS)
    for name, t in tools.items():
        hints = t.annotations
        assert hints.destructive_hint is (name in DESTRUCTIVE), name
        assert t.output_schema is None, name
        assert hints.open_world_hint is False and t.title, name
        assert hints.read_only_hint is (name in READ_TOOLS), name
        assert hints.idempotent_hint is WRITE_TOOLS.get(name, True), name
        assert "$ref" not in json.dumps(t.input_schema), name
    assembly = tools["set_assembly"].input_schema["properties"]["assembly"]
    assert set(assembly["properties"]) == {"groups", "components", "views", "accept_changed"}
    assert assembly["properties"]["components"]["items"]["properties"]["ref"]["properties"]


async def test_whole_flow(app, rest, make_key, db_session):
    _, h = await make_key()
    async with connect(app, h) as client:
        model, _ = await call(client, "create_model", model={"name": "Panel", "tags": ["hub"]})
        vid = model["current_version_id"]
        how, _ = await call(client, "get_upload_instructions", version_id=vid, path="a b.scad")
        assert how["headers"]["Authorization"].startswith("Bearer tdmm_tk_k")
        assert how["url"] == f"http://localhost{BASE}/versions/{vid}/files?path=a%20b.scad"
        r = await rest.put(how["url"], content=b"cube(1);", headers={**how["headers"], **h})
        assert r.status_code == 201, r.text
        fid = r.json()["file_id"]

        link, _ = await call(client, "get_download_url", file_id=fid)
        r = await rest.get(link["url"], headers={**link["headers"], **h})
        assert r.content == b"cube(1);"

        source, error = await call(
            client,
            "set_design_source",
            file_id=fid,
            design_source={"tool": "OpenSCAD"},
            expected_version=0,
        )
        assert error is None and source["version"] > 0
        doc = {"components": [component("a", "a b.scad")]}
        saved, error = await call(
            client, "set_assembly", version_id=vid, assembly=doc, expected_version=0
        )
        assert error is None and saved["version"] == 1
        got, _ = await call(client, "get_assembly", version_id=vid)
        assert got == saved
        _, error = await call(
            client, "set_assembly", version_id=vid, assembly=doc, expected_version=0
        )
        assert error["status"] == 412 and error["code"] == "version_mismatch"

        new, _ = await call(
            client,
            "create_version",
            model_id=model["id"],
            new_version={"base_version_id": vid, "replace_paths": ["a b.scad"]},
        )
        assert new["awaiting_paths"] == ["a b.scad"]
        changed, _ = await call(
            client, "update_model", model_id=model["id"], changes={"name": "Panel 2"}
        )
        assert changed["name"] == "Panel 2"

    rows = await audits(db_session)
    written = [p["tool"] for a, p in rows if a == "api_key:mcp"]
    assert written == [
        "create_model",
        "set_design_source",
        "set_assembly",
        "create_version",
        "update_model",
    ]
    assert all(
        p["path"] == "/mcp" and p["model_id"] == model["id"] for a, p in rows if a == "api_key:mcp"
    )


# -- the same as REST -----------------------------------------------------------


async def test_parity_with_rest(app, rest, make_key):
    _, h = await make_key()
    mid, vid = await make_model(rest, h)
    await upload(rest, h, vid, "a.scad")
    doc = {"components": [component("a", "a.scad")]}
    r = await rest.put(f"{BASE}/versions/{vid}/assembly", json=doc, headers={**h, **NEW})
    assert r.status_code == 200, r.text

    async with connect(app, h) as client:
        for tool, args, url in [
            ("search_models", {}, "/models"),
            ("get_model", {"model_id": mid}, f"/models/{mid}"),
            ("list_versions", {"model_id": mid}, f"/models/{mid}/versions"),
            ("get_version", {"version_id": vid}, f"/versions/{vid}"),
            ("get_assembly", {"version_id": vid}, f"/versions/{vid}/assembly"),
            ("list_categories", {}, "/categories"),
        ]:
            data, error = await call(client, tool, **args)
            assert error is None, (tool, error)
            expected = (await rest.get(BASE + url, headers=h)).json()
            if isinstance(expected, list):
                expected = {"items": expected}
            # The same, without what is empty.
            keep = ("items", "files", "components", "views", "groups")
            assert data == answers.shape(expected, keep), tool

        bad = {"components": [component("a", "nope.scad")]}
        for tool, args, request in [
            ("get_model", {"model_id": 999}, ("GET", "/models/999", None, {})),
            ("search_models", {"page_size": 101}, ("GET", "/models?page_size=101", None, {})),
            ("create_model", {"model": {"name": ""}}, ("POST", "/models", {"name": ""}, {})),
            (
                "update_model",
                {"model_id": mid, "changes": {"owner": 1}},
                ("PATCH", f"/models/{mid}", {"owner": 1}, {}),
            ),
            (
                "create_version",
                {"model_id": mid, "new_version": {"base_version_id": 999}},
                ("POST", f"/models/{mid}/versions", {"base_version_id": 999}, {}),
            ),
            (
                "set_assembly",
                {"version_id": vid, "assembly": bad, "expected_version": 1},
                ("PUT", f"/versions/{vid}/assembly", bad, match(1)),
            ),
        ]:
            method, url, body, extra = request
            r = await rest.request(method, BASE + url, json=body, headers={**h, **extra})
            _, error = await call(client, tool, **args)
            assert (error["status"], error["code"]) == (r.status_code, r.json()["code"]), tool


async def test_assembly_image(app, rest, make_key, db_session, monkeypatch):
    def draw(_glb, out, size=1024, camera=None):
        out.write_bytes(b"\x89PNG picture")

    monkeypatch.setattr(task, "render_glb_png", draw)
    _, h = await make_key()
    _, vid = await make_model(rest, h)
    url = f"{BASE}/versions/{vid}/assembly/image"

    async def same_error(args, params):
        r = await rest.get(url, params=params, headers=h)
        _, error = await call(client, "get_assembly_image", version_id=vid, **args)
        assert (error["status"], error["code"]) == (r.status_code, r.json()["code"])
        return error["code"]

    async with connect(app, h) as client:
        assert await same_error({}, {}) == "no_assembly"
        blob = (await upload(rest, h, vid, "out.3mf"))["blob_hash"]
        await set_parts(db_session, blob, part("frame"), part("lid"))
        await _set_glb(db_session, blob, DerivativeStatus.OK)
        _write_glbs(get_settings(), blob)
        doc = {
            "components": [
                component("frame", "out.3mf", "frame"),
                component("lid", "out.3mf", "lid"),
            ]
        }
        r = await rest.put(f"{BASE}/versions/{vid}/assembly", json=doc, headers={**h, **NEW})
        assert r.status_code == 200, r.text
        assert await same_error({"view": "nope"}, {"view": "nope"}) == "not_found"
        await set_parts(db_session, blob, part("frame"))  # the lid is now gone

        with monkeypatch.context() as patch:  # no worker takes the job
            patch.setattr(task.render, "apply_async", lambda **_: None)
            patch.setattr(mcp_library, "_IMAGE_WAIT_S", 0)
            result = await client.call_tool("get_assembly_image", {"version_id": vid})
        assert not result.is_error
        assert "ask again in 3 s" in result.content[0].text
        redis = redis_lib.Redis.from_url(get_settings().redis_url)
        redis.flushdb()
        redis.close()

        result = await client.call_tool("get_assembly_image", {"version_id": vid})
        picture, note = result.content
        r = await rest.get(url, headers=h)
        assert r.status_code == 200 and r.headers["X-Assembly-Missing"] == "lid"
        assert picture.mime_type == "image/png"
        assert base64.b64decode(picture.data) == r.content
        assert "Left out (missing): lid." in note.text


def test_large_picture_is_scaled_down():
    noise = PILImage.frombytes("RGB", (1024, 1024), random.randbytes(1024 * 1024 * 3))
    out = io.BytesIO()
    noise.save(out, format="PNG")
    assert len(mcp_library._fit(out.getvalue())) <= mcp_library._MAX_IMAGE


async def test_each_write_is_refused_to_others(app, rest, make_key, db_session):
    _, h = await make_key()
    mid, vid = await make_model(rest, h)
    await upload(rest, h, vid, "a.scad")
    fid = await file_id(db_session, vid, "a.scad")
    _, other = await make_key("admin")  # no admin bypass

    calls = [
        ("create_version", {"model_id": mid, "new_version": {"base_version_id": vid}}),
        ("update_model", {"model_id": mid, "changes": {"name": "x"}}),
        ("set_assembly", {"version_id": vid, "assembly": {}, "expected_version": 0}),
        ("set_design_source", {"file_id": fid, "design_source": {}, "expected_version": 0}),
        ("get_upload_instructions", {"version_id": vid, "path": "b.scad"}),
    ]
    async with connect(app, other) as client:
        for tool, args in calls:
            _, error = await call(client, tool, **args)
            assert (error["status"], error["code"]) == (403, "not_owner"), tool
    denied = [p for a, p in await audits(db_session) if a == "api_key:denied"]
    assert [p["tool"] for p in denied] == [tool for tool, _ in calls]
    assert all(p["model_id"] == mid for p in denied)


async def test_upload_instructions_check_the_path(app, rest, make_key):
    _, h = await make_key()
    _, vid = await make_model(rest, h)
    await upload(rest, h, vid, "a.scad")
    async with connect(app, h) as client:
        for path, expected in [("A.scad", (409, "path_exists")), ("../x", (422, "invalid_path"))]:
            _, error = await call(client, "get_upload_instructions", version_id=vid, path=path)
            assert (error["status"], error["code"]) == expected


async def test_unexpected_error_is_generic(app, make_key, monkeypatch):
    from app.services import library_ops

    async def boom(*_a, **_k):
        raise RuntimeError("/srv/secret/path")

    monkeypatch.setattr(library_ops, "list_tags", boom)
    _, h = await make_key()
    async with connect(app, h) as client:
        result = await client.call_tool("list_tags", {})
    assert result.is_error
    assert result.content[0].text == "Error executing tool list_tags"


# -- long answers, errors and descriptions --------------------------------------


def test_long_answers_come_in_pages_that_lose_nothing():
    data = {
        "version": 3,
        "notes": "n" * 10_000,
        "links": [{"path": f"{i}" * 900} for i in range(40)],
        "extra": {"huge": '"' * 60_000, "empty": ""},
        "parameters": {},
    }
    keys = ("parameters", "extra", "links")
    cursor, links, pieces, pages = None, [], "", 0
    while True:
        out = answers.paged(data, keys, cursor)
        assert len(out) <= 50_000
        page, pages = json.loads(out), pages + 1
        links += page.get("links", [])
        if piece := page.get("piece"):
            pieces += piece["json"]
        elif "extra" in page:
            pieces += json.dumps(page["extra"])
        if not (cursor := page.get("next_cursor")):
            break
        assert pages < 20
    assert links == data["links"]
    assert '\\"' * 60_000 in pieces and '"empty"' in pieces
    first = json.loads(answers.paged(data, keys, None))["next_cursor"]
    with pytest.raises(ToolError, match="changed"):
        answers.paged(data | {"version": 4}, keys, first)
    with pytest.raises(ToolError, match="next_cursor"):
        answers.paged(data, keys, "nonsense")


async def test_pages_errors_and_descriptions(app, rest, make_key):
    _, h = await make_key()
    for i in range(4):
        body = {"name": f"m{i}", "description": "d" * 20_000}
        assert (await rest.post(f"{BASE}/models", json=body, headers=h)).status_code == 201
    async with connect(app, h) as client:
        first, _ = await call(client, "search_models")
        rest_of, _ = await call(client, "search_models", cursor=first["next_cursor"])
        assert first["total"] == rest_of["total"] == 4
        names = [m["name"] for m in first["items"] + rest_of["items"]]
        assert names == ["m3", "m2", "m1", "m0"]

        _, error = await call(client, "get_model", model_id=999)
        assert "search_models" in error["next"]
        _, error = await call(client, "get_assembly", version_id=first["items"][0]["id"] + 999)
        assert error["next"].startswith("ids come from get_model")
        tools = (await client.list_tools()).tools

    def undescribed(node, tool):
        if isinstance(node, dict):
            for name, sub in node.get("properties", {}).items():
                if "description" not in sub:
                    yield f"{tool}.{name}"
            for value in node.values():
                yield from undescribed(value, tool)
        elif isinstance(node, list):
            for value in node:
                yield from undescribed(value, tool)

    # The guide tools' own section schema has two without one.
    skip = {"update_assembly_guide"}
    assert [
        x for t in tools if t.name not in skip for x in undescribed(t.input_schema, t.name)
    ] == []


# -- the endpoint ---------------------------------------------------------------


async def post(rest, h, **headers):
    return await rest.post(
        "/mcp",
        json=rpc(),
        headers={**h, **ACCEPT, "MCP-Protocol-Version": "2025-06-18", **headers},
    )


async def test_auth_and_revocation(app, rest, make_user, login_as, db_session):
    session = await login_as(await make_user("member"))
    h = await mint(session)
    key = h["X-API-Key"]
    bearer = {"Authorization": f"Bearer {key}"}
    assert (await post(rest, bearer)).status_code == 200
    token = (await db_session.scalars(select(ApiToken))).one()
    assert token.last_used_at is not None

    for bad in ({}, {"X-API-Key": "tdmm_nope"}, {"Authorization": "Basic x"}):
        r = await post(rest, bad)
        # On loopback the 401 also says where to sign in (test_oauth_flow).
        assert r.status_code == 401 and r.headers["WWW-Authenticate"].startswith("Bearer")
        assert r.json()["code"] == "unauthorized"
    assert (await session.get("/api/auth/me")).status_code == 200
    r = await session.post("/mcp", json=rpc(), headers=ACCEPT)
    assert r.status_code == 401, "a session cookie is not enough"

    token.scopes = ["read"]
    await db_session.commit()
    r = await post(rest, h)
    assert (r.status_code, r.json()["code"]) == (403, "missing_scope")
    assert [a for a, _ in await audits(db_session)] == ["api_key:denied"]
    await db_session.delete(token)
    await db_session.commit()
    assert (await post(rest, h)).status_code == 401


async def test_downgrade_and_revocation_stop_at_once(app, rest, make_user, login_as, db_session):
    user = await make_user("member")
    h = await mint(await login_as(user))
    mid, _ = await make_model(rest, h)
    async with connect(app, h) as client:
        user.role = "viewer"
        await db_session.merge(user)
        await db_session.commit()
        _, error = await call(client, "update_model", model_id=mid, changes={"name": "x"})
        assert (error["status"], error["code"]) == (403, "no_permission")
        action, payload = (await audits(db_session))[-1]
        assert (action, payload["tool"]) == ("api_key:denied", "update_model")

        await db_session.delete((await db_session.scalars(select(ApiToken))).one())
        await db_session.commit()
        with pytest.raises(Exception):  # noqa: B017, PT011 -- the client's own HTTP error
            await client.call_tool("get_model", {"model_id": mid})
        with pytest.raises(Exception):  # noqa: B017, PT011
            await client.call_tool("get_assembly_image", {"version_id": 1})


async def test_rate_limit_and_no_key_in_output_or_log(app, rest, make_key, db_session, caplog):
    caplog.set_level(logging.DEBUG)
    _, h = await make_key()
    token = (await db_session.scalars(select(ApiToken))).one()
    token.rate_limit_per_min = 3
    await db_session.commit()
    seen = [await post(rest, h) for _ in range(5)]
    assert [r.status_code for r in seen].count(429) >= 2
    limited = seen[-1]
    assert limited.json()["code"] == "rate_limited" and limited.headers["Retry-After"]
    for r in seen:
        assert h["X-API-Key"] not in r.text
    assert h["X-API-Key"] not in caplog.text


async def test_host_and_origin(app, rest, make_key, db_session):
    _, h = await make_key()
    origin = "https://models.example.com"
    assert (await post(rest, h, Origin=origin)).status_code == 403, "no public URL set"
    assert (await post(rest, h, Host="anything.example")).status_code == 200

    cfg = await get_server_config(db_session, get_settings())
    await set_server_config(db_session, cfg.model_copy(update={"public_url": origin}))
    host = "models.example.com"
    assert (await post(rest, h, Host=host, Origin=origin)).status_code == 200
    assert (await post(rest, h, Host=host, Origin=f"{origin}:443")).status_code == 200
    assert (await post(rest, h)).status_code == 200, "loopback"
    for bad in ("evil.example", "models.example.com.evil.example", "[", "a@evil.example"):
        assert (await post(rest, h, Host=bad)).status_code == 421, bad
    for bad in ("http://models.example.com", "https://evil.example", "null", f"{origin}:8443"):
        assert (await post(rest, h, Host=host, Origin=bad)).status_code == 403, bad


async def test_body_limit(app, rest, make_key):
    _, h = await make_key()
    headers = {**h, **ACCEPT, "Content-Type": "application/json"}
    big = b" " * (2 * 1024 * 1024 + 1)

    async def chunks():
        yield big

    assert (await rest.post("/mcp", content=big, headers=headers)).status_code == 413
    assert (await rest.post("/mcp", content=chunks(), headers=headers)).status_code == 413


async def test_mcp_is_not_the_spa(migrated_db, redis_url, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>spa</html>")
    monkeypatch.setenv("STATIC_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
            assert (await c.get("/mcp")).status_code == 401
            assert (await c.get("/mcp/x")).status_code == 404
            r = await c.get("/mcp/")
            assert r.status_code == 404 and "spa" not in r.text
            assert "spa" in (await c.get("/mcpx")).text
    finally:
        get_settings.cache_clear()


async def test_get_and_delete_are_405(app, rest, make_key):
    _, h = await make_key()
    for method in ("GET", "DELETE"):
        for version in VERSIONS:
            r = await rest.request(
                method, "/mcp", headers={**h, **ACCEPT, "MCP-Protocol-Version": version}
            )
            assert r.status_code == 405, (method, version, r.text)


async def test_lifespan_can_run_twice():
    endpoint = create_app().state.mcp
    for _ in range(2):
        async with endpoint.run():
            pass


def test_a_long_list_of_an_answer_is_cut_with_its_total():
    paths = [f"{i}" + "x" * 1000 for i in range(100)]
    out = json.loads(answers.first_of({"id": 1, "awaiting_paths": paths}, "awaiting_paths"))
    kept = out["awaiting_paths"]
    assert kept == paths[: len(kept)] and 0 < len(kept) < 100
    assert out["awaiting_paths_total"] == 100 and len(json.dumps(out)) <= 50_000


async def test_guide_errors_say_what_to_do(app, rest, make_key):
    _, h = await make_key()
    _, vid = await make_model(rest, h)
    async with connect(app, h) as client:
        _, error = await call(client, "get_assembly_guide", version_id=vid)
        assert "update_assembly_guide" in error["next"]
        bad = {"operations": [{"op": "nope"}]}
        _, error = await call(
            client, "update_assembly_guide", version_id=vid, changes=bad, expected_version=0
        )
        assert error["next"].startswith("nothing was saved")
