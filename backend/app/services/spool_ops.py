"""Spool rows, for the web routes (``app.api.spools``) and the MCP tools."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models.inventory import Spool, SpoolSlot, StorageLocation
from app.models.library import Material
from app.schemas.inventory import SpoolSlotOut
from app.services import printer_events


async def get_or_404(db: AsyncSession, spool_id: int) -> Spool:
    spool = await db.get(Spool, spool_id)
    if spool is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "spool not found")
    return spool


async def slot_for(db: AsyncSession, spool_id: int) -> SpoolSlotOut | None:
    row = (
        (await db.execute(select(SpoolSlot).where(SpoolSlot.spool_id == spool_id)))
        .scalars()
        .first()
    )
    if row is None:
        return None
    return SpoolSlotOut(printer_id=row.printer_id, ams_unit=row.ams_unit, slot=row.slot)


async def check_location(db: AsyncSession, location_id: int | None) -> None:
    if location_id is not None and await db.get(StorageLocation, location_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "location not found")


async def check_material(db: AsyncSession, material_id: int | None) -> None:
    if material_id is not None and await db.get(Material, material_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "material not found")


async def slot_printer_ids(db: AsyncSession, spool_id: int) -> list[int]:
    return list(
        (await db.scalars(select(SpoolSlot.printer_id).where(SpoolSlot.spool_id == spool_id)))
        .unique()
        .all()
    )


async def wake_slot_printers(db: AsyncSession, settings: Settings, spool_id: int) -> None:
    """The spool shows on its printer's AMS tray in the status: refresh it."""
    for pid in await slot_printer_ids(db, spool_id):
        await printer_events.anotify_spools_url(settings.redis_url, pid)


async def create(db: AsyncSession, data: dict[str, Any], user_id: int) -> Spool:
    """A new spool owned by ``user_id``; ``data`` is a validated ``SpoolCreate``."""
    await check_location(db, data.get("location_id"))
    await check_material(db, data.get("material_id"))
    spool = Spool(**data, created_by_user_id=user_id)
    db.add(spool)
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "tray_uuid already in use") from e
    await db.refresh(spool)
    return spool


async def update(db: AsyncSession, settings: Settings, spool: Spool, data: dict[str, Any]) -> Spool:
    """Apply a validated, ``exclude_unset`` ``SpoolUpdate``. The caller has
    checked that the person may edit ``spool``."""
    data = dict(data)
    archived = data.pop("archived", None)
    await check_location(db, data.get("location_id"))
    await check_material(db, data.get("material_id"))
    if "last_dried_at" in data:  # hand-edited stamp: old temp/hours no longer describe it
        data.setdefault("last_dried_temp_c", None)
        data.setdefault("last_dried_hours", None)
    for key, value in data.items():
        setattr(spool, key, value)
    if archived is True and spool.archived_at is None:
        spool.archived_at = datetime.now(UTC)
    elif archived is False:
        spool.archived_at = None
    spool_id = spool.id
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "tray_uuid already in use") from e
    await wake_slot_printers(db, settings, spool_id)
    await db.refresh(spool)
    return spool
