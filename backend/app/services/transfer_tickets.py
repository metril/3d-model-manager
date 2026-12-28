"""Short-lived tickets with which a signed-in connection sends the file
requests the MCP tools hand out. A ticket is good for one method on one file or
path, goes in ``Authorization`` (URLs get logged) and is accepted only by the
library upload and download routes."""

from __future__ import annotations

import hmac
import time
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import Settings
from app.models import ApiToken, OAuthGrant
from app.services import api_tokens, key_auth, oauth
from app.services.server_config import get_server_config

PREFIX = "tdmm_tk_"
TTL_S = 600
_KINDS = {"key": "k", "connection": "g"}


def upload_target(version_id: int, path: str) -> list:
    return ["PUT", "upload", version_id, path]


def download_target(file_id: int) -> list:
    return ["GET", "download", file_id]


def hardware_upload_target(hardware_id: int, name: str, source_id: int | None = None) -> list:
    of = [] if source_id is None else [source_id]
    return ["PUT", "hardware_file", hardware_id, name, *of]


def hardware_import_target(filename: str) -> list:
    return ["POST", "hardware_import", filename]


def hardware_download_target(hardware_id: int, file_id: int) -> list:
    return ["GET", "hardware_file", hardware_id, file_id]


def hardware_shape_target(part: int | str, fmt: str) -> list:
    """``part``: an entry id, or the spec of one as the URL carries it."""
    return ["GET", "hardware_shape", part, fmt]


def _sign(
    settings: Settings, kind: str, ident: int, secret: str, expires: int, target: list
) -> str:
    return oauth.mac(settings, "ticket", kind, ident, secret, expires, *target)


def _secret(kind: str, row) -> str:
    """What a ticket is bound to besides the id: a rotated key has a new one."""
    return row.token_hash if kind == _KINDS["key"] else ""


def authorization(settings: Settings, auth: key_auth.KeyAuth, target: list) -> str:
    """The ``Authorization`` header for one request: a ticket for ``target``,
    good while the key or connection behind ``auth`` is."""
    kind, ident = _KINDS[auth.kind], auth.key.id
    expires = int(time.time()) + TTL_S
    sig = _sign(settings, kind, ident, _secret(kind, auth.key), expires, target)
    return f"Bearer {PREFIX}{kind}{ident}.{expires}.{sig}"


def _target(request: Request) -> list | None:
    """What the request does, as a ticket names it."""
    try:
        if request.method == "POST" and request.url.path.endswith("/library/hardware/imports"):
            return hardware_import_target(request.query_params.get("filename", ""))
        if request.method == "PUT" and "version_id" in request.path_params:
            path = request.query_params.get("path")
            return upload_target(int(request.path_params["version_id"]), path)
        if request.method == "GET" and "fmt" in request.path_params:
            hardware_id = request.path_params.get("hardware_id")
            part = request.query_params.get("spec") if hardware_id is None else int(hardware_id)
            return hardware_shape_target(part, request.path_params["fmt"])
        if "hardware_id" in request.path_params:
            hardware_id = int(request.path_params["hardware_id"])
            if request.method == "PUT":
                name = request.query_params.get("name")
                source_id = request.query_params.get("source_id")
                source_id = None if source_id is None else int(source_id)
                return hardware_upload_target(hardware_id, name, source_id)
            file_id = int(request.path_params["file_id"])
            return hardware_download_target(hardware_id, file_id)
        if request.method == "GET" and "file_id" in request.path_params:
            return download_target(int(request.path_params["file_id"]))
    except (KeyError, ValueError):
        pass
    return None


async def authenticate(
    db: AsyncSession, settings: Settings, request: Request, ticket: str
) -> key_auth.KeyAuth:
    """The key or connection behind ``ticket``, if it is good for ``request``
    and they are still there. Counts in their rate limit. 401 otherwise."""
    bad = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "invalid or expired ticket", {"WWW-Authenticate": "Bearer"}
    )
    try:
        named, expires, signature = ticket.removeprefix(PREFIX).split(".")
        kind, ident, expires = named[:1], int(named[1:]), int(expires)
    except ValueError:
        raise bad from None
    target = _target(request)
    model = {"k": ApiToken, "g": OAuthGrant}.get(kind)
    if target is None or model is None or not 0 < ident < 2**63 or expires < time.time():
        raise bad
    row = await db.get(model, ident, populate_existing=True)
    if row is None:
        raise bad
    expected = _sign(settings, kind, ident, _secret(kind, row), expires, target)
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise bad
    if model is ApiToken:
        if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
            raise bad
        await api_tokens.touch(db, row)
        # The ticket was handed out over MCP.
        return (await key_auth.admit(db, settings, row)).for_mcp()
    offer = oauth.oauth_offer(await get_server_config(db, settings), request)
    if offer is None:
        raise bad
    return await oauth.grant_auth(db, settings, offer, row)
