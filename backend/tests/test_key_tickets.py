"""An AI connected with an API key has no key to put in a request: every tool
that hands one out gives a ticket, good only while the key is."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import ApiToken, User
from app.services import api_tokens, transfer_tickets
from tests.test_mcp import app, connect, rest  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
def keyed(make_user, login_as):
    async def make(**more):
        user = await make_user("admin")
        session = await login_as(user)
        body = {"label": "k", "scopes": ["library", "inventory"]} | more
        r = await session.post("/api/settings/api-keys", json=body)
        assert r.status_code == 201, r.text
        return user, session, r.json()["id"], {"X-API-Key": r.json()["key"]}

    return make


async def _asked(client, tool: str, **args) -> dict:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


async def _transfers(client) -> list[tuple[str, str, dict, bytes]]:
    """``(method, url, headers, body)`` of an upload and a download."""
    model = await _asked(client, "create_model", model={"name": "Panel"})
    vid = model["current_version_id"]
    up = await _asked(client, "get_upload_instructions", version_id=vid, path="a.scad")
    return vid, up


async def test_every_request_works_as_given(app, rest, keyed):  # noqa: F811
    _, _, _, h = await keyed()
    async with connect(app, h) as client:
        vid, up = await _transfers(client)
        r = await rest.put(up["url"], content=b"cube(1);", headers=up["headers"])
        assert r.status_code == 201, r.text
        link = await _asked(client, "get_download_url", file_id=r.json()["file_id"])
        r = await rest.get(link["url"], headers=link["headers"])
        assert r.content == b"cube(1);"

        put = await _asked(client, "get_hardware_import_upload", filename="l.txt")
        r = await rest.post(put["url"], content=b"M3x8 socket head\n", headers=put["headers"])
        assert r.status_code == 202, r.text
        screw = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}
        added = await _asked(client, "add_hardware", hardware_list={"items": [{"spec": screw}]})
        part = added["results"][0]["id"]
        cad = await _asked(client, "get_hardware_cad_upload", hardware_id=part, filename="a.txt")
        r = await rest.put(cad["url"], content=b"a", headers=cad["headers"])
        assert r.status_code == 200, r.text
        found = await _asked(client, "get_hardware", parts=[part])
        assert "<your key>" not in str(found)
        [one] = found["parts"]
        shape = one["cad"]["stl"]
        r = await rest.get(shape["url"], headers={"Authorization": shape["authorization"]})
        assert r.status_code == 200, r.text
        [file] = one["files"]
        get = await _asked(client, "get_hardware_file", hardware_id=part, file_id=file["id"])
        r = await rest.get(get["url"], headers=get["headers"])
        assert r.content == b"a"
        for tool in (await client.list_tools()).tools:
            assert "<your key>" not in tool.description, tool.name


def _status(rest, up):  # noqa: F811
    return rest.put(up["url"], content=b"x", headers=up["headers"])


@pytest.mark.parametrize("end", ["revoked", "rotated", "expired", "owner", "scope", "kind"])
async def test_a_ticket_ends_with_its_key(app, rest, keyed, db_session, end):  # noqa: F811
    user, session, key_id, h = await keyed()
    async with connect(app, h) as client:
        _, up = await _transfers(client)
    ticket = up["headers"]["Authorization"]
    assert ticket.startswith(f"Bearer {transfer_tickets.PREFIX}k{key_id}.")
    key = await db_session.scalar(select(ApiToken).where(ApiToken.id == key_id))
    if end == "revoked":
        r = await session.delete(f"/api/settings/api-keys/{key_id}")
        assert r.status_code == 204
    elif end == "rotated":
        r = await session.post(f"/api/settings/api-keys/{key_id}/rotate")
        assert r.status_code == 200, r.text
    elif end == "expired":
        key.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    elif end == "owner":
        (await db_session.get(User, user.id)).is_active = False
    elif end == "scope":
        key.scopes = ["read"]
    else:  # the same number as a sign-in's
        up["headers"]["Authorization"] = ticket.replace(f"_k{key_id}.", f"_g{key_id}.")
    await db_session.commit()
    r = await _status(rest, up)
    assert r.status_code == (403 if end == "scope" else 401), r.text


async def test_a_ticket_counts_against_the_key(app, rest, keyed, db_session):  # noqa: F811
    _, _, key_id, h = await keyed()
    async with connect(app, h) as client:
        _, up = await _transfers(client)
    key = await db_session.get(ApiToken, key_id)
    key.rate_limit_per_min = 1
    await db_session.commit()
    r = await _status(rest, up)
    assert r.status_code == 429, r.text


async def test_a_ticket_never_outdoes_the_key(app, rest, keyed):  # noqa: F811
    _, _, _, h = await keyed()
    async with connect(app, h) as client:
        vid, up = await _transfers(client)
    for method, url in (
        ("GET", up["url"].split("/versions/")[0] + "/models"),
        ("PUT", up["url"].replace("a.scad", "b.scad")),
    ):
        r = await rest.request(method, url, content=b"x", headers=up["headers"])
        assert r.status_code == 401, (method, url, r.text)


async def test_a_ticket_carries_only_the_library_and_the_areas(
    app,  # noqa: F811
    rest,  # noqa: F811
    keyed,
    monkeypatch,
):
    _, _, _, h = await keyed(scopes=list(api_tokens.SCOPES))
    async with connect(app, h) as client:
        _, up = await _transfers(client)
    seen = []
    real = transfer_tickets.authenticate

    async def authenticate(*args):
        auth = await real(*args)
        seen.append(auth.ctx.perms)
        return auth

    monkeypatch.setattr(transfer_tickets, "authenticate", authenticate)
    r = await _status(rest, up)
    assert r.status_code == 201, r.text
    assert seen == [{"inventory:write", "library:write"}]
