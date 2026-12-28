"""Session routes of the shared hardware catalogue."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.hardware import Category, HardwareAddOut, HardwareOut, HardwarePage
from app.services import hardware
from app.services.mcp_guard import deny_over_mcp

router = APIRouter(tags=["hardware"], route_class=LibraryRoute)

_WRITE = [Depends(require_perm("inventory:write"))]


@router.get("/hardware", response_model=HardwarePage)
async def list_hardware(
    q: str | None = None,
    category: Category | None = None,
    page: int = 1,
    page_size: int = 100,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await hardware.search(db, q=q, category=category, page=page, page_size=page_size)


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
