"""OAuth sign-in in tests: a Public URL, a client document served by a fake
resolver and transport, and the steps a browser and a client would take."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from app.config import get_settings
from app.services import oauth_clients
from app.services.server_config import get_server_config, set_server_config
from tests.auth_fixtures import DEFAULT_PASSWORD

ORIGIN = "https://models.test"
RESOURCE = f"{ORIGIN}/mcp"
CLIENT_ID = "https://client.example/oauth/client.json"
REDIRECT = "http://127.0.0.1:33418/callback"
PUBLIC_IP = "93.184.216.34"


@dataclass
class Documents:
    """The internet: what names resolve to and what is served."""

    addresses: dict[str, list[str]] = field(default_factory=dict)
    docs: dict[str, dict] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    reply: Any = None

    def add(self, client_id: str = CLIENT_ID, **extra) -> None:
        self.docs[client_id] = {
            "client_id": client_id,
            "client_name": "Test Tool",
            "redirect_uris": ["http://127.0.0.1/callback", "https://client.example/cb"],
            "token_endpoint_auth_method": "none",
            **extra,
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        r = self._answer(request)
        # Unread, as from a real connection.
        return httpx.Response(r.status_code, headers=r.headers, stream=httpx.ByteStream(r.content))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.reply is not None:
            return self.reply(request)
        url = f"https://{request.headers['host']}{request.url.raw_path.decode()}"
        if url in self.docs:
            return httpx.Response(200, json=self.docs[url])
        return httpx.Response(404)


@pytest.fixture
def documents(monkeypatch: pytest.MonkeyPatch) -> Documents:
    net = Documents()
    net.add()

    async def resolve(host: str) -> list[str]:
        return net.addresses.get(host, [PUBLIC_IP])

    monkeypatch.setattr(oauth_clients, "_resolve", resolve)
    monkeypatch.setattr(oauth_clients, "_transport", httpx.MockTransport(net.handle))
    return net


async def configure(db, **changes) -> None:
    cfg = await get_server_config(db, get_settings())
    await set_server_config(db, cfg.model_copy(update=changes))


@pytest.fixture
async def public_url(db_session) -> None:
    await configure(db_session, public_url=ORIGIN)


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


def authorize_params(challenge: str, **extra) -> dict[str, str]:
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "0012",
        "scope": "library",
        "resource": RESOURCE,
        **extra,
    }
    return {k: v for k, v in params.items() if v is not None}


class Flow:
    """A signed-in person (``browser``) and a client without cookies (``anon``)."""

    def __init__(self, browser: httpx.AsyncClient, anon: httpx.AsyncClient) -> None:
        self.browser, self.anon = browser, anon

    async def authorize(self, challenge: str, **extra) -> httpx.Response:
        url = "/oauth/authorize?" + urlencode(authorize_params(challenge, **extra))
        return await self.anon.get(url)

    async def start(self, challenge: str, **extra) -> str:
        r = await self.authorize(challenge, **extra)
        assert r.status_code == 302, r.text
        return query_of(r.headers["location"])["request"]

    async def show(self, request_id: str) -> httpx.Response:
        return await self.browser.get(f"/api/oauth/requests/{request_id}")

    async def decide(
        self, request_id: str, nonce: str, *, allow: bool = True, scopes=("library",), **kw
    ) -> httpx.Response:
        kw.setdefault("headers", {"Origin": ORIGIN})
        return await self.browser.post(
            f"/api/oauth/requests/{request_id}/decision",
            json={"allow": allow, "nonce": nonce, "scopes": list(scopes)},
            **kw,
        )

    async def code(self, *, scopes=("library",), **extra) -> tuple[str, str]:
        """``(code, verifier)`` after the person allows."""
        verifier, challenge = pkce()
        request_id = await self.start(challenge, **extra)
        shown = await self.show(request_id)
        assert shown.status_code == 200, shown.text
        r = await self.decide(request_id, shown.json()["nonce"], scopes=scopes)
        assert r.status_code == 200, r.text
        return query_of(r.json()["redirect_to"])["code"], verifier

    async def token(self, **form) -> httpx.Response:
        return await self.anon.post("/oauth/token", data=form)

    def code_form(self, code: str, verifier: str, **extra) -> dict[str, str]:
        return {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT,
            "resource": RESOURCE,
            **extra,
        }

    async def connect(self, **kw) -> dict:
        code, verifier = await self.code(**kw)
        r = await self.token(**self.code_form(code, verifier))
        assert r.status_code == 200, r.text
        return r.json()

    async def refresh(self, refresh_token: str, **extra) -> httpx.Response:
        return await self.token(
            grant_type="refresh_token", refresh_token=refresh_token, client_id=CLIENT_ID, **extra
        )


def client_for(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


@pytest.fixture
async def make_flow(app, make_user, documents, public_url):
    """``(user, flow)`` for a new signed-in user with ``role``."""
    clients: list[httpx.AsyncClient] = []

    async def _make(role: str = "member", user=None):
        user = user or await make_user(role)
        browser, anon = client_for(app), client_for(app)
        clients.extend([browser, anon])
        r = await browser.post(
            "/api/auth/login", json={"username": user.username, "password": DEFAULT_PASSWORD}
        )
        assert r.status_code == 204, r.text
        return user, Flow(browser, anon)

    yield _make
    for c in clients:
        await c.aclose()
