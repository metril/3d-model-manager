"""``/api/ext/v2/library``: parts, design sources and assemblies. Routes only
translate HTTP; the rules are in ``services.assemblies`` and
``services.design_sources``."""

from __future__ import annotations

import anyio
from fastapi import APIRouter, Request, Response, status

from app.api.ext_library import DB, Config, Key, LibraryRoute
from app.schemas.assemblies import (
    MAX_BODY,
    AssemblyOut,
    DesignSourceOut,
    FilePartsOut,
)
from app.services import assemblies, design_sources
from app.services.library import OpError

router = APIRouter(prefix="/ext/v2/library", tags=["library"], route_class=LibraryRoute)

_BODY_TIMEOUT_S = 60

_PUT = {
    "parameters": [
        {"name": name, "in": "header", "required": False, "schema": {"type": "string"}}
        for name in ("If-Match", "If-None-Match")
    ],
    "requestBody": {"required": True, "content": {"application/json": {"schema": {}}}},
}


async def read_body(request: Request) -> bytes:
    """At most one byte over the limit, which the service then refuses."""
    body = bytearray()
    try:
        with anyio.fail_after(_BODY_TIMEOUT_S):
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY:
                    break
    except TimeoutError:
        raise OpError(status.HTTP_408_REQUEST_TIMEOUT, "timeout", "the body stalled") from None
    return bytes(body[: MAX_BODY + 1])


def expected(request: Request) -> int:
    return assemblies.expected_version(
        request.headers.get("if-match"), request.headers.get("if-none-match")
    )


def etag(response: Response, version: int | None) -> None:
    if version is not None:
        response.headers["ETag"] = f'"v{version}"'


@router.get("/files/{file_id}/parts", response_model=FilePartsOut)
async def get_file_parts(file_id: int, db: DB, settings: Config, actor: Key):
    return await assemblies.get_file_parts(db, settings, actor, file_id)


@router.get("/files/{file_id}/design-source", response_model=DesignSourceOut)
async def get_design_source(file_id: int, response: Response, db: DB, settings: Config, actor: Key):
    out = await design_sources.get_design_source(db, settings, actor, file_id)
    etag(response, out.version)
    return out


@router.put("/files/{file_id}/design-source", response_model=DesignSourceOut, openapi_extra=_PUT)
async def put_design_source(
    file_id: int, request: Request, response: Response, db: DB, settings: Config, actor: Key
):
    version = expected(request)
    await db.commit()  # hold nothing while the body arrives
    out = await design_sources.put_design_source(
        db, settings, actor, file_id, await read_body(request), version
    )
    etag(response, out.version)
    return out


@router.get("/versions/{version_id}/assembly", response_model=AssemblyOut)
async def get_assembly(version_id: int, response: Response, db: DB, settings: Config, actor: Key):
    out = await assemblies.get_assembly(db, settings, actor, version_id)
    etag(response, out.version)
    return out


@router.put("/versions/{version_id}/assembly", response_model=AssemblyOut, openapi_extra=_PUT)
async def put_assembly(
    version_id: int, request: Request, response: Response, db: DB, settings: Config, actor: Key
):
    version = expected(request)
    await db.commit()
    out = await assemblies.put_assembly(
        db, settings, actor, version_id, await read_body(request), version
    )
    etag(response, out.version)
    return out
