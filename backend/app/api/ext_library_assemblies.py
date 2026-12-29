"""``/api/ext/v2/library``: parts, design sources and assemblies. Routes only
translate HTTP; the rules are in ``services.assemblies`` and
``services.design_sources``."""

from __future__ import annotations

from typing import Annotated

import anyio
from fastapi import APIRouter, Query, Request, Response, status

from app.api.ext_library import DB, Config, FileId, Key, LibraryRoute, VersionId
from app.schemas.assemblies import (
    MAX_BODY,
    AssemblyColorsIn,
    AssemblyHolesOut,
    AssemblyIn,
    AssemblyOut,
    DesignSourceIn,
    DesignSourceOut,
    FilePartsOut,
)
from app.services import assemblies, assembly_views, design_sources, part_holes
from app.services.ext_openapi import errors
from app.services.library import OpError

router = APIRouter(prefix="/ext/v2/library", tags=["Library"], route_class=LibraryRoute)

_BODY_TIMEOUT_S = 60

_HEADERS = {
    "If-Match": 'To update: the version you read, such as "v3".',
    "If-None-Match": "To create: *.",
}


def _put(example: dict) -> dict:
    return {
        "parameters": [
            {
                "name": name,
                "in": "header",
                "required": False,
                "description": text,
                "schema": {"type": "string"},
            }
            for name, text in _HEADERS.items()
        ],
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {}, "example": example}},
        },
    }


def _put_errors(missing: str, *, conflict: str | None = None) -> dict:
    described = {
        403: "Only the model's creator can change it.",
        404: missing,
        408: "The body stalled.",
        412: "Someone else changed the record first.",
        428: "Send If-Match or If-None-Match.",
    }
    if conflict:
        described[409] = conflict
    return errors(described)


async def read_body(request: Request, limit: int = MAX_BODY) -> bytes:
    """At most one byte over the limit, which the service then refuses."""
    body = bytearray()
    try:
        with anyio.fail_after(_BODY_TIMEOUT_S):
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    break
    except TimeoutError:
        raise OpError(status.HTTP_408_REQUEST_TIMEOUT, "timeout", "the body stalled") from None
    return bytes(body[: limit + 1])


def expected(request: Request) -> int:
    return assemblies.expected_version(
        request.headers.get("if-match"), request.headers.get("if-none-match")
    )


def etag(response: Response, version: int | None) -> None:
    if version is not None:
        response.headers["ETag"] = f'"v{version}"'


@router.get(
    "/files/{file_id}/parts",
    response_model=FilePartsOut,
    summary="List the parts of a file",
    description="The parts inside a multi-part file, once it has been processed.",
    response_description="The parts and whether they are ready.",
    responses=errors({404: "No such file."}),
)
async def get_file_parts(file_id: FileId, db: DB, settings: Config, actor: Key):
    return await assemblies.get_file_parts(db, settings, actor, file_id)


@router.get(
    "/files/{file_id}/design-source",
    response_model=DesignSourceOut,
    summary="Get CAD details",
    description="The CAD details of a file. ETag carries its version.",
    response_description="The record.",
    responses=errors({404: "No such file, or it is not a design source."}),
)
async def get_design_source(
    file_id: FileId, response: Response, db: DB, settings: Config, actor: Key
):
    out = await design_sources.get_design_source(db, settings, actor, file_id)
    etag(response, out.version)
    return out


@router.put(
    "/files/{file_id}/design-source",
    response_model=DesignSourceOut,
    summary="Set CAD details",
    description="Replaces the whole record; a field left out is cleared. Send If-None-Match: * "
    'to create it, or If-Match: "v3" with the version you read to update it.',
    response_description="The stored record.",
    responses=_put_errors("No such file."),
    openapi_extra=_put({"tool": "FreeCAD", "design_name": "Desk hook", "units": "mm"}),
)
async def put_design_source(
    file_id: FileId, request: Request, response: Response, db: DB, settings: Config, actor: Key
):
    version = expected(request)
    await db.commit()  # hold nothing while the body arrives
    out = await design_sources.put_design_source(
        db, settings, actor, file_id, await read_body(request), version
    )
    etag(response, out.version)
    return out


@router.get(
    "/versions/{version_id}/assembly",
    response_model=AssemblyOut,
    summary="Get an assembly",
    description="The assembly and exploded views of a version. ETag carries its version.",
    response_description="The assembly.",
    responses=errors({404: "No such version, or it has no assembly."}),
)
async def get_assembly(
    version_id: VersionId, response: Response, db: DB, settings: Config, actor: Key
):
    out = await assemblies.get_assembly(db, settings, actor, version_id)
    etag(response, out.version)
    return out


@router.put(
    "/versions/{version_id}/assembly",
    response_model=AssemblyOut,
    summary="Set an assembly",
    description="Replaces the whole assembly of the current version. Send If-None-Match: * to "
    'create it, or If-Match: "v3" with the version you read to update it.',
    response_description="The stored assembly.",
    responses=_put_errors(
        "No such version.",
        conflict="The version is not current, or a referenced file is still being processed.",
    ),
    openapi_extra=_put({"components": [{"id": "lid", "name": "Lid", "ref": {"path": "lid.stl"}}]}),
)
async def put_assembly(
    version_id: VersionId,
    request: Request,
    response: Response,
    db: DB,
    settings: Config,
    actor: Key,
):
    version = expected(request)
    await db.commit()
    out = await assemblies.put_assembly(
        db, settings, actor, version_id, await read_body(request), version
    )
    etag(response, out.version)
    return out


@router.patch(
    "/versions/{version_id}/assembly/colors",
    response_model=AssemblyOut,
    summary="Set part colours",
    description="Colours some components of the current version's assembly; everything else "
    "stays. No If-Match needed.",
    response_description="The stored assembly.",
    responses=errors(
        {
            403: "Only the model's creator can change it.",
            404: "No such version, or it has no assembly.",
            408: "The body stalled.",
            409: "The version is not current.",
        }
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": {}, "example": {"colors": {"lid": "#ff8800"}}}
            },
        }
    },
)
async def set_part_colors(
    version_id: VersionId,
    request: Request,
    response: Response,
    db: DB,
    settings: Config,
    actor: Key,
):
    await db.commit()
    out = await assemblies.set_colors(db, settings, actor, version_id, await read_body(request))
    etag(response, out.version)
    return out


@router.get(
    "/versions/{version_id}/assembly/holes",
    response_model=AssemblyHolesOut,
    summary="Get an assembly's holes",
    description="The round holes of the placed parts, in assembly coordinates, a page at a "
    "time: where screws, inserts and magnets go. A through hole is listed from both ends. "
    "Parts are searched on first use; those still being searched are in pending.",
    response_description="The holes.",
    responses=errors(
        {
            404: "No such version, or it has no assembly.",
            409: "The assembly changed since the cursor was given.",
        }
    ),
)
async def get_assembly_holes(
    version_id: VersionId,
    db: DB,
    settings: Config,
    actor: Key,
    component: Annotated[list[str] | None, Query(description="Only these components.")] = None,
    min_d: Annotated[float | None, Query(description="Smallest diameter, mm.")] = None,
    max_d: Annotated[float | None, Query(description="Largest diameter, mm.")] = None,
    cursor: Annotated[str | None, Query(description="next_cursor of the page before.")] = None,
    limit: Annotated[int | None, Query(description="Holes in a page, up to 500.")] = None,
):
    return await part_holes.page(
        db, settings, actor, version_id, component, min_d, max_d, cursor, limit
    )


put_design_source.body_model = DesignSourceIn  # read by services.ext_openapi
put_assembly.body_model = AssemblyIn
set_part_colors.body_model = AssemblyColorsIn


IMAGE_RESPONSES = {
    200: {"description": "The picture.", "content": {"image/png": {}}},
    **errors(
        {
            202: "Being drawn: ask again after Retry-After",
            304: "Not modified",
            404: "No such version, assembly or view.",
            409: "It cannot be drawn yet. See the error code.",
            503: "The picture could not be queued. Retry.",
        }
    ),
}


@router.get(
    "/versions/{version_id}/assembly/image",
    response_class=Response,
    summary="Get an assembly picture",
    description="A 1024 px PNG, assembled, or fully exploded with `view`. Answers 202 while "
    "it is being drawn.",
    responses=IMAGE_RESPONSES,
)
async def get_assembly_image(
    version_id: VersionId,
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    view: Annotated[str | None, Query(description="Id of an exploded view.")] = None,
):
    """1024 px PNG: assembled, or with ``view`` fully exploded."""
    image = await assembly_views.lookup(db, settings, actor, version_id, view)
    return await picture_response(request, image)


async def picture_response(request: Request, image: assembly_views.Image) -> Response:
    """200 with ETag, 304, or 202 while the picture is being drawn."""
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
