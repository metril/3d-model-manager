"""Discovery, authorize, consent and the whole flow with the SDK's client."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import warnings
from urllib.parse import urlencode

import httpx2
import pytest
from mcp.client.auth import OAuthClientProvider
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
from sqlalchemy import select

from app.config import get_settings
from app.models import AuditLog, OAuthGrant
from app.services import api_tokens
from tests.oauth_helpers import (  # noqa: F401  (fixtures)
    CLIENT_ID,
    ORIGIN,
    REDIRECT,
    RESOURCE,
    authorize_params,
    configure,
    documents,
    make_flow,
    pkce,
    public_url,
    query_of,
)
from tests.test_mcp import app  # noqa: F401, F811  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def test_discovery(make_flow, monkeypatch):
    _, flow = await make_flow()
    for path in (
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
    ):
        prm = (await flow.anon.get(path)).json()
        assert prm["resource"] == RESOURCE and prm["authorization_servers"] == [ORIGIN]
        assert prm["scopes_supported"] == ["library", "profiles", "inventory", "slice", "files"]
    asm = (await flow.anon.get("/.well-known/oauth-authorization-server")).json()
    assert asm["issuer"] == ORIGIN and asm["token_endpoint"] == f"{ORIGIN}/oauth/token"
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["client_id_metadata_document_supported"] is True
    assert asm["authorization_response_iss_parameter_supported"] is True
    assert "registration_endpoint" not in asm

    r = await flow.anon.post("/mcp", json={})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp", '
        'scope="library profiles inventory slice files"'
    )
    r = await flow.anon.post("/mcp", json={}, headers={"Authorization": "Bearer tdmm_at_nope"})
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]
    monkeypatch.setattr(api_tokens, "MCP_AREAS", frozenset({"slice", "profiles"}))
    prm = (await flow.anon.get("/.well-known/oauth-protected-resource")).json()
    assert prm["scopes_supported"] == ["library", "profiles", "slice"]


@pytest.mark.parametrize(
    "public,enabled,host,offered,status",
    [
        (ORIGIN, True, "models.test", True, "ready"),
        (ORIGIN, True, "MODELS.test:443", True, "ready"),
        (ORIGIN, True, "evil.test", False, "ready"),
        (ORIGIN, True, "localhost", False, "ready"),
        (ORIGIN, True, "models.test:8443", False, "ready"),
        (ORIGIN, False, "models.test", False, "off"),
        ("http://models.test", True, "models.test", False, "needs_https_public_url"),
        (f"{ORIGIN}/app", True, "models.test", False, "public_url_has_path"),
        (None, True, "localhost:8000", True, "local_only"),
        (None, True, "[::1]", True, "local_only"),
        (None, True, "models.test", False, "local_only"),
        (None, True, "localhost.evil.test", False, "local_only"),
    ],
)
async def test_where_sign_in_is_offered(
    make_flow, db_session, public, enabled, host, offered, status
):
    _, flow = await make_flow("admin")
    await configure(db_session, public_url=public, mcp_oauth_enabled=enabled)
    r = await flow.anon.get("/.well-known/oauth-authorization-server", headers={"Host": host})
    assert r.status_code == (200 if offered else 404), r.text
    if offered and public is None:
        assert r.json()["issuer"] == f"http://{host}"
    out = await flow.browser.get("/api/settings/server")
    if out.status_code == 200:  # the session cookie is lost when the scheme changes
        assert out.json()["mcp_oauth_status"] == status
        assert out.json()["config"]["mcp_oauth_enabled"] is enabled


@pytest.mark.parametrize(
    "change",
    [
        {"code_challenge_method": None},
        {"code_challenge_method": "plain"},
        {"code_challenge": "short"},
        {"code_challenge": None},
        {"response_type": "token"},
        {"resource": "https://other.test/mcp"},
        {"resource": f"{ORIGIN}/api"},
        {"scope": "profiles"},
        {"redirect_uri": "cursor://callback"},
        {"redirect_uri": "http://client.example/cb"},
        {"redirect_uri": "https://user@client.example/cb"},
        {"redirect_uri": "https://client.example/cb#x"},
        {"client_id": "http://client.example/c.json"},
        {"client_id": "https://client.example/"},
        {"client_id": "https://client.example/a/../c.json"},
        {"client_id": "https://client.example:8443/c.json"},
        {"state": "x" * 9000},
    ],
)
async def test_authorize_refuses_without_redirecting(make_flow, documents, change):
    _, flow = await make_flow()
    r = await flow.authorize(pkce()[1], **change)
    assert r.status_code == 400 and "location" not in r.headers
    assert "evil" not in r.text and documents.requests == []


async def test_authorize_repeated_parameter_and_rate_limit(make_flow, monkeypatch):
    from app.api import oauth as routes

    _, flow = await make_flow()
    query = urlencode(authorize_params(pkce()[1]))
    r = await flow.anon.get(f"/oauth/authorize?{query}&redirect_uri=https://evil.test/")
    assert r.status_code == 400
    monkeypatch.setattr(routes, "AUTHORIZE_PER_MIN", 0)
    assert (await flow.authorize(pkce()[1])).status_code == 429


@pytest.mark.parametrize(
    "uri",
    [
        "https://client.example/cb/x",
        "https://client.example/cbx",
        "https://client.example:8443/cb",
        "https://client.example.evil.test/cb",
        "https://client.example/cb?x=1",
        "http://localhost/callback",
        "http://127.0.0.1/callback/x",
    ],
)
async def test_redirect_must_be_registered(make_flow, uri):
    _, flow = await make_flow()
    request_id = await flow.start(pkce()[1], redirect_uri=uri)
    r = await flow.show(request_id)
    assert r.status_code == 502, r.text
    assert (await flow.decide(request_id, "x")).status_code in (403, 404)


async def test_consent_screen_and_decision(make_flow, documents, db_session):
    documents.add(client_name="<b>Evil</b> \u202eClaude\u0000 " + "x" * 300)
    user, flow = await make_flow()
    _, other = await make_flow()
    request_id = await flow.start(pkce()[1])
    assert documents.requests == []  # nothing is fetched before someone signs in
    assert (await flow.anon.get(f"/api/oauth/requests/{request_id}")).status_code == 401
    assert (await flow.anon.get("/api/oauth/requests/nope")).status_code == 401
    assert (await flow.show("nope")).status_code == 404
    await flow.decide(request_id, "x")
    assert (await flow.show(f"{request_id}:done")).status_code == 404
    shown = (await flow.show(request_id)).json()
    assert shown["client_host"] == "client.example" and shown["redirect_host"] == "127.0.0.1"
    assert shown["loopback"] is True and shown["user"] == {"username": user.username}
    assert (
        shown["client_name"].startswith("<b>Evil</b> Claude x") and len(shown["client_name"]) == 80
    )
    assert shown["areas"] == [
        {"scope": "library", "requested": True, "allowed": True, "required": True}
    ]
    (await flow.show(request_id)).raise_for_status()
    assert len(documents.requests) == 1
    assert await db_session.scalar(select(OAuthGrant)) is None  # never approved by itself

    nonce = shown["nonce"]
    assert (await flow.decide(request_id, "wrong")).status_code == 403
    # Another session's nonce is no good to this one.
    theirs = (await other.show(request_id)).json()["nonce"]
    assert (await flow.decide(request_id, theirs)).status_code == 403
    for headers in ({}, {"Origin": "https://evil.test"}, {"Origin": "null"}):
        assert (await flow.decide(request_id, nonce, headers=headers)).status_code == 403
    r = await flow.browser.post(
        f"/api/oauth/requests/{request_id}/decision",
        content=b"allow=true",
        headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code in (415, 422)
    assert (await flow.decide(request_id, nonce, scopes=[])).status_code == 403

    r = await flow.decide(request_id, nonce, allow=False, scopes=[])
    target = r.json()["redirect_to"]
    assert target.startswith(f"{REDIRECT}?")
    assert query_of(target) == {"error": "access_denied", "state": "0012", "iss": ORIGIN}
    assert (await flow.decide(request_id, nonce)).status_code == 409
    assert (await flow.show(request_id)).status_code == 409
    assert await db_session.scalar(select(OAuthGrant)) is None
    actions = (await db_session.scalars(select(AuditLog.action))).all()
    assert "oauth:deny" in actions


async def test_areas_and_permissions(make_flow, monkeypatch, db_session):
    monkeypatch.setattr(api_tokens, "MCP_AREAS", frozenset({"slice", "profiles", "files"}))
    _, flow = await make_flow()
    asked = "library profiles slice inventory offline_access"
    request_id = await flow.start(pkce()[1], scope=asked)
    shown = (await flow.show(request_id)).json()
    # Offered and asked for only: not ``files`` (not asked), not ``inventory`` (no tools).
    assert [a["scope"] for a in shown["areas"]] == ["library", "profiles", "slice"]
    r = await flow.decide(
        request_id, shown["nonce"], scopes=["library", "profiles", "files", "inventory"]
    )
    assert r.status_code == 200
    grant = await db_session.scalar(select(OAuthGrant))
    assert grant.scopes == ["library", "profiles"]

    _, viewer = await make_flow("viewer")
    request_id = await viewer.start(pkce()[1])
    shown = (await viewer.show(request_id)).json()
    assert shown["areas"][0]["allowed"] is False
    assert (await viewer.decide(request_id, shown["nonce"])).status_code == 403


async def test_enrolment_comes_first(make_flow, db_session):
    from app.services import two_factor

    _, flow = await make_flow()
    request_id = await flow.start(pkce()[1])
    await two_factor.set_require_2fa(db_session, True)
    await db_session.commit()
    two_factor.reset_require_cache()
    r = await flow.show(request_id)
    assert r.status_code == 403 and r.json() == {"detail": "enroll_2fa"}


async def test_consent_page_is_never_framed(make_flow, monkeypatch, tmp_path):
    from app.main import create_app
    from tests.oauth_helpers import client_for

    (tmp_path / "index.html").write_text("<p>app</p>")
    monkeypatch.setenv("STATIC_DIR", str(tmp_path))
    monkeypatch.setenv("TDMM_FRAME_ANCESTORS", "https://ha.example")
    get_settings.cache_clear()
    try:
        async with client_for(create_app()) as c:
            for path in ("/oauth/consent?request=x", "/OAuth/consent", "//oauth/consent/"):
                r = await c.get(f"{ORIGIN}{path}")
                assert r.headers["content-security-policy"] == "frame-ancestors 'none'", path
                assert r.headers["x-frame-options"] == "DENY"
                assert r.headers["referrer-policy"] == "no-referrer"
            assert (await c.get("/oauth/consent")).text == "<p>app</p>"
            for path in ("/oauth/other", "/.well-known/openid-configuration", "/oauth/token"):
                assert (await c.get(path)).status_code in (404, 405), path
    finally:
        get_settings.cache_clear()


async def test_sdk_client_signs_in(app, make_flow, db_session):
    _, flow = await make_flow()
    seen: dict = {}

    class Storage:
        tokens = info = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            self.tokens = tokens

        async def get_client_info(self):
            return self.info

        async def set_client_info(self, info):
            self.info = info

    async def redirect(url: str) -> None:
        r = await flow.anon.get(url)
        assert r.status_code == 302, r.text
        request_id = query_of(r.headers["location"])["request"]
        nonce = (await flow.show(request_id)).json()["nonce"]
        r = await flow.decide(request_id, nonce)
        seen.update(query_of(r.json()["redirect_to"]))

    async def callback() -> AuthorizationCodeResult:
        return AuthorizationCodeResult(code=seen["code"], state=seen["state"], iss=seen["iss"])

    storage = Storage()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        auth = OAuthClientProvider(
            RESOURCE,
            OAuthClientMetadata(redirect_uris=[REDIRECT], client_name="sdk"),
            storage,
            redirect_handler=redirect,
            callback_handler=callback,
            client_metadata_url=CLIENT_ID,
        )
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), auth=auth) as http,
        Client(streamable_http_client(RESOURCE, http_client=http)) as client,
    ):
        assert not (await client.call_tool("list_tags", {})).is_error
        assert "search_models" in {t.name for t in (await client.list_tools()).tools}
    assert storage.tokens.scope == "library" and storage.tokens.refresh_token
