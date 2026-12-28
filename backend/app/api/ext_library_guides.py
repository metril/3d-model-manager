"""``/api/ext/v2/library``: assembly guides and hardware. Routes only translate
HTTP; the rules are in ``services.guides`` and ``services.hardware``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from app.api.ext_library import DB, Config, Key, LibraryRoute, VersionId
from app.api.ext_library_assemblies import (
    IMAGE_RESPONSES,
    _put,
    _put_errors,
    etag,
    expected,
    picture_response,
    read_body,
)
from app.schemas.guides import GuideIn, GuideOut
from app.schemas.hardware import Category, HardwareAddIn, HardwareAddOut, HardwarePage
from app.services import guides, hardware, step_views
from app.services.ext_openapi import errors
from app.services.http_names import content_disposition_attachment
from app.services.key_auth import KeyAuth, require_key
from app.services.library import OpError
from app.services.library_ops import Actor

router = APIRouter(prefix="/ext/v2/library", tags=["Library"], route_class=LibraryRoute)


def csv_response(export: tuple[str, bytes]) -> Response:
    name, body = export
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": content_disposition_attachment(name)},
    )


async def inventory_actor(actor: Key, auth: KeyAuth = Depends(require_key)):
    """The library actor with its key, for a route that also takes ``inventory``."""
    return actor, auth


inventory_actor.x_scope = "inventory"  # read by services.ext_openapi

InventoryKey = Annotated[tuple[Actor, KeyAuth], Depends(inventory_actor)]


@router.get(
    "/versions/{version_id}/guide",
    response_model=GuideOut,
    summary="Get an assembly guide",
    description="The assembly guide and parts list of a version, with warnings. ETag carries "
    "its version.",
    response_description="The guide.",
    responses=errors({404: "No such version, or it has no guide."}),
)
async def get_guide(
    version_id: VersionId, response: Response, db: DB, settings: Config, actor: Key
):
    out = await guides.get_guide(db, settings, actor, version_id)
    etag(response, out.version)
    return out


@router.put(
    "/versions/{version_id}/guide",
    response_model=GuideOut,
    summary="Set an assembly guide",
    description="Replaces the whole guide of the current version. Send If-None-Match: * to "
    'create it, or If-Match: "v3" with the version you read to update it.',
    response_description="The stored guide and its warnings.",
    responses=_put_errors(
        "No such version.",
        conflict="The version is not current, or a referenced file is still being processed.",
    ),
    openapi_extra=_put(
        {
            "parts": [{"id": "lid", "name": "Lid", "ref": {"path": "lid.stl"}, "quantity": 1}],
            "items": [{"id": "screw", "name": "M3 x 8 screw", "quantity": 4}],
        }
    ),
)
async def put_guide(
    version_id: VersionId,
    request: Request,
    response: Response,
    db: DB,
    settings: Config,
    actor: Key,
):
    version = expected(request)
    await db.commit()  # hold nothing while the body arrives
    out = await guides.put_guide(db, settings, actor, version_id, await read_body(request), version)
    etag(response, out.version)
    return out


@router.get(
    "/versions/{version_id}/guide/parts.csv",
    response_class=Response,
    summary="Download the parts list",
    description="Printed parts, bought parts and tools as CSV.",
    responses={
        200: {"description": "The table.", "content": {"text/csv": {}}},
        **errors({404: "No such version, or it has no guide."}),
    },
)
async def get_parts_csv(version_id: VersionId, db: DB, settings: Config, actor: Key):
    return csv_response(await guides.parts_csv(db, settings, actor, version_id))


@router.get(
    "/versions/{version_id}/guide/actions/{action_id}/image",
    response_class=Response,
    summary="Get a step picture",
    description="A 1024 px PNG of one action of the guide: what it adds or moves highlighted "
    "at the start of its path, with arrows to where it goes. Answers 202 while it is being drawn.",
    responses={
        **IMAGE_RESPONSES,
        **errors({404: "No such version or action, or it has no guide or no assembly."}),
    },
)
async def get_step_image(
    version_id: VersionId,
    action_id: Annotated[str, Path(description="Id of an action of the guide.")],
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    end: Annotated[bool, Query(description="Draw the state after the action.")] = False,
):
    image = await step_views.lookup(db, settings, actor, version_id, action_id, end)
    return await picture_response(request, image)


@router.get(
    "/hardware",
    response_model=HardwarePage,
    summary="Search hardware",
    description="The shared catalogue of screws, nuts, washers, inserts, standoffs, magnets and "
    "bearings.",
    response_description="One page of entries.",
)
async def list_hardware(
    db: DB,
    actor: Key,
    q: Annotated[str | None, Query(description="Search text, such as m3 8.")] = None,
    category: Annotated[Category | None, Query(description="Only this category.")] = None,
    page: Annotated[int, Query(description="Page number, from 1.")] = 1,
    page_size: Annotated[int, Query(description="Entries per page, up to 200.")] = 100,
):
    return await hardware.search(db, q=q, category=category, page=page, page_size=page_size)


@router.post(
    "/hardware",
    response_model=HardwareAddOut,
    summary="Add hardware",
    description="Adds common parts to the shared catalogue. Each entry answers added, exists or "
    "invalid, or limited when over the hourly limit. The key needs both the library and the "
    "inventory scope.",
    response_description="One result per entry.",
    responses=errors({403: "The key needs the library and inventory scopes."}),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {},
                    "example": {
                        "items": [
                            {
                                "spec": {
                                    "category": "screw",
                                    "head": "socket",
                                    "thread": "M3",
                                    "length": 8,
                                }
                            }
                        ]
                    },
                }
            },
        }
    },
)
async def add_hardware(request: Request, db: DB, settings: Config, key: InventoryKey):
    actor, auth = key
    if "inventory" not in (auth.key.scopes or []):
        raise OpError(403, "missing_scope", "missing scope: inventory")
    if not auth.may_write("inventory"):
        raise OpError(403, "no_permission", "key owner lacks the permission")
    user_id = actor.user_id
    await db.commit()
    return await hardware.add(db, settings, user_id, await read_body(request))


put_guide.body_model = GuideIn  # read by services.ext_openapi
add_hardware.body_model = HardwareAddIn
