"""``/api/ext/v2/library``: assembly guides and hardware. Routes only translate
HTTP; the rules are in ``services.guides`` and ``services.hardware``."""

from __future__ import annotations

import gzip
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ext_library import DB, Config, Key, LibraryRoute, TransferKey, VersionId
from app.api.ext_library_assemblies import (
    IMAGE_RESPONSES,
    _put,
    _put_errors,
    expected,
    picture_response,
    read_body,
)
from app.api.hardware import download, mesh_response, shape_response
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
from app.schemas.hardware import (
    CadPoseIn,
    Category,
    HardwareAddIn,
    HardwareAddOut,
    HardwareFileOut,
    HardwareKind,
    HardwareOut,
    HardwarePage,
    HardwarePatchIn,
)
from app.schemas.hardware_stock import StockPage, StockSaveIn, StockSaveOut
from app.services import (
    guide_builds,
    guide_comments,
    guides,
    hardware,
    hardware_cad,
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


async def transfer_inventory_actor(request: Request, actor: TransferKey) -> tuple[Actor, KeyAuth]:
    """``inventory_actor`` that also takes a transfer ticket."""
    return actor, request.state.key_auth


transfer_inventory_actor.x_scope = "inventory"

TransferInventoryKey = Annotated[tuple[Actor, KeyAuth], Depends(transfer_inventory_actor)]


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


def _item_specs(settings, actor: Actor, auth: KeyAuth) -> hardware.ItemSpecs:
    may = auth.has_scope("inventory")
    return hardware.ItemSpecs(settings, actor.user_id, may_add=may)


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
async def put_guide(
    version_id: VersionId,
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    auth: KeyAuth = Depends(require_key),
):
    version = expected(request)
    await db.commit()  # hold nothing while the body arrives
    body = await read_body(request, GUIDE_MAX_BODY)
    specs = _item_specs(settings, actor, auth)
    await guides.replace_guide(db, actor, version_id, body, version, specs)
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
async def patch_guide(
    version_id: VersionId,
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    auth: KeyAuth = Depends(require_key),
):
    version = expected(request)
    await db.commit()
    body = await read_body(request, GUIDE_MAX_BODY)
    specs = _item_specs(settings, actor, auth)
    saved = await guides.change_guide(db, actor, version_id, body, version, specs)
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
    description="The shared catalogue of bought parts, common sizes first. A typed size that no "
    "entry is comes back in suggested: add its spec to use it. To design with a standard "
    "part, say its size in q ('m3x8 shcs', 'm3 nut', 'insert m3', '608', 'magnet 6x3'): it "
    "need not be in the catalogue, and the filters narrow entries only. Of several inserts "
    "suggested, the first is the common full-length one.",
    response_description="One page of entries.",
)
async def list_hardware(
    db: DB,
    actor: Key,
    q: Annotated[str | None, Query(description="Search text, such as m3 8.")] = None,
    category: Annotated[Category | None, Query(description="Only this category.")] = None,
    kind: Annotated[str | None, Query(description="Only this custom kind.")] = None,
    page: Annotated[int, Query(description="Page number, from 1.")] = 1,
    page_size: Annotated[int, Query(description="Entries per page, up to 200.")] = 100,
    cursor: Annotated[str | None, Query(description="next_cursor of an earlier page.")] = None,
    thread: Annotated[str | None, Query(description="Such as M3.")] = None,
    head: Annotated[
        str | None,
        Query(description="Screw head, nut or washer style, or insert style (heat_set, wood)."),
    ] = None,
    length_from: Annotated[float | None, Query(description="Least length, mm.")] = None,
    length_to: Annotated[
        float | None, Query(description="Longest length, mm; longest entries first.")
    ] = None,
    max_outside_diameter: Annotated[
        float | None,
        Query(description="mm; of parts that carry one: inserts, bearings, magnets, spacers."),
    ] = None,
    mine: Annotated[
        bool, Query(description="Only what you have in stock; needs the inventory scope.")
    ] = False,
    cad: Annotated[
        Literal["missing"] | None,
        Query(description="missing: no CAD file on the entry or any of its makers."),
    ] = None,
    auth: KeyAuth = Depends(require_key),
):
    left_out = mine and not auth.has_scope("inventory")
    mine = mine and not left_out
    found = await hardware.search(
        db,
        q=q,
        category=category,
        kind=kind,
        page=page,
        page_size=page_size,
        cursor=cursor,
        viewer=(actor.user_id, False),
        filters=hardware.Filters(
            thread=thread,
            head=head,
            length_from=length_from,
            length_to=length_to,
            max_outside_diameter=max_outside_diameter,
            in_stock_of=actor.user_id if mine else None,
            cad_missing=cad == "missing",
        ),
    )
    for item in found.items:
        _library_urls(item)
    if left_out:
        found.hint = " ".join(filter(None, (hardware.NOT_MINE, found.hint)))
    return found


def _library_urls(item: HardwareOut) -> HardwareOut:
    for cad in (item.cad, *(s.cad for s in item.sources)):
        if cad and cad.mesh_url:
            cad.mesh_url = cad.mesh_url.replace("/api/", "/api/ext/v2/library/", 1)
    return item


HardwareId = Annotated[int, Path(description="Catalogue entry id.")]
HardwareFileId = Annotated[int, Path(description="File id.")]
SourceId = Annotated[
    int | None, Query(description="Of this maker (sources[].id); none: of the entry.")
]
_CAD_ERRORS = errors(
    {
        403: "Not yours, or the key lacks the inventory scope.",
        404: "No such entry or file.",
        409: "There is no converted file yet.",
        413: "The file is too large.",
    }
)
_FILE = {
    200: {"description": "The file.", "content": {"application/octet-stream": {}}},
    **errors({404: "No such entry or file."}),
}


def _inventory(actor: Actor, auth: KeyAuth) -> tuple[int, bool]:
    """A key changes what its owner added; there is no admin bypass."""
    if "inventory" not in (auth.key.scopes or []):
        raise OpError(403, "missing_scope", "missing scope: inventory")
    if not auth.may_write("inventory"):
        raise OpError(403, "no_permission", "key owner lacks the permission")
    return actor.user_id, False


_SHAPE = (
    "A real solid drawn from the sizes, for your CAD: mm, seat at 0, axis +z, no threads "
    "(simplified). step or stl. An entry's own files (its files list) are the better choice."
)
_SHAPE_RESPONSES = {
    200: {"description": "A STEP or STL file.", "content": {"model/step": {}, "model/stl": {}}},
}
ShapeFormat = Annotated[str, Path(description="step or stl")]


@router.get(
    "/hardware/shape.{fmt}",
    response_class=Response,
    summary="Download the CAD of a typed size",
    description=_SHAPE + " The part need not be in the catalogue.",
    responses={**_SHAPE_RESPONSES, **errors({404: "No such format, or no shape for it."})},
)
async def get_typed_shape(
    fmt: ShapeFormat,
    spec: Annotated[str, Query(description="'m3x8 shcs', or the spec in JSON as suggested has it")],
    actor: TransferKey,
    db: DB,
):
    return shape_response(await hardware_cad.spec_file(db, spec, fmt))


@router.get(
    "/hardware/{hardware_id}/shape.{fmt}",
    response_class=Response,
    summary="Download the CAD of an entry's shape",
    description=_SHAPE,
    responses={**_SHAPE_RESPONSES, **errors({404: "No such entry, format or shape."})},
)
async def get_hardware_shape(hardware_id: HardwareId, fmt: ShapeFormat, db: DB, actor: TransferKey):
    return shape_response(await hardware_cad.shape_file(db, hardware_id, fmt))


@router.get(
    "/hardware/kinds",
    response_model=list[HardwareKind],
    summary="List hardware kinds",
    description="Each kind the catalogue holds with how many entries; reuse a free kind as "
    "written before naming a new one.",
    response_description="The kinds.",
)
async def list_hardware_kinds(db: DB, actor: Key):
    return await hardware.kinds(db)


@router.patch(
    "/hardware/{hardware_id}",
    response_model=HardwareOut,
    summary="Change a catalogue entry",
    description="Only the fields sent change. Only who added it (and needs the inventory "
    "scope); what it is cannot change while someone else's guide or stock uses it.",
    response_description="The entry.",
    responses=errors(
        {403: "Not yours, or a scope is missing.", 404: "No such entry.", 409: "Taken or in use."}
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {}, "example": {"notes": "Zinc plated"}}},
        }
    },
)
async def update_hardware(
    hardware_id: HardwareId, request: Request, db: DB, settings: Config, key: InventoryKey
):
    viewer = _inventory(*key)
    await db.commit()
    body = await read_body(request)
    return _library_urls(await hardware.update(db, settings, viewer, hardware_id, body))


@router.delete(
    "/hardware/{hardware_id}",
    status_code=204,
    summary="Delete a catalogue entry",
    description="Your own entry, while no guide uses it and nobody has it in stock.",
    responses=errors(
        {403: "Not yours, or a scope is missing.", 404: "No such entry.", 409: "In use."}
    ),
)
async def delete_hardware(hardware_id: HardwareId, db: DB, settings: Config, key: InventoryKey):
    viewer = _inventory(*key)
    await db.commit()
    await hardware.delete(db, settings, viewer, hardware_id)
    return Response(status_code=204)


@router.get(
    "/hardware/{hardware_id}",
    response_model=HardwareOut,
    summary="Get a catalogue entry",
    description="With its spec, drawn shape, files and how its CAD file sits.",
    response_description="The entry.",
    responses=errors({404: "No such entry."}),
)
async def get_hardware(hardware_id: HardwareId, db: DB, actor: Key):
    return _library_urls(await hardware.get(db, hardware_id, (actor.user_id, False)))


@router.get(
    "/hardware/{hardware_id}/files",
    response_model=list[HardwareFileOut],
    summary="List an entry's files",
    description="CAD files, data sheets and pictures of a catalogue entry.",
    response_description="The files.",
    responses=errors({404: "No such entry."}),
)
async def list_hardware_files(hardware_id: HardwareId, db: DB, actor: Key):
    return (await hardware.get(db, hardware_id, None)).files


@router.put(
    "/hardware/{hardware_id}/files",
    response_model=HardwareOut,
    summary="Give an entry a file",
    description="Send the file as the raw body; the same name replaces. The first STL, 3MF, "
    "OBJ, STEP or IGES file is converted and drawn in guides. Only files you have the right "
    "to use. source_url and license say where this file came from; left out they are kept "
    "when the bytes are the same and cleared when they differ.",
    response_description="The entry.",
    responses=_CAD_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"format": "binary"}}},
        }
    },
)
async def put_hardware_file(
    hardware_id: HardwareId,
    name: Annotated[str, Query(description="File name, with its extension.")],
    request: Request,
    db: DB,
    settings: Config,
    key: TransferInventoryKey,
    source_id: SourceId = None,
    source_url: Annotated[
        str | None,
        Query(description="Where this file came from, an http or https address."),
    ] = None,
    license: Annotated[str | None, Query(description="Its licence, such as CC-BY-4.0.")] = None,
):
    actor, auth = key
    viewer = _inventory(actor, auth)
    await db.commit()
    out = await hardware_cad.upload(
        db, settings, viewer, hardware_id, name, request, source_id, source_url, license
    )
    return _library_urls(out)


@router.get(
    "/hardware/{hardware_id}/files.zip",
    response_class=FileResponse,
    summary="Download all of an entry's files",
    description="A zip of the files as they were uploaded.",
    responses=_FILE,
)
async def download_hardware_files(hardware_id: HardwareId, db: DB, settings: Config, actor: Key):
    return download(*await hardware_cad.archive(db, settings, hardware_id), temporary=True)


@router.get(
    "/hardware/{hardware_id}/files/{file_id}",
    response_class=FileResponse,
    summary="Download an entry's file",
    description="The file as it was uploaded. Range requests work.",
    responses=_FILE,
)
async def download_hardware_file(
    hardware_id: HardwareId,
    file_id: HardwareFileId,
    db: DB,
    settings: Config,
    actor: TransferKey,
):
    return download(*await hardware_cad.stored(db, settings, hardware_id, file_id))


@router.patch(
    "/hardware/{hardware_id}/cad",
    response_model=HardwareOut,
    summary="Set what is drawn and how it sits",
    description="Which file, its unit, rotation and seat; only the fields sent change.",
    response_description="The entry.",
    responses=_CAD_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {}, "example": {"seat": [0, 0, 1]}}},
        }
    },
)
async def patch_hardware_cad(
    hardware_id: HardwareId, request: Request, db: DB, settings: Config, key: InventoryKey
):
    viewer = _inventory(*key)
    await db.commit()
    body = await read_body(request)
    return _library_urls(await hardware_cad.set_pose(db, settings, viewer, hardware_id, body))


@router.get(
    "/hardware/{hardware_id}/cad/mesh",
    response_class=FileResponse,
    summary="Get the mesh of an entry's drawn file",
    description="A GLB of at most 5000 triangles in the file's own axes and unit; a point p of "
    "it is at rotation * (unit * p) + seat.",
    responses={
        200: {"description": "The mesh.", "content": {"model/gltf-binary": {}}},
        **errors({404: "No such file, or not converted."}),
    },
)
async def get_hardware_cad_mesh(
    hardware_id: HardwareId,
    request: Request,
    db: DB,
    settings: Config,
    actor: Key,
    source_id: SourceId = None,
):
    found = await hardware_cad.mesh(db, settings, hardware_id, source_id)
    return mesh_response(found, request)


@router.post(
    "/hardware",
    response_model=HardwareAddOut,
    summary="Add hardware",
    description="Adds parts to the shared catalogue. Each entry answers added, exists or "
    "invalid. The key needs both the library and the inventory scope.",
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
    user_id, _ = _inventory(actor, auth)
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
    "by hardware_id, or by spec or text (a size as written), which add it to the catalogue. "
    "Each entry answers saved or "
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
update_hardware.body_model = HardwarePatchIn
patch_hardware_cad.body_model = CadPoseIn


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
