"""Session routes of hardware stock. The rules are in ``services.hardware_stock``."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.hardware import Category
from app.schemas.hardware_stock import StockOut, StockPage, StockSaveOut
from app.services import hardware_stock, ownership
from app.services.http_names import content_disposition_attachment
from app.services.mcp_guard import deny_over_mcp

router = APIRouter(tags=["hardware stock"], route_class=LibraryRoute)

_WRITE = [Depends(require_perm("inventory:write"))]


def _editor(ctx: AuthContext) -> hardware_stock.CanEdit:
    """``ownership.can_edit`` on plain values, which outlast a commit."""
    may, admin, user_id = ctx.can("inventory:write"), ctx.is_admin, ctx.user.id
    return lambda owner: may and (admin or owner == user_id)


@router.get("/hardware-stock", response_model=StockPage)
async def list_stock(
    owner: str = "me",
    q: str | None = None,
    category: Category | None = None,
    location_id: int | None = None,
    cursor: str | None = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await hardware_stock.page(
        db,
        ctx.user.id,
        lambda o: ownership.can_edit(ctx, o, "inventory:write"),
        owner=owner,
        q=q,
        category=category,
        location_id=location_id,
        cursor=cursor,
        limit=limit,
    )


@router.get("/hardware-stock/export.csv", response_class=Response)
async def export_stock(
    db: AsyncSession = Depends(get_db), ctx: AuthContext = Depends(require_session)
):
    return Response(
        await hardware_stock.export_csv(db, ctx.user.id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": content_disposition_attachment("hardware-stock.csv")},
    )


@router.post("/hardware-stock", response_model=StockSaveOut, dependencies=_WRITE)
async def save_stock(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    user_id, can_edit = ctx.user.id, _editor(ctx)
    await db.commit()
    return await hardware_stock.save(db, settings, user_id, can_edit, await read_body(request))


@router.patch("/hardware-stock/{stock_id}", response_model=StockOut, dependencies=_WRITE)
async def update_stock(
    stock_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    can_edit = _editor(ctx)
    await db.commit()
    body = await read_body(request)
    return await hardware_stock.update(db, settings, can_edit, stock_id, body)


@router.delete(
    "/hardware-stock/{stock_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_WRITE
)
async def delete_stock(
    stock_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    deny_over_mcp()
    await hardware_stock.delete(db, settings, _editor(ctx), stock_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
