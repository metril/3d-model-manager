"""A signed-in connection on ``/mcp``, and the tickets it sends files with."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.mcp_tools import inventory as mcp_inventory
from app.models import AuditLog, File, OAuthGrant, SliceJob
from app.models.enums import UserRole
from app.services import file_ops, mcp_guard, slice_jobs, transfer_tickets
from app.tasks import slicing
from tests.assembly_helpers import BASE
from tests.oauth_helpers import (  # noqa: F401  (fixtures)
    ORIGIN,
    RESOURCE,
    documents,
    make_flow,
    public_url,
)
from tests.server_helpers import set_server
from tests.test_mcp import READ_TOOLS, WRITE_TOOLS, app, call, connect  # noqa: F401
from tests.test_queue_api import _recipe

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
def mcp_url(monkeypatch):
    monkeypatch.setattr("tests.test_mcp.URL", RESOURCE)


async def _audit(db) -> list[tuple[str, dict]]:
    rows = await db.scalars(select(AuditLog).order_by(AuditLog.id))
    return [(r.action, r.payload) for r in rows]


async def test_connection_uses_the_tools_and_transfers(
    app, make_flow, mcp_url, db_session, monkeypatch
):
    origins = []
    real = mcp_guard.over_mcp
    monkeypatch.setattr(mcp_guard, "over_mcp", lambda o: origins.append(o) or real(o))
    user, flow = await make_flow()
    tokens = await flow.connect()
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    grant = await db_session.scalar(select(OAuthGrant))
    async with connect(app, h) as client:
        assert {t.name for t in (await client.list_tools()).tools} == READ_TOOLS | set(WRITE_TOOLS)
        model, error = await call(client, "create_model", model={"name": "Panel"})
        assert error is None
        vid = model["current_version_id"]
        how, _ = await call(client, "get_upload_instructions", version_id=vid, path="a b&c.scad")
        ticket = how["headers"]["Authorization"]
        assert ticket.startswith("Bearer tdmm_tk_") and "tdmm_tk_" not in how["url"]

        anon = flow.anon
        # Good for this path, method and route only.
        other = how["url"].replace("a%20b%26c", "other")
        for method, url in (
            ("PUT", other),
            ("PUT", how["url"].replace(f"/versions/{vid}/", f"/versions/{vid + 1}/")),
            ("GET", f"{ORIGIN}{BASE}/versions/{vid}"),
            ("GET", f"{ORIGIN}{BASE}/models"),
            ("PATCH", f"{ORIGIN}{BASE}/models/{model['id']}"),
        ):
            r = await anon.request(method, url, content=b"{}", headers=how["headers"])
            assert r.status_code == 401, (method, url, r.text)
        r = await anon.post("/mcp", json={}, headers={"Authorization": ticket})
        assert r.status_code == 401
        r = await anon.put(how["url"], content=b"cube(1);", headers=how["headers"])
        assert r.status_code == 201, r.text
        fid = r.json()["file_id"]
        # Marked like a key's upload.
        assert (await db_session.get(File, fid)).source_meta == {"ai_made": "upload"}
        r = await anon.put(how["url"], content=b"cube(2);", headers=how["headers"])
        assert r.status_code == 409  # a reused ticket cannot overwrite

        link, _ = await call(client, "get_download_url", file_id=fid)
        r = await anon.get(link["url"], headers=link["headers"])
        assert r.content == b"cube(1);"
        r = await anon.get(f"{ORIGIN}{BASE}/files/{fid + 1}/content", headers=link["headers"])
        assert r.status_code == 401
        forged = link["headers"]["Authorization"][:-2] + "xx"
        r = await anon.get(link["url"], headers={"Authorization": forged})
        assert r.status_code == 401

        real_time = transfer_tickets.time.time
        monkeypatch.setattr(transfer_tickets.time, "time", lambda: real_time() + 601)
        assert (await anon.get(link["url"], headers=link["headers"])).status_code == 401
        monkeypatch.setattr(transfer_tickets.time, "time", real_time)

        (await flow.browser.delete(f"/api/settings/connections/{grant.id}")).raise_for_status()
        assert (await anon.get(link["url"], headers=link["headers"])).status_code == 401
        assert (await anon.post("/mcp", json={}, headers=h)).status_code == 401

    assert origins and {(o.via, o.via_id, o.via_label) for o in origins} == {
        ("connection", grant.id, "client.example")
    }
    rows = await _audit(db_session)
    actions = [a for a, _ in rows]
    assert "oauth:mcp" in actions and "oauth:put" in actions
    assert not [a for a in actions if a.startswith("api_key:")]
    payload = next(p for a, p in rows if a == "oauth:mcp")
    assert payload["connection_id"] == grant.id and payload["client_host"] == "client.example"


async def test_removed_during_an_upload(app, make_flow, mcp_url, db_session):
    _, flow = await make_flow()
    tokens = await flow.connect()
    async with connect(app, {"Authorization": f"Bearer {tokens['access_token']}"}) as client:
        model, _ = await call(client, "create_model", model={"name": "Slow"})
        vid = model["current_version_id"]
        how, _ = await call(client, "get_upload_instructions", version_id=vid, path="s.scad")
    grant = await db_session.scalar(select(OAuthGrant))

    async def body():
        yield b"cube("
        r = await flow.browser.delete(f"/api/settings/connections/{grant.id}")
        assert r.status_code == 204
        yield b"1);"

    r = await flow.anon.put(how["url"], content=body(), headers=how["headers"])
    assert r.status_code == 401, r.text


async def test_downgraded_owner_keeps_reading(app, make_flow, mcp_url, db_session):
    user, flow = await make_flow()
    tokens = await flow.connect()
    user.role = UserRole.VIEWER
    await db_session.commit()
    async with connect(app, {"Authorization": f"Bearer {tokens['access_token']}"}) as client:
        assert (await call(client, "list_tags"))[1] is None
        _, error = await call(client, "create_model", model={"name": "no"})
        assert error["status"] == 403
    assert "oauth:denied" in [a for a, _ in await _audit(db_session)]


async def test_rate_limit_is_per_connection(app, make_flow, monkeypatch):
    from app.services import oauth

    monkeypatch.setattr(oauth, "RATE_PER_MIN", 1)
    _, flow = await make_flow()
    tokens = await flow.connect()
    h = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Accept": "application/json, text/event-stream",
    }
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    codes = [(await flow.anon.post("/mcp", json=body, headers=h)).status_code for _ in range(2)]
    assert codes == [200, 429]


async def test_an_existing_connection_gains_no_area(app, make_flow, mcp_url):
    _, flow = await make_flow()
    tokens = await flow.connect()
    wider = "library profiles inventory slice files"
    r = await flow.refresh(tokens["refresh_token"], scope=wider)
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"
    r = await flow.refresh(tokens["refresh_token"])
    assert r.status_code == 200 and r.json()["scope"] == "library"
    async with connect(app, {"Authorization": f"Bearer {r.json()['access_token']}"}) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == READ_TOOLS | set(WRITE_TOOLS) and len(names) == 26


async def test_keys_and_connections_share_the_limits_and_name_the_tool(
    app, make_flow, mcp_url, db_session, monkeypatch
):
    monkeypatch.setattr(mcp_inventory, "MAX_NEW_PER_HOUR", 1)
    monkeypatch.setattr(file_ops, "MAX_COPIES_PER_HOUR", 1)
    monkeypatch.setattr(slice_jobs, "MCP_MAX_ACTIVE", 1)
    monkeypatch.setattr(slicing.slice_job, "apply_async", lambda *a, **k: None)
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    scopes = ("library", "inventory", "slice", "files")
    user, flow = await make_flow()
    tokens = await flow.connect(scopes=scopes, scope=" ".join(scopes))
    by_connection = {"Authorization": f"Bearer {tokens['access_token']}"}
    made = await flow.browser.post(
        "/api/settings/api-keys", json={"label": "k", "scopes": list(scopes)}
    )
    by_key = {"X-API-Key": made.json()["key"]}
    recipe = await _recipe(db_session)

    async with connect(app, by_connection) as client:
        model, _ = await call(client, "create_model", model={"name": "Both"})
        how, _ = await call(
            client, "get_upload_instructions", version_id=model["current_version_id"], path="a.stl"
        )
        r = await flow.anon.put(how["url"], content=b"solid a", headers=how["headers"])
        fid = r.json()["file_id"]
        slicing_args = {"file_id": fid, "recipe_id": recipe.id}
        _, err = await call(client, "start_slice", **slicing_args)
        assert err is None, err
        _, err = await call(client, "create_material", material={"name": "one"})
        assert err is None, err
        _, err = await call(client, "copy_file", file_id=fid, path="b.stl")
        assert err is None, err
    job = await db_session.scalar(select(SliceJob))
    assert (job.via, job.via_label) == ("connection", "client.example")

    async with connect(app, by_key) as client:
        for tool, args in (
            ("start_slice", slicing_args),
            ("create_material", {"material": {"name": "two"}}),
            ("copy_file", {"file_id": fid, "path": "c.stl"}),
        ):
            _, err = await call(client, tool, **args)
            assert err["status"] == 429, (tool, err)
