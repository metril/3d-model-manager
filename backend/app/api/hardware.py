"""Session routes of the shared hardware catalogue."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.hardware import (
    Category,
    HardwareAddOut,
    HardwareFileOut,
    HardwareGroupPage,
    HardwareKind,
    HardwareListed,
    HardwareListedPage,
    HardwareOut,
    HardwareSourceOut,
)
from app.schemas.hardware_import import CHOICE_MAX_BODY, DeleteIn, DeleteOut
from app.services import hardware, hardware_cad, hardware_export, hardware_stock
from app.services.assemblies import parse_body
from app.services.hardware import Filters as Filtered
from app.services.http_names import content_disposition_attachment
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp

router = APIRouter(tags=["hardware"], route_class=LibraryRoute)

_WRITE = [Depends(require_perm("inventory:write"))]


def _filters(
    thread: str | None = None,
    head: str | None = None,
    length_from: float | None = None,
    length_to: float | None = None,
    max_outside_diameter: float | None = None,
    mine: bool = False,
    ctx: AuthContext = Depends(require_session),
) -> Filtered:
    stock_of = ctx.user.id if mine else None
    return Filtered(thread, head, length_from, length_to, max_outside_diameter, stock_of)


@router.get("/hardware/groups", response_model=HardwareGroupPage)
async def list_hardware_groups(
    q: str | None = None,
    category: Category | None = None,
    kind: str | None = None,
    page_size: int = 100,
    cursor: str | None = None,
    filters: Filtered = Depends(_filters),
    db: AsyncSession = Depends(get_db),
):
    return await hardware.groups(
        db,
        q=q,
        category=category,
        kind=kind,
        filters=filters,
        page_size=page_size,
        cursor=cursor,
    )


@router.get("/hardware", response_model=HardwareListedPage)
async def list_hardware(
    q: str | None = None,
    category: Category | None = None,
    kind: str | None = None,
    page: int = 1,
    page_size: int = 100,
    cursor: str | None = None,
    group: str | None = None,
    sort: Literal["length"] | None = None,
    filters: Filtered = Depends(_filters),
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    viewer = (ctx.user.id, ctx.is_admin)
    found = await hardware.search(
        db,
        q=q,
        category=category,
        kind=kind,
        page=page,
        page_size=page_size,
        cursor=cursor,
        viewer=viewer,
        filters=filters,
        group=group,
        sort=sort,
    )
    mine = await hardware_stock.own_exact(db, ctx.user.id, [i.id for i in found.items])
    items = [HardwareListed(**i.model_dump(), mine=mine.get(i.id, 0)) for i in found.items]
    return HardwareListedPage(**found.model_dump(exclude={"items"}), items=items)


@router.post("/hardware", response_model=HardwareAddOut, dependencies=_WRITE)
async def add_hardware(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    user_id = ctx.user.id
    await db.commit()
    return await hardware.add(db, settings, user_id, await read_body(request))


@router.patch("/hardware/{hardware_id}", response_model=HardwareOut, dependencies=_WRITE)
async def update_hardware(
    hardware_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    viewer = (ctx.user.id, ctx.is_admin)
    await db.commit()
    return await hardware.update(db, settings, viewer, hardware_id, await read_body(request))


@router.post(
    "/hardware/{hardware_id}/sources", response_model=HardwareSourceOut, dependencies=_WRITE
)
async def add_source(
    hardware_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    user_id = ctx.user.id
    await db.commit()
    body = await read_body(request)
    return await hardware.add_source(db, settings, user_id, hardware_id, body)


def _own(ctx: AuthContext):
    admin, user_id = ctx.is_admin, ctx.user.id
    return lambda creator: admin or creator == user_id


@router.patch(
    "/hardware/{hardware_id}/sources/{source_id}",
    response_model=HardwareSourceOut,
    dependencies=_WRITE,
)
async def update_source(
    hardware_id: int,
    source_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    own = _own(ctx)
    await db.commit()
    body = await read_body(request)
    return await hardware.update_source(db, settings, own, hardware_id, source_id, body)


@router.delete(
    "/hardware/{hardware_id}/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_WRITE,
)
async def delete_source(
    hardware_id: int,
    source_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    deny_over_mcp()
    await hardware.delete_source(db, settings, _own(ctx), hardware_id, source_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/hardware/{hardware_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_WRITE
)
async def delete_hardware(
    hardware_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    deny_over_mcp()
    await hardware.delete(db, settings, (ctx.user.id, ctx.is_admin), hardware_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/hardware/delete", response_model=DeleteOut, dependencies=_WRITE)
async def delete_many_hardware(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """Every chosen entry that may go; the others are kept and counted."""
    deny_over_mcp()
    await db.commit()
    wanted = parse_body(DeleteIn, await read_body(request, CHOICE_MAX_BODY), CHOICE_MAX_BODY)
    if hardware_export.names_nothing(wanted):
        raise OpError(422, "invalid", "name what to delete: ids, groups or a match that narrows")
    where = hardware_export.selection(wanted, ctx.user.id)
    viewer = (ctx.user.id, ctx.is_admin)
    return await hardware.delete_many(
        db, settings, viewer, where, preview=wanted.count, digest=wanted.digest, start=wanted.start
    )


@router.get("/hardware/kinds", response_model=list[HardwareKind])
async def list_hardware_kinds(
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await hardware.kinds(db)


def download(path, name: str, *, temporary: bool = False) -> FileResponse:
    """The file as it was uploaded, as an attachment; ranges work."""
    return FileResponse(
        path,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": content_disposition_attachment(name),
        },
        background=BackgroundTask(path.unlink, missing_ok=True) if temporary else None,
    )


def shape_response(found: hardware_cad.Drawn) -> Response:
    headers = {
        "Content-Disposition": content_disposition_attachment(found.name),
        "Cache-Control": "private, no-cache",
        "X-Content-Type-Options": "nosniff",
        "X-Shape": "mm; seat at 0; axis +z; simplified, no threads",
    }
    if found.estimated:
        headers["X-Shape-Estimated"] = f"{found.estimated}: by proportion, not a standard"
    media = "model/step" if found.name.endswith("step") else "model/stl"
    return Response(found.body, media_type=media, headers=headers)


def mesh_response(found: tuple, request: Request) -> Response:
    path, blob_hash = found
    headers = {"Cache-Control": "private, no-cache", "ETag": f'"{blob_hash}"'}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(path, media_type="model/gltf-binary", headers=headers)


@router.get("/hardware/{hardware_id}", response_model=HardwareOut)
async def get_hardware(
    hardware_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await hardware.get(db, hardware_id, (ctx.user.id, ctx.is_admin))


@router.get("/hardware/{hardware_id}/files", response_model=list[HardwareFileOut])
async def list_hardware_files(
    hardware_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return (await hardware.get(db, hardware_id, None)).files


@router.put("/hardware/{hardware_id}/files", response_model=HardwareOut, dependencies=_WRITE)
async def put_hardware_file(
    hardware_id: int,
    name: str,
    request: Request,
    source_id: int | None = None,
    source_url: str | None = None,
    license: str | None = None,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    viewer = (ctx.user.id, ctx.is_admin)
    return await hardware_cad.upload(
        db, settings, viewer, hardware_id, name, request, source_id, source_url, license
    )


@router.get("/hardware/{hardware_id}/files.zip")
async def download_hardware_files(
    hardware_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return download(*await hardware_cad.archive(db, settings, hardware_id), temporary=True)


@router.get("/hardware/{hardware_id}/files/{file_id}")
async def download_hardware_file(
    hardware_id: int,
    file_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return download(*await hardware_cad.stored(db, settings, hardware_id, file_id))


@router.delete(
    "/hardware/{hardware_id}/files/{file_id}", response_model=HardwareOut, dependencies=_WRITE
)
async def delete_hardware_file(
    hardware_id: int,
    file_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    viewer = (ctx.user.id, ctx.is_admin)
    return await hardware_cad.remove(db, settings, viewer, hardware_id, file_id)


@router.get("/hardware/{hardware_id}/shape.{fmt}")
async def get_hardware_shape(
    hardware_id: int,
    fmt: str,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return shape_response(await hardware_cad.shape_file(db, hardware_id, fmt))


@router.patch("/hardware/{hardware_id}/cad", response_model=HardwareOut, dependencies=_WRITE)
async def patch_hardware_cad(
    hardware_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    viewer = (ctx.user.id, ctx.is_admin)
    body = await read_body(request)
    return await hardware_cad.set_pose(db, settings, viewer, hardware_id, body)


@router.get("/hardware/{hardware_id}/cad/mesh")
async def get_hardware_cad_mesh(
    hardware_id: int,
    request: Request,
    source_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return mesh_response(await hardware_cad.mesh(db, settings, hardware_id, source_id), request)
