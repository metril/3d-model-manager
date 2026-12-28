"""``/api/ext/v2/library``: assembly guides and hardware. Routes only translate
HTTP; the rules are in ``services.guides`` and ``services.hardware``."""

from __future__ import annotations

import gzip
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ext_library import DB, Config, Key, LibraryRoute, VersionId
from app.api.ext_library_assemblies import (
    IMAGE_RESPONSES,
    _put,
    _put_errors,
    expected,
    picture_response,
    read_body,
)
from app.schemas.builds import BuildOut
from app.schemas.guides import (
    GUIDE_MAX_BODY,
    GuideIn,
    GuideMotionOut,
    GuideOut,
    GuideOutlineOut,
    GuidePatchIn,
    GuidePatchOut,
    GuideStepsOut,
    GuideWarningsOut,
    OpenCommentPage,
)
from app.schemas.hardware import Category, HardwareAddIn, HardwareAddOut, HardwarePage
from app.schemas.hardware_stock import StockPage, StockSaveIn, StockSaveOut
from app.services import (
    guide_builds,
    guide_comments,
    guides,
    hardware,
    hardware_stock,
    step_views,
)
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


async def ready(request: Request, tag: str | None, body: bytes | None) -> Response:
    """Ready-made JSON, compressed when the client takes it; 304 without a body."""
    headers = {"Vary": "Accept-Encoding"}
    if tag is not None:
        headers |= {"ETag": tag, "Cache-Control": "private, no-cache"}
    if body is None:
        return Response(status_code=304, headers=headers)
    if len(body) > 1024 and "gzip" in request.headers.get("accept-encoding", ""):
        body = await anyio.to_thread.run_sync(gzip.compress, body, 5)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="application/json", headers=headers)


async def whole_guide(
    request: Request, db: AsyncSession, actor: Actor, version_id: int, *, comments: bool = False
):
    guide = await guides.full_guide(db, actor, version_id, comments=comments)
    return await ready(request, f'"v{guide.version}"', guide.data)


def _unmodified(request: Request) -> str | None:
    return request.headers.get("if-none-match")


Cursor = Annotated[str | None, Query(description="next_cursor of the page before.")]

_READ_ERRORS = errors({404: "No such version, or it has no guide."})
_PAGE_ERRORS = errors(
    {
        404: "No such version, or it has no guide.",
        409: "The guide changed since the cursor was given: start again without one.",
    }
)


@router.get(
    "/versions/{version_id}/guide",
    response_model=GuideOut,
    summary="Get an assembly guide",
    description="The whole assembly guide and parts list of a version, with warnings. ETag "
    "carries its version. For a long guide read the outline and then the steps you need.",
    response_description="The guide.",
    responses=_READ_ERRORS,
)
async def get_guide(version_id: VersionId, request: Request, db: DB, actor: Key):
    return await whole_guide(request, db, actor, version_id)


@router.get(
    "/versions/{version_id}/guide/outline",
    response_model=GuideOutlineOut,
    summary="Get a guide's outline",
    description="Everything but the content of the steps; each step has a summary. "
    "warning_count is null while it is being worked out.",
    response_description="The outline.",
    responses=_READ_ERRORS,
)
async def get_guide_outline(
    version_id: VersionId, request: Request, db: DB, settings: Config, actor: Key
):
    since = _unmodified(request)
    return await ready(request, *await guides.read_outline(db, settings, actor, version_id, since))


@router.get(
    "/versions/{version_id}/guide/steps",
    response_model=GuideStepsOut,
    summary="Get guide steps",
    description="Full steps in document order: those named by ids, or a page of them.",
    response_description="The steps.",
    responses=_PAGE_ERRORS,
)
async def get_guide_steps(
    version_id: VersionId,
    request: Request,
    db: DB,
    actor: Key,
    ids: Annotated[str | None, Query(description="Step ids, comma separated.")] = None,
    cursor: Cursor = None,
    limit: Annotated[int | None, Query(description="Steps in a page, up to 200.")] = None,
):
    since = _unmodified(request)
    return await ready(
        request, *await guides.read_steps(db, actor, version_id, ids, cursor, limit, since)
    )


@router.get(
    "/versions/{version_id}/guide/motion",
    response_model=GuideMotionOut,
    summary="Get guide motion",
    description="What playback needs of every action, a page at a time: no texts.",
    response_description="The actions.",
    responses=_PAGE_ERRORS,
)
async def get_guide_motion(
    version_id: VersionId,
    request: Request,
    db: DB,
    actor: Key,
    cursor: Cursor = None,
    limit: Annotated[int | None, Query(description="Actions in a page, up to 1000.")] = None,
):
    since = _unmodified(request)
    return await ready(
        request, *await guides.read_motion(db, actor, version_id, cursor, limit, since)
    )


@router.get(
    "/versions/{version_id}/guide/warnings",
    response_model=GuideWarningsOut,
    summary="Get guide warnings",
    description="All warnings of a guide, a page at a time.",
    response_description="The warnings.",
    responses=_PAGE_ERRORS,
)
async def get_guide_warnings(
    version_id: VersionId,
    request: Request,
    db: DB,
    actor: Key,
    cursor: Cursor = None,
    limit: Annotated[int | None, Query(description="Warnings in a page, up to 200.")] = None,
):
    since = _unmodified(request)
    return await ready(
        request, *await guides.read_warnings(db, actor, version_id, cursor, limit, since)
    )


@router.put(
    "/versions/{version_id}/guide",
    response_model=GuideOut,
    summary="Set an assembly guide",
    description="Replaces the whole guide of the current version, up to 16 MiB. Send "
    'If-None-Match: * to create it, or If-Match: "v3" with the version you read to update it.',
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
async def put_guide(version_id: VersionId, request: Request, db: DB, actor: Key):
    version = expected(request)
    await db.commit()  # hold nothing while the body arrives
    body = await read_body(request, GUIDE_MAX_BODY)
    await guides.replace_guide(db, actor, version_id, body, version)
    return await whole_guide(request, db, actor, version_id)


@router.patch(
    "/versions/{version_id}/guide",
    response_model=GuidePatchOut,
    summary="Change part of an assembly guide",
    description="Applies operations in order to the guide of the current version: all of them "
    'or none. Send If-Match: "v3" with the version you read, or If-None-Match: * to start one. '
    "A 412 answer lists the steps changed since that version.",
    response_description="The new version, the changed steps and their warnings.",
    responses=_put_errors(
        "No such version.",
        conflict="The version is not current, or a referenced file is still being processed.",
    ),
    openapi_extra=_put(
        {
            "operations": [
                {"op": "put_section", "section": {"id": "base", "title": "Base"}},
                {"op": "put_step", "section": "base", "step": {"id": "one", "title": "Feet"}},
            ]
        }
    ),
)
async def patch_guide(version_id: VersionId, request: Request, db: DB, actor: Key):
    version = expected(request)
    await db.commit()
    body = await read_body(request, GUIDE_MAX_BODY)
    saved = await guides.change_guide(db, actor, version_id, body, version)
    return await ready(request, f'"v{saved.version}"', guides.saved_json(saved))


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
    "/versions/{version_id}/guide/comments",
    response_model=OpenCommentPage,
    summary="Get guide comments",
    description="Open comments people left on a guide, newest first. Keys cannot write them.",
    response_description="One page of comments.",
    responses=_READ_ERRORS,
)
async def get_guide_comments(
    version_id: VersionId,
    db: DB,
    actor: Key,
    step_id: Annotated[str | None, Query(description="Only those on this step.")] = None,
    cursor: Cursor = None,
    limit: Annotated[int | None, Query(description="Comments in a page, up to 200.")] = None,
):
    return await guide_comments.open_page(db, actor, version_id, step_id, cursor, limit)


@router.get(
    "/versions/{version_id}/guide/actions/{action_id}/image",
    response_class=Response,
    summary="Get a step picture",
    description="A 1024 px PNG, transparent behind the parts, of one action of the guide: "
    "what it adds or moves highlighted at the start of its path, with arrows to where it "
    "goes. Answers 202 while it is being drawn.",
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


def _stocking(auth: KeyAuth) -> None:
    if "inventory" not in (auth.key.scopes or []):
        raise OpError(403, "missing_scope", "missing scope: inventory")


_STOCK_ERRORS = errors({403: "The key needs the library and inventory scopes."})


@router.get(
    "/hardware-stock",
    response_model=StockPage,
    summary="List hardware stock",
    description="How many of each catalogue part people have. The key needs both the library "
    "and the inventory scope.",
    response_description="One page of stock.",
    responses=_STOCK_ERRORS,
)
async def list_hardware_stock(
    db: DB,
    key: InventoryKey,
    owner: Annotated[str, Query(description="me, all or a user id.")] = "me",
    q: Annotated[str | None, Query(description="Search text, such as m3 8.")] = None,
    category: Annotated[Category | None, Query(description="Only this category.")] = None,
    location_id: Annotated[int | None, Query(description="Only this storage place.")] = None,
    cursor: Annotated[str | None, Query(description="next_cursor of the last page.")] = None,
    limit: Annotated[int, Query(description="Rows per page, up to 200.")] = 50,
):
    actor, auth = key
    _stocking(auth)
    user_id, may = actor.user_id, auth.may_write("inventory")
    return await hardware_stock.page(
        db,
        user_id,
        lambda owner_id: may and owner_id == user_id,
        owner=owner,
        q=q,
        category=category,
        location_id=location_id,
        cursor=cursor,
        limit=limit,
    )


@router.post(
    "/hardware-stock",
    response_model=StockSaveOut,
    summary="Save hardware stock",
    description="Sets (quantity) or changes (add) the key owner's own amounts. A part is named "
    "by hardware_id or by spec, which adds it to the catalogue. Each entry answers saved or "
    "invalid. The key needs both the library and the inventory scope.",
    response_description="One result per entry.",
    responses=_STOCK_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {},
                    "example": {"entries": [{"hardware_id": 1, "add": 100}]},
                }
            },
        }
    },
)
async def save_hardware_stock(request: Request, db: DB, settings: Config, key: InventoryKey):
    actor, auth = key
    _stocking(auth)
    if not auth.may_write("inventory"):
        raise OpError(403, "no_permission", "key owner lacks the permission")
    user_id = actor.user_id
    await db.commit()
    body = await read_body(request)
    return await hardware_stock.save(db, settings, user_id, lambda o: o == user_id, body)


save_hardware_stock.body_model = StockSaveIn
put_guide.body_model = GuideIn  # read by services.ext_openapi
patch_guide.body_model = GuidePatchIn
add_hardware.body_model = HardwareAddIn


@router.get(
    "/versions/{version_id}/guide/build/to-buy.csv",
    response_class=Response,
    summary="Get what is still to buy",
    description="Bought parts of the key owner's build that the own stock does not cover, as CSV.",
    response_description="The CSV file.",
    responses=_READ_ERRORS,
)
async def get_to_buy_csv(version_id: VersionId, db: DB, settings: Config, actor: Key):
    return csv_response(await guide_builds.to_buy_csv(db, settings, actor, version_id))


@router.get(
    "/versions/{version_id}/guide/build",
    response_model=BuildOut,
    summary="Get your build of a guide",
    description="The key owner's own progress and cost: what is printed, printing, queued "
    "and missing, and what the whole costs. It cannot be changed here.",
    response_description="The build.",
    responses=_READ_ERRORS,
)
async def get_guide_build(
    version_id: VersionId, request: Request, db: DB, settings: Config, actor: Key
):
    out = await guide_builds.read(db, settings, actor, version_id)
    return await ready(request, *guide_builds.answer(out, _unmodified(request)))
