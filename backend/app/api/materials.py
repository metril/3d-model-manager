"""Materials: global listing (with print counts) + CRUD (R13c)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.db import get_db
from app.schemas.materials import MaterialCreate, MaterialOut, MaterialUpdate
from app.services import materials as materials_service
from app.services import ownership

router = APIRouter(tags=["materials"])


@router.get("/materials", response_model=list[MaterialOut])
async def list_materials(
    db: AsyncSession = Depends(get_db), ctx: AuthContext = Depends(require_session)
) -> list[MaterialOut]:
    rows = await materials_service.list_materials(db)
    await ownership.stamp_shared(db, ctx, [(m, None) for m in rows])
    return rows


@router.post(
    "/materials",
    status_code=status.HTTP_201_CREATED,
    response_model=MaterialOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def create_material(
    payload: MaterialCreate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> MaterialOut:
    out = await materials_service.create_material(
        db,
        name=payload.name,
        kind=payload.kind,
        color=payload.color,
        vendor=payload.vendor,
        notes=payload.notes,
    )
    await ownership.stamp_shared(db, ctx, [(out, None)])
    return out


@router.patch(
    "/materials/{material_id}",
    response_model=MaterialOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def update_material(
    material_id: int,
    payload: MaterialUpdate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> MaterialOut:
    ownership.require_shared_admin(ctx, "materials", "change")
    out = await materials_service.update_material(
        db, material_id, payload.model_dump(exclude_unset=True)
    )
    await ownership.stamp_shared(db, ctx, [(out, None)])
    return out


@router.delete(
    "/materials/{material_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def delete_material(
    material_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> None:
    ownership.require_shared_admin(ctx, "materials", "delete")
    await materials_service.delete_material(db, material_id)
