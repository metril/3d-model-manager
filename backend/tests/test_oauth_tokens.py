"""Codes, access and refresh tokens: single use, rotation, reuse."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.models import AuditLog, OAuthGrant, OAuthToken
from app.services import oauth
from tests.oauth_helpers import (  # noqa: F401  (fixtures)
    ORIGIN,
    documents,
    make_flow,
    public_url,
)
from tests.test_mcp import app  # noqa: F401, F811  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
def clock(monkeypatch):
    """Call to move the server's time on."""
    offset = [timedelta()]
    monkeypatch.setattr(oauth, "_now", lambda: datetime.now(UTC) + offset[0])

    def advance(**kw) -> None:
        offset[0] += timedelta(**kw)

    return advance


async def _count(db, model) -> int:
    return len((await db.scalars(select(model))).all())


def _bearer(tokens) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _mcp(flow, tokens) -> int:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {**_bearer(tokens), "Accept": "application/json, text/event-stream"}
    return (await flow.anon.post("/mcp", json=body, headers=headers)).status_code


@pytest.mark.parametrize(
    "change",
    [
        {"code_verifier": "a" * 43},
        {"client_id": "https://other.example/c.json"},
        {"redirect_uri": "http://127.0.0.1:1/callback"},
    ],
)
async def test_a_code_gets_one_try(make_flow, db_session, change):
    _, flow = await make_flow()
    code, verifier = await flow.code()
    r = await flow.token(**flow.code_form(code, verifier, **change))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    r = await flow.token(**flow.code_form(code, verifier))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert await _count(db_session, OAuthGrant) == 0


@pytest.mark.parametrize(
    "change", [{"code_verifier": ""}, {"code_verifier": "short"}, {"client_id": ""}, {"code": ""}]
)
async def test_a_malformed_request_keeps_the_code(make_flow, change):
    _, flow = await make_flow()
    code, verifier = await flow.code()
    r = await flow.token(**{**flow.code_form(code, verifier), **change})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    form = flow.code_form(code, verifier)
    del form["redirect_uri"]  # optional
    assert (await flow.token(**form)).status_code == 200


async def test_junk_from_one_address_stops_nobody_else(make_flow, monkeypatch):
    from app.api import oauth as routes

    monkeypatch.setattr(routes, "TOKEN_FAILURES_PER_MIN", 2)
    _, flow = await make_flow()
    code, verifier = await flow.code()
    junk = [(await flow.refresh("tdmm_rt_junk")).status_code for _ in range(4)]
    assert junk == [400, 400, 429, 429]
    tokens = (await flow.token(**flow.code_form(code, verifier))).json()
    assert (await flow.refresh(tokens["refresh_token"])).status_code == 200


async def test_each_connection_has_its_own_limit(make_flow, monkeypatch):
    _, flow = await make_flow()
    one, two = await flow.connect(), await flow.connect()
    monkeypatch.setattr(oauth, "TOKEN_PER_GRANT_PER_MIN", 2)
    # The code exchange was each connection's first call.
    r = await flow.refresh(one["refresh_token"])
    assert r.status_code == 200
    limited = await flow.refresh(r.json()["refresh_token"])
    assert limited.status_code == 429 and limited.headers["retry-after"]
    assert (await flow.refresh(two["refresh_token"])).status_code == 200


async def test_code_target_expiry_and_replay(make_flow, db_session, clock):
    _, flow = await make_flow()
    code, verifier = await flow.code()
    r = await flow.token(**flow.code_form(code, verifier, resource="https://other.test/mcp"))
    assert r.json()["error"] == "invalid_target"
    clock(seconds=61)
    r = await flow.token(**flow.code_form(code, verifier))
    assert r.json()["error"] == "invalid_grant"

    code, verifier = await flow.code()
    tokens = (await flow.token(**flow.code_form(code, verifier))).json()
    assert await _mcp(flow, tokens) == 200
    r = await flow.token(**flow.code_form(code, verifier))
    assert r.json()["error"] == "invalid_grant"
    assert await _mcp(flow, tokens) == 401
    assert await _count(db_session, OAuthGrant) == 0
    assert "oauth:reuse_detected" in (await db_session.scalars(select(AuditLog.action))).all()


async def test_rotation_and_reuse(make_flow, db_session, clock):
    _, flow = await make_flow()
    first = await flow.connect()
    a, b = await asyncio.gather(
        flow.refresh(first["refresh_token"]), flow.refresh(first["refresh_token"])
    )
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    second = a.json()
    assert second["refresh_token"] == b.json()["refresh_token"] != first["refresh_token"]
    assert await _mcp(flow, second) == 200 == await _mcp(flow, b.json())
    r = await flow.refresh(second["refresh_token"], scope="library profiles")
    assert r.json()["error"] == "invalid_scope"
    r = await flow.token(
        grant_type="refresh_token",
        refresh_token=second["refresh_token"],
        client_id="https://other.example/c.json",
    )
    assert r.json()["error"] == "invalid_grant"
    third = (await flow.refresh(second["refresh_token"])).json()

    clock(seconds=31)
    r = await flow.refresh(first["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert await _mcp(flow, third) == 401
    assert (await flow.refresh(third["refresh_token"])).json()["error"] == "invalid_grant"
    assert await _count(db_session, OAuthToken) == 0


async def test_lifetimes(make_flow, clock):
    _, flow = await make_flow()
    tokens = await flow.connect()
    assert tokens["expires_in"] == 3600
    clock(hours=1, seconds=1)
    assert await _mcp(flow, tokens) == 401
    for _ in range(2):  # each use renews the 90 days
        clock(days=80)
        tokens = (await flow.refresh(tokens["refresh_token"])).json()
        assert await _mcp(flow, tokens) == 200
    clock(days=91)
    assert (await flow.refresh(tokens["refresh_token"])).json()["error"] == "invalid_grant"


async def test_only_hashes_are_kept_and_nothing_is_logged(make_flow, db_session, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    _, flow = await make_flow()
    code, verifier = await flow.code()
    tokens = (await flow.token(**flow.code_form(code, verifier))).json()
    rotated = (await flow.refresh(tokens["refresh_token"])).json()
    secrets = [code, verifier] + [
        t[k] for t in (tokens, rotated) for k in ("access_token", "refresh_token")
    ]
    stored = ""
    for table in ("oauth_tokens", "oauth_grants", "audit_log"):
        stored += str((await db_session.execute(text(f"SELECT * FROM {table}"))).all())
    assert hashlib.sha256(tokens["access_token"].encode()).hexdigest() in stored
    for secret in secrets:
        assert secret not in stored and secret not in caplog.text


async def test_token_endpoint_shape(make_flow, monkeypatch, db_session):
    from tests.assembly_helpers import mint

    _, flow = await make_flow()
    key = (await mint(flow.browser))["X-API-Key"]
    assert (await flow.refresh(key)).json()["error"] == "invalid_grant"
    assert (await flow.token(grant_type="password")).json()["error"] == "unsupported_grant_type"
    r = await flow.anon.post("/oauth/token", json={"grant_type": "refresh_token"})
    assert r.json()["error"] == "invalid_request"
    r = await flow.token(grant_type="refresh_token", refresh_token="x" * 9000)
    assert r.status_code == 413
    r = await flow.anon.post(
        "/oauth/token",
        content="grant_type=refresh_token&refresh_token=a&refresh_token=b",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.json()["error"] == "invalid_request" and r.headers["cache-control"] == "no-store"


async def test_access_token_is_for_mcp_only(make_flow):
    _, flow = await make_flow()
    tokens = await flow.connect()
    for path in (
        "/api/models",
        "/api/settings/connections",
        "/api/ext/v2/library/models",
        "/api/ext/v2/printers",
    ):
        assert (await flow.anon.get(path, headers=_bearer(tokens))).status_code == 401, path
    r = await flow.anon.post("/api/ext/collections", json={}, headers=_bearer(tokens))
    assert r.status_code in (401, 403)
    r = await flow.anon.post("/mcp", json={}, headers={"X-API-Key": tokens["access_token"]})
    assert r.status_code == 401
    # A refresh token is not an access token.
    r = await flow.anon.post(
        "/mcp", json={}, headers={"Authorization": f"Bearer {tokens['refresh_token']}"}
    )
    assert r.status_code == 401


async def test_revoke(make_flow, db_session):
    _, flow = await make_flow()
    tokens = await flow.connect()
    anon = flow.anon
    r = await anon.post("/oauth/revoke", data={"token": "unknown"})
    assert r.status_code == 200
    r = await anon.post(
        "/oauth/revoke", data={"token": tokens["refresh_token"], "client_id": "https://x.test/c"}
    )
    assert r.status_code == 200 and await _mcp(flow, tokens) == 200
    r = await anon.post("/oauth/revoke", data={"token": tokens["access_token"]})
    assert r.status_code == 200 and await _mcp(flow, tokens) == 401
    assert (await flow.refresh(tokens["refresh_token"])).json()["error"] == "invalid_grant"
    assert await _count(db_session, OAuthGrant) == 0
    assert "oauth:disconnect" in (await db_session.scalars(select(AuditLog.action))).all()
