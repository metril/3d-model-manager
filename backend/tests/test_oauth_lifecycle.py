"""What ends or pauses a connection, who sees it, and the sweep."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.models import OAuthGrant, OAuthToken, Session, User
from app.models.enums import UserRole
from app.services import oauth
from app.tasks.auth import sweep_ephemeral
from tests.auth_fixtures import DEFAULT_PASSWORD
from tests.oauth_helpers import (  # noqa: F401  (fixtures)
    ORIGIN,
    configure,
    documents,
    make_flow,
    pkce,
    public_url,
)
from tests.test_mcp import app  # noqa: F401, F811  (fixture)
from tests.test_oauth_tokens import _mcp

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.mark.parametrize("how", ["password", "reset", "deactivate", "delete"])
async def test_ends_a_connection(make_flow, db_session, how):
    user, flow = await make_flow()
    tokens = await flow.connect()
    pending, verifier = await flow.code()
    _, admin = await make_flow("admin")
    url = f"/api/admin/users/{user.id}"
    if how == "password":
        r = await flow.browser.post(
            "/api/auth/password",
            json={"current_password": DEFAULT_PASSWORD, "new_password": "another long one"},
        )
    elif how == "reset":
        r = await admin.browser.post(f"{url}/password", json={"new_password": "another long one"})
    elif how == "deactivate":
        r = await admin.browser.patch(url, json={"is_active": False})
    else:
        r = await admin.browser.delete(url)
    assert r.status_code < 300, r.text
    assert await _mcp(flow, tokens) == 401
    assert (await flow.refresh(tokens["refresh_token"])).json()["error"] == "invalid_grant"
    assert (await flow.token(**flow.code_form(pending, verifier))).status_code == 400
    assert await db_session.scalar(select(OAuthGrant)) is None


@pytest.mark.parametrize("how", ["password", "reset", "deactivate", "delete"])
async def test_an_approval_in_progress_does_not_survive(make_flow, db_session, monkeypatch, how):
    user, flow = await make_flow()
    _, elsewhere = await make_flow(user=user)  # the same person, signed in again
    _, admin = await make_flow("admin")
    request_id = await flow.start(pkce()[1])
    nonce = (await flow.show(request_id)).json()["nonce"]
    paused, resume = asyncio.Event(), asyncio.Event()
    real = oauth.create_grant

    async def late(*args, **kwargs):
        paused.set()
        await resume.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(oauth, "create_grant", late)
    deciding = asyncio.create_task(flow.decide(request_id, nonce))
    await asyncio.wait_for(paused.wait(), 10)
    url = f"/api/admin/users/{user.id}"
    if how == "password":
        r = await elsewhere.browser.post(
            "/api/auth/password",
            json={"current_password": DEFAULT_PASSWORD, "new_password": "another long one"},
        )
    elif how == "reset":
        r = await admin.browser.post(f"{url}/password", json={"new_password": "another long one"})
    elif how == "deactivate":
        r = await admin.browser.patch(url, json={"is_active": False})
    else:
        r = await admin.browser.delete(url)
    assert r.status_code < 300, r.text
    resume.set()
    assert (await deciding).status_code == 401
    assert await db_session.scalar(select(OAuthGrant)) is None


@pytest.mark.parametrize("how", ["signed_out", "deactivated"])
async def test_the_exchange_checks_the_sign_in_again(make_flow, db_session, how):
    user, flow = await make_flow()
    code, verifier = await flow.code()
    if how == "signed_out":
        await db_session.execute(delete(Session).where(Session.user_id == user.id))
    else:  # without the removal that the admin route also does
        await db_session.execute(update(User).where(User.id == user.id).values(is_active=False))
    await db_session.commit()
    r = await flow.token(**flow.code_form(code, verifier))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert await db_session.scalar(select(OAuthGrant)) is None


async def test_without_redis(make_flow, monkeypatch):
    from app.services.redis_pool import get_async_redis

    _, flow = await make_flow()
    request_id = await flow.start(pkce()[1])
    monkeypatch.setattr(
        oauth, "get_async_redis", lambda *a, **k: get_async_redis("redis://127.0.0.1:1/0")
    )
    r = await flow.authorize(pkce()[1])
    assert r.status_code == 503 and "text/html" in r.headers["content-type"]
    r = await flow.show(request_id)
    assert r.status_code == 503 and r.json()["detail"]
    assert (await flow.decide(request_id, "x")).status_code == 503


async def test_role_change_applies_at_once(make_flow, db_session):
    user, flow = await make_flow()
    tokens = await flow.connect()
    user.role = UserRole.VIEWER
    await db_session.commit()
    assert await _mcp(flow, tokens) == 200  # reading stays
    assert (await flow.refresh(tokens["refresh_token"])).status_code == 200


async def test_switch_and_public_url(make_flow, db_session):
    _, flow = await make_flow()
    tokens = await flow.connect()
    await configure(db_session, mcp_oauth_enabled=False)
    assert await _mcp(flow, tokens) == 401
    r = await flow.refresh(tokens["refresh_token"])
    assert r.status_code == 503 and r.json()["error"] == "temporarily_unavailable"
    assert (await flow.authorize(pkce()[1])).status_code == 404
    assert (await flow.show("x")).status_code == 404
    await configure(db_session, mcp_oauth_enabled=True)
    assert await _mcp(flow, tokens) == 200  # paused, not removed

    await configure(db_session, public_url="https://moved.test")
    moved = {"Host": "moved.test"}
    r = await flow.anon.post(
        "/mcp", json={}, headers={**moved, "Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert r.status_code == 401
    r = await flow.anon.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": "https://client.example/oauth/client.json",
        },
        headers=moved,
    )
    assert r.json()["error"] == "invalid_grant"


async def test_listing_and_removing(make_flow):
    user, flow = await make_flow()
    _, other = await make_flow()
    _, admin = await make_flow("admin")
    tokens = await flow.connect()
    await flow.code()  # approved but never exchanged: not listed
    [mine] = (await flow.browser.get("/api/settings/connections")).json()
    assert mine["client_host"] == "client.example" and mine["client_name"] == "Test Tool"
    assert mine["scopes"] == ["library"] and mine["mine"] is True and mine["username"] is None
    assert (await other.browser.get("/api/settings/connections")).json() == []
    [seen] = (await admin.browser.get("/api/settings/connections")).json()
    assert seen["username"] == user.username and seen["mine"] is False

    url = f"/api/settings/connections/{mine['id']}"
    assert (await other.browser.delete(url)).status_code == 404
    assert await _mcp(flow, tokens) == 200
    assert (await admin.browser.delete(url)).status_code == 204
    assert await _mcp(flow, tokens) == 401
    assert (await flow.browser.delete(url)).status_code == 404


async def test_sweep(make_flow, db_session):
    _, flow = await make_flow()
    tokens = await flow.connect()
    (await flow.refresh(tokens["refresh_token"])).raise_for_status()
    await flow.code()
    long_ago = datetime.now(UTC) - timedelta(days=31)
    await db_session.execute(
        update(OAuthGrant).where(OAuthGrant.activated_at.is_(None)).values(expires_at=long_ago)
    )
    await db_session.execute(
        update(OAuthToken).where(OAuthToken.kind == "access").values(expires_at=long_ago)
    )
    await db_session.execute(
        update(OAuthToken).where(OAuthToken.kind == "code").values(expires_at=long_ago)
    )
    await db_session.commit()
    sweep_ephemeral()
    db_session.expire_all()
    assert len((await db_session.scalars(select(OAuthGrant))).all()) == 1
    left = (await db_session.scalars(select(OAuthToken))).all()
    # The used code and refresh token are still remembered.
    assert sorted((t.kind, t.used_at is not None) for t in left) == [
        ("code", True),
        ("refresh", False),
        ("refresh", True),
    ]
