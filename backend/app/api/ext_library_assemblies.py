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
from app.services import assemblies, assembly_views, design_sources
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


_IMAGE_RESPONSES = {
    200: {"content": {"image/png": {}}},
    202: {"description": "Being drawn: ask again after Retry-After"},
    304: {"description": "Not modified"},
}


@router.get(
    "/versions/{version_id}/assembly/image",
    response_class=Response,
    responses=_IMAGE_RESPONSES,
)
async def get_assembly_image(
    version_id: int,
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    view: str | None = None,
):
    """1024 px PNG: assembled, or with ``view`` fully exploded."""
    image = await assembly_views.lookup(db, settings, actor, version_id, view)
    headers = {"Cache-Control": "private, no-cache"}
    if image.missing:
        headers["X-Assembly-Missing"] = _listed(image.missing)
    if not isinstance(image.result, assembly_views.Pending):
        tag = f'"{image.key}"'
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={**headers, "ETag": tag})
        try:
            data = await anyio.Path(image.result).read_bytes()
        except FileNotFoundError:  # pruned just now: the next request redraws it
            image.result = assembly_views.Pending()
        else:
            return Response(data, media_type="image/png", headers={**headers, "ETag": tag})
    headers["Retry-After"] = str(image.result.retry_after)
    return Response(status_code=status.HTTP_202_ACCEPTED, headers=headers)


def _listed(ids: list[str]) -> str:
    """Component ids for a header, cut at a whole id to fit a proxy's limit."""
    value = ",".join(ids)
    return value if len(value) <= 4000 else value[:4000].rsplit(",", 1)[0]
