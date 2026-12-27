"""Fetches a client's metadata document (its ``client_id`` is its URL).

The URL comes from whoever asks to connect, so the fetch is SSRF-safe: https on
443, the name is resolved once, every address must be public, and the
connection goes to that address with the name kept for ``Host`` and TLS."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx

from app.services.redis_pool import get_async_redis

log = logging.getLogger(__name__)

MAX_BYTES = 5 * 1024
TIMEOUT_S = 5.0
MAX_CACHE_S = 24 * 3600
DEFAULT_CACHE_S = 3600
MAX_NAME = 80
MAX_URL = 512
MAX_URI = 2000
MAX_REDIRECTS = 20

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_LOOPBACK = re.compile(r"(http://(?:localhost|127\.0\.0\.1|\[::1\]))(?::(\d{1,5}))?([/?].*)?\Z")
# 6to4, Teredo and the 6to4 relay all carry an address the checks cannot see.
_BLOCKED = tuple(ipaddress.ip_network(n) for n in ("2002::/16", "2001::/32", "192.88.99.0/24"))
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")

# Set by tests; ``None`` is the real network.
_transport: httpx.AsyncBaseTransport | None = None


class ClientError(Exception):
    """The document cannot be used. The message is for the log, not the user."""


@dataclass(frozen=True)
class Client:
    client_id: str
    name: str
    redirect_uris: tuple[str, ...]


def _plain(url: str) -> bool:
    """Printable ASCII with nothing a browser reads differently from us."""
    return url.isascii() and url.isprintable() and not set(url) & set(' \\"<>')


def check_client_id(url: str) -> str:
    """The URL's host, or ``ClientError`` if it is no valid ``client_id``."""
    if not url or len(url) > MAX_URL or not _plain(url) or "#" in url:
        raise ClientError("client_id is not a plain https URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ClientError("client_id is not a URL") from None
    if not url.startswith("https://") or not parts.hostname or "@" in parts.netloc:
        raise ClientError("client_id must be https without user information")
    if port not in (None, 443):
        raise ClientError("client_id must use port 443")
    if parts.path in ("", "/") or any(unquote(s) in (".", "..") for s in parts.path.split("/")):
        raise ClientError("client_id needs a path without dot segments")
    return parts.hostname


def check_redirect_uri(url: str) -> str:
    """The URI's host, or ``ClientError``: https, or http on loopback."""
    if not url or len(url) > MAX_URI or not _plain(url) or "#" in url:
        raise ClientError("redirect_uri is not a plain URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ClientError("redirect_uri is not a URL") from None
    if not parts.hostname or "@" in parts.netloc or port == 0:
        raise ClientError("redirect_uri has no usable host")
    if url.startswith("https://") or _LOOPBACK.match(url):
        return parts.hostname
    raise ClientError("redirect_uri must be https, or http on loopback")


def redirect_allowed(uri: str, registered: tuple[str, ...]) -> bool:
    """Exact match; only an ``http`` loopback URI may differ in its port."""

    def portless(value: str) -> str:
        match = _LOOPBACK.match(value)
        return match[1] + (match[3] or "") if match else value

    return any(portless(uri) == portless(r) for r in registered)


def clean_name(value: object) -> str:
    """A self-chosen name, without control or direction characters."""
    if not isinstance(value, str):
        return ""
    kept = "".join(
        " " if c.isspace() else c for c in value if c.isspace() or unicodedata.category(c)[0] != "C"
    )
    return " ".join(kept.split())[:MAX_NAME]


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    # Global unicast only, which leaves out mapped, NAT64 and site-local.
    if ip.version == 6 and ip not in _GLOBAL_V6:
        return False
    return not any(ip in net for net in _BLOCKED)


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _cache_seconds(header: str) -> int:
    directives = [d.strip().lower() for d in header.split(",") if d.strip()]
    if {"no-store", "no-cache"} & set(directives):
        return 0
    for d in directives:
        name, _, value = d.partition("=")
        if name == "max-age" and value.isdecimal():
            return min(int(value), MAX_CACHE_S)
    return DEFAULT_CACHE_S


async def _get(url: str, host: str) -> tuple[bytes, int]:
    """The body and how long it may be cached."""
    addresses = await _resolve(host)
    if not addresses or not all(is_public(a) for a in addresses):
        raise ClientError("client_id host does not resolve to public addresses only")
    parts = urlsplit(url)
    # IPv4 first: containers often have no IPv6 route.
    ordered = sorted(addresses, key=lambda a: ":" in a)[:3]
    for i, address in enumerate(ordered):
        netloc = f"[{address}]" if ":" in address else address
        try:
            async with (
                httpx.AsyncClient(
                    transport=_transport,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=TIMEOUT_S,
                ) as client,
                client.stream(
                    "GET",
                    parts._replace(netloc=netloc).geturl(),
                    headers={
                        "Host": host,
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                if response.status_code != 200:
                    raise ClientError(f"status {response.status_code}")
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ClientError("compressed response")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise ClientError("document too large")
                return bytes(body), _cache_seconds(response.headers.get("cache-control", ""))
        except httpx.ConnectError:
            if i == len(ordered) - 1:
                raise
    raise ClientError("unreachable")


def parse(url: str, body: bytes) -> Client:
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        raise ClientError("not JSON") from None
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        raise ClientError("client_id does not match the URL")
    uris = doc.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not 0 < len(uris) <= MAX_REDIRECTS
        or not all(isinstance(u, str) and len(u) <= MAX_URI for u in uris)
    ):
        raise ClientError("redirect_uris missing or invalid")
    # Only public clients: no secret exists to check.
    supported = doc.get("token_endpoint_auth_methods_supported")
    public = doc.get("token_endpoint_auth_method") in (None, "none") or (
        isinstance(supported, list) and "none" in supported
    )
    if not public or "client_secret" in doc:
        raise ClientError("client needs authentication")
    grants = doc.get("grant_types")
    if grants is not None and not (isinstance(grants, list) and "authorization_code" in grants):
        raise ClientError("client does not use the authorization code grant")
    return Client(url, clean_name(doc.get("client_name")), tuple(uris))


async def fetch_client(url: str, redis_url: str) -> Client:
    """The client behind ``url``. Only successes are cached."""
    host = check_client_id(url)
    key = "tdmm:oauth:client:" + hashlib.sha256(url.encode()).hexdigest()
    r = get_async_redis(redis_url, socket_timeout=2, socket_connect_timeout=2)
    try:
        try:
            cached = await r.get(key)
        except Exception:  # noqa: BLE001 -- a cache
            cached = None
        if cached:
            return parse(url, cached if isinstance(cached, bytes) else cached.encode())
        try:
            async with asyncio.timeout(TIMEOUT_S):
                body, ttl = await _get(url, host)
        except (OSError, TimeoutError, UnicodeError, httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ClientError(type(exc).__name__) from None
        client = parse(url, body)
        if ttl > 0:
            try:
                await r.set(key, body, ex=ttl)
            except Exception:  # noqa: BLE001
                log.debug("client document not cached", exc_info=True)
        return client
    finally:
        await r.aclose()
