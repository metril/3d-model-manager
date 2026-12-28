"""Session routes of the shared hardware catalogue."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.hardware import (
    Category,
    HardwareAddOut,
    HardwareListed,
    HardwareListedPage,
    HardwareOut,
    HardwareSourceOut,
)
from app.services import hardware, hardware_stock
from app.services.mcp_guard import deny_over_mcp

router = APIRouter(tags=["hardware"], route_class=LibraryRoute)

_WRITE = [Depends(require_perm("inventory:write"))]


@router.get("/hardware", response_model=HardwareListedPage)
async def list_hardware(
    q: str | None = None,
    category: Category | None = None,
    page: int = 1,
    page_size: int = 100,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    found = await hardware.search(db, q=q, category=category, page=page, page_size=page_size)
    mine = await hardware_stock.own_exact(db, ctx.user.id, [i.id for i in found.items])
    items = [HardwareListed(**i.model_dump(), mine=mine.get(i.id, 0)) for i in found.items]
    return HardwareListedPage(items=items, total=found.total)


@router.get("/hardware/{hardware_id}", response_model=HardwareOut)
async def get_hardware(
    hardware_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await hardware.get(db, hardware_id)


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
    admin = ctx.is_admin
    await db.commit()
    return await hardware.update(db, settings, admin, hardware_id, await read_body(request))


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
    await hardware.delete(db, settings, ctx.is_admin, hardware_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
