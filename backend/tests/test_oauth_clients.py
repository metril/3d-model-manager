"""Fetching a client document: only from public addresses, pinned, small."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.services import oauth_clients
from app.services.oauth_clients import ClientError, fetch_client, redirect_allowed
from tests.oauth_helpers import CLIENT_ID, PUBLIC_IP, documents  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("redis_url")


@pytest.fixture
def fetch(redis_url):
    return lambda url=CLIENT_ID: fetch_client(url, redis_url)


async def test_fetch_is_pinned_to_the_checked_address(fetch, documents):
    client = await fetch()
    assert client.name == "Test Tool" and "https://client.example/cb" in client.redirect_uris
    [request] = documents.requests
    assert request.url.host == PUBLIC_IP and request.headers["host"] == "client.example"
    assert request.extensions["sni_hostname"] == "client.example"
    assert request.headers["accept-encoding"] == "identity"
    await fetch()
    assert len(documents.requests) == 1  # cached


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.1.2.3"],
        ["192.168.0.1"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["192.88.99.1"],
        ["::1"],
        ["::"],
        ["fe80::1"],
        ["fd00::1"],
        ["fec0::1"],
        ["::ffff:93.184.216.34"],
        ["::ffff:127.0.0.1"],
        ["64:ff9b::7f00:1"],
        ["2002:7f00:1::"],
        ["2001:0:1::1"],
        [PUBLIC_IP, "10.0.0.1"],
        [],
    ],
)
async def test_private_addresses(fetch, documents, addresses):
    documents.addresses["client.example"] = addresses
    with pytest.raises(ClientError):
        await fetch()
    assert documents.requests == []


async def test_name_is_resolved_once(fetch, documents, monkeypatch):
    answers = [[PUBLIC_IP], ["127.0.0.1"]]

    async def rebinding(host):
        return answers.pop(0)

    monkeypatch.setattr(oauth_clients, "_resolve", rebinding)
    await fetch()
    assert documents.requests[0].url.host == PUBLIC_IP and len(answers) == 1


@pytest.mark.parametrize(
    "reply",
    [
        lambda r: httpx.Response(302, headers={"location": "https://internal/"}),
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(200, content=b"x" * 6000),
        lambda r: httpx.Response(200, headers={"content-encoding": "gzip"}, content=b"x"),
        lambda r: httpx.Response(200, content=b"not json"),
        lambda r: httpx.Response(200, content=b"[1]"),
    ],
)
async def test_bad_replies_are_not_cached(fetch, documents, reply):
    documents.reply = reply
    with pytest.raises(ClientError):
        await fetch()
    documents.reply = None
    await fetch()


async def test_slow_server(fetch, documents, monkeypatch):
    monkeypatch.setattr(oauth_clients, "TIMEOUT_S", 0.05)

    async def never(host):
        await asyncio.sleep(5)

    monkeypatch.setattr(oauth_clients, "_resolve", never)
    with pytest.raises(ClientError):
        await fetch()


@pytest.mark.parametrize(
    "doc,ok",
    [
        ({"client_id": "https://client.example/other.json"}, False),
        ({"redirect_uris": []}, False),
        ({"redirect_uris": "https://client.example/cb"}, False),
        ({"token_endpoint_auth_method": "client_secret_basic"}, False),
        ({"token_endpoint_auth_method": "private_key_jwt"}, False),
        ({"client_secret": "s"}, False),
        ({"grant_types": ["client_credentials"]}, False),
        (
            {
                "token_endpoint_auth_method": "private_key_jwt",
                "token_endpoint_auth_methods_supported": ["private_key_jwt", "none"],
            },
            True,
        ),
    ],
)
async def test_document_rules(fetch, documents, doc, ok):
    documents.docs[CLIENT_ID].update(doc)
    if ok:
        await fetch()
    else:
        with pytest.raises(ClientError):
            await fetch()


@pytest.mark.parametrize("header", ["no-store", "no-cache", "max-age=0"])
async def test_cache_headers(fetch, documents, header):
    doc = documents.docs[CLIENT_ID]
    documents.reply = lambda r: httpx.Response(200, json=doc, headers={"cache-control": header})
    await fetch()
    await fetch()
    assert len(documents.requests) == 2


def test_loopback_ports_only():
    registered = ("http://localhost/cb", "http://[::1]:5/cb", "https://a.test/cb")
    assert redirect_allowed("http://localhost:4444/cb", registered)
    assert redirect_allowed("http://[::1]/cb", registered)
    for uri in (
        "http://127.0.0.1/cb",
        "https://a.test:444/cb",
        "https://localhost/cb",
        "http://localhost.evil.test/cb",
        "http://localhost:80@evil.test/cb",
        "http://LOCALHOST/cb",
    ):
        assert not redirect_allowed(uri, registered), uri
