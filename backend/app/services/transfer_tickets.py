"""Short-lived tickets with which a signed-in connection sends the file
requests the MCP tools hand out. A ticket is good for one method on one file or
path, goes in ``Authorization`` (URLs get logged) and is accepted only by the
library upload and download routes."""

from __future__ import annotations

import hmac
import time

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import Settings
from app.models import OAuthGrant
from app.services import key_auth, oauth
from app.services.server_config import get_server_config

PREFIX = "tdmm_tk_"
TTL_S = 600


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


def _sign(settings: Settings, grant_id: int, expires: int, target: list) -> str:
    return oauth.mac(settings, "ticket", grant_id, expires, *target)


def mint(settings: Settings, grant_id: int, target: list) -> str:
    expires = int(time.time()) + TTL_S
    return f"{PREFIX}{grant_id}.{expires}.{_sign(settings, grant_id, expires, target)}"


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
    refused = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Not authenticated", {"WWW-Authenticate": "Bearer"}
    )
    parts = ticket.removeprefix(PREFIX).split(".")
    target = _target(request)
    if target is None or len(parts) != 3 or not all(p.isascii() for p in parts):
        raise refused
    grant_id, expires, signature = parts
    if not all(n.isdecimal() and len(n) < 19 for n in (grant_id, expires)):
        raise refused
    expected = _sign(settings, int(grant_id), int(expires), target)
    if not hmac.compare_digest(signature, expected) or int(expires) <= time.time():
        raise refused
    offer = oauth.oauth_offer(await get_server_config(db, settings), request)
    grant = await db.get(OAuthGrant, int(grant_id))
    if offer is None or grant is None:
        raise refused
    return await oauth.grant_auth(db, settings, offer, grant)
