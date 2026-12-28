"""The ``inventory`` scope: spools, materials, new hardware and hardware stock. A person's
own spools only, and nothing that feeds a printer's tray data."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools.common import body_param, read, write
from app.mcp_tools.guide_answers import compact
from app.models.inventory import Spool, SpoolSlot
from app.models.library import Material
from app.schemas.hardware import Category, HardwareAddIn
from app.schemas.hardware_stock import StockSaveIn
from app.schemas.inventory import MAX_GRAMS, SpoolCreate
from app.schemas.materials import MaterialCreate, MaterialOut
from app.services import (
    assemblies,
    file_ops,
    hardware,
    hardware_stock,
    library,
    materials,
    spool_ops,
    spoolman,
)
from app.services.library_ops import Actor, OpError, require_write
from app.services.spool_inventory import is_low_stock, remaining_g

SCOPE = "inventory"
_PAGE = 100
MAX_NEW_PER_HOUR = 30
_Grams = Field(None, ge=0, le=MAX_GRAMS, allow_inf_nan=False)
_TRAY_FIELDS = {
    "tray_uuid",
    "tray_info_idx",
    "orca_preset",
    "nozzle_temp_min",
    "nozzle_temp_max",
    "slot",
}
_NOT_NULL = ("material_type", "label_weight_g", "weight_used_g", "low_stock_g")


class SpoolFields(BaseModel):
    """What may be set on a spool; only the fields given change."""

    model_config = ConfigDict(extra="forbid")

    material_type: str | None = Field(None, min_length=1, max_length=64)
    material_id: int | None = Field(None, gt=0, lt=2**63)
    brand: str | None = Field(None, max_length=128)
    color_name: str | None = Field(None, max_length=128)
    color_hex: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    label_weight_g: float | None = _Grams
    empty_weight_g: float | None = _Grams
    weight_used_g: float | None = _Grams
    low_stock_g: float | None = _Grams
    cost_per_kg: float | None = _Grams
    location_id: int | None = Field(None, gt=0, lt=2**63)


def _row(s: Spool, loaded: bool, user_id: int) -> dict[str, Any]:
    return {
        "id": s.id,
        "material_type": s.material_type,
        "material_id": s.material_id,
        "brand": s.brand,
        "color_name": s.color_name,
        "color_hex": s.color_hex,
        "label_weight_g": s.label_weight_g,
        "empty_weight_g": s.empty_weight_g,
        "weight_used_g": s.weight_used_g,
        "remaining_g": remaining_g(s),
        "low_stock": is_low_stock(s),
        "low_stock_g": s.low_stock_g,
        "cost_per_kg": s.cost_per_kg,
        "location_id": s.location_id,
        "location": s.location,
        "loaded_in_printer": loaded,
        "archived": s.archived_at is not None,
        "editable": s.created_by_user_id == user_id,
    }


def _checked(fields: object) -> dict[str, Any]:
    if isinstance(fields, dict) and (refused := sorted(_TRAY_FIELDS & fields.keys())):
        raise OpError(
            422,
            "not_allowed",
            f"{', '.join(refused)} feed the printer's tray data: set them in the app",
        )
    data = assemblies.parse_body(SpoolFields, fields).model_dump(exclude_unset=True)
    if empty := [k for k in _NOT_NULL if k in data and data[k] is None]:
        raise OpError(422, "invalid", f"{', '.join(empty)} cannot be empty: leave it out")
    return data


async def _save(
    db: AsyncSession, settings: Settings, actor: Actor, spool_id: int | None, data: dict
) -> Spool:
    if spool_id is None:
        if "material_type" not in data:
            raise OpError(422, "invalid", "a new spool needs material_type, such as PLA")
        data = {k: v for k, v in data.items() if v is not None}
        body = assemblies.parse_body(SpoolCreate, data)
        return await spool_ops.create(db, body.model_dump(), actor.user_id)
    spool = await db.get(Spool, spool_id) if 0 < spool_id < 2**63 else None
    if spool is None:
        raise OpError(404, "not_found", f"spool {spool_id} not found: see list_spools")
    if spool.created_by_user_id != actor.user_id:
        raise OpError(
            403,
            "not_owner",
            "you can only change spools you added; make your own with save_spool without spool_id",
        )
    if (
        "weight_used_g" in data
        and spool.spoolman_id is not None
        and (await spoolman.get_config(db)).mode == "authoritative"
    ):
        raise OpError(
            409,
            "spoolman_owns_weight",
            "this spool's used weight comes from Spoolman: change it there",
        )
    if data.get("material_type", spool.material_type) != spool.material_type and (
        await spool_ops.slot_printer_ids(db, spool.id)
    ):
        raise OpError(
            409,
            "loaded",
            "this spool is loaded in a printer: change its material_type in the app "
            "(colour may be changed here)",
        )
    return await spool_ops.update(db, settings, spool, data)


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        f"Filament spools with remaining grams, {_PAGE} per page. editable marks your own; "
        "q matches brand, colour or material.",
        title="List filament spools",
        read_only=True,
    )
    async def list_spools(
        ctx: Context,
        q: str | None = None,
        mine: bool = False,
        archived: bool = False,
        page: int = 1,
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            if not 1 <= page <= 1_000_000 or (q is not None and "\x00" in q):
                raise OpError(422, "invalid", "page must be 1 or more, and q plain text")
            where = [Spool.archived_at.is_not(None) if archived else Spool.archived_at.is_(None)]
            if mine:
                where.append(Spool.created_by_user_id == actor.user_id)
            if q:
                like = f"%{library._escape_like(q)}%"
                columns = (Spool.brand, Spool.color_name, Spool.material_type)
                where.append(or_(*(c.ilike(like, escape="\\") for c in columns)))
            total = await db.scalar(select(func.count(Spool.id)).where(*where))
            rows = (
                await db.scalars(
                    select(Spool)
                    .where(*where)
                    .order_by(Spool.id)
                    .offset((page - 1) * _PAGE)
                    .limit(_PAGE)
                )
            ).all()
            loaded = set(
                await db.scalars(
                    select(SpoolSlot.spool_id).where(SpoolSlot.spool_id.in_([s.id for s in rows]))
                )
            )
            return {
                "items": [_row(s, s.id in loaded, actor.user_id) for s in rows],
                "total": total or 0,
            }

        return await read(app, ctx, op)

    @tool(
        "Add a spool of your own (leave spool_id out; needs material_type), or change one you "
        "added: only the fields given. Weights are grams; to record filament used, set "
        "weight_used_g to the new total. Refused: others' spools, tray and slicer preset "
        "fields, nozzle temperatures, loading into a printer and changing a loaded spool's "
        "material_type.",
        title="Add or change a filament spool",
        idempotent=False,
    )
    async def save_spool(
        ctx: Context, spool: body_param(SpoolFields), spool_id: int | None = None
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            row = await _save(db, settings, actor, spool_id, _checked(spool))
            loaded = bool(await spool_ops.slot_printer_ids(db, row.id))
            return _row(row, loaded, actor.user_id)

        return await write(app, ctx, "save_spool", op)

    @tool(f"The shared material list, {_PAGE} per page.", title="List materials", read_only=True)
    async def list_materials(ctx: Context, page: int = 1) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            if not 1 <= page <= 1_000_000:
                raise OpError(422, "invalid", "page must be 1 or more")
            rows = await materials.list_materials(db)  # a short catalog: paged here
            items = rows[(page - 1) * _PAGE : page * _PAGE]
            return {"items": [m.model_dump() for m in items], "total": len(rows)}

        return await read(app, ctx, op)

    @tool(
        "Add a material to the shared list. Check list_materials first: an existing name is "
        "refused, and entries are never changed here. At most 30 an hour.",
        title="Create a material",
        idempotent=False,
    )
    async def create_material(ctx: Context, material: body_param(MaterialCreate)) -> MaterialOut:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> MaterialOut:
            body = assemblies.parse_body(MaterialCreate, material)
            taken = await db.scalar(
                select(Material.name).where(func.lower(Material.name) == body.name.lower()).limit(1)
            )
            if taken is not None:
                raise OpError(409, "exists", f"material {taken!r} already exists: use it")
            await file_ops.count_hourly(
                settings,
                "material",
                actor.user_id,
                MAX_NEW_PER_HOUR,
                f"at most {MAX_NEW_PER_HOUR} new materials an hour: try again later",
            )
            return await materials.create_material(db, **body.model_dump())

        return await write(app, ctx, "create_material", op)

    @tool(
        "Add common parts to the shared hardware catalogue, up to 100 in one call; existing "
        "entries are never changed. Each answers added, exists, invalid (say what to fix) or "
        "limited (hourly limit: retry later), with the id to use in a guide. Names are built "
        "from the spec. Lengths in mm.",
        title="Add hardware",
        idempotent=True,
        structured=False,
    )
    async def add_hardware(
        ctx: Context, hardware_list: body_param(HardwareAddIn, "The parts to add")
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            require_write(actor)  # the REST route asks for library:write too
            done = await hardware.add(db, settings, actor.user_id, hardware_list, added_by_ai=True)
            results = []
            for r in done.results:
                entry = {"index": r.index, "status": r.status}
                if r.item:
                    entry |= {"id": r.item.id, "name": r.item.name}
                if r.error:
                    entry["error"] = r.error[:200]
                results.append(entry)
            return _json({"results": results})

        return await write(app, ctx, "add_hardware", op)

    @tool(
        "How many of each hardware part people have, by category and name. owner 'me' is the "
        "signed-in person, whose stock builds and projects count; 'all' is everyone's. Rows: "
        "hardware_id, name, owner, total, and parts, one per maker (id, source_id, maker, "
        "quantity, price, place; no source_id: maker not known). A long list ends with "
        "next_cursor: pass it back as cursor.",
        title="List hardware stock",
        read_only=True,
        structured=False,
    )
    async def list_hardware_stock(
        ctx: Context,
        query: Annotated[str | None, Field(description="Search text, such as m3 8")] = None,
        category: Annotated[Category | None, Field(description="Only this category")] = None,
        owner: Annotated[Literal["me", "all"], Field(description="Whose stock")] = "me",
        cursor: Annotated[
            str | None, Field(description="next_cursor of the last answer, with the same filters")
        ] = None,
        limit: Annotated[int, Field(description="Rows in one answer, 1-200")] = 50,
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            found = await hardware_stock.page(
                db,
                actor.user_id,
                lambda _: False,
                owner=owner,
                q=query,
                category=category,
                cursor=cursor,
                limit=limit,
            )
            rows = [
                {
                    "hardware_id": s.hardware.id,
                    "name": s.hardware.name,
                    "owner": s.owner.name,
                    "total": s.total,
                    "parts": [
                        compact(
                            {
                                "id": p.id,
                                "source_id": p.source and p.source.id,
                                "maker": hardware.maker(p.source),
                                "quantity": p.quantity,
                                "price": p.unit_cost,
                                "place": p.location and p.location.name,
                            }
                        )
                        for p in s.parts
                    ],
                }
                for s in found.items
            ]
            out = {"total": found.total, "items": rows, "next_cursor": found.next_cursor}
            return _json(out)

        return await read(app, ctx, op)

    @tool(
        "Save amounts of the signed-in person's own hardware stock, counted per maker. Name a "
        "part by hardware_id (find_hardware) or by spec, which adds it to the catalogue, and "
        "its maker by source_id or brand and part_number (none: not known). Use `quantity` after a "
        "count, `add` after buying. Never lower stock because of a build: the person does that "
        "with Finish build. Only the fields given change. Each entry answers saved or invalid.",
        title="Save hardware stock",
        idempotent=False,
        structured=False,
    )
    async def save_hardware_stock(
        ctx: Context, stock: body_param(StockSaveIn, "The amounts to save")
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            user_id = actor.user_id
            done = await hardware_stock.save(
                db, settings, user_id, lambda o: o == user_id, stock, added_by_ai=True
            )
            results = []
            for r in done.results:
                entry: dict[str, Any] = {"index": r.index, "status": r.status}
                if r.stock:
                    part = next(p for p in r.stock.parts if p.id == r.stock_id)
                    entry |= {
                        "id": r.stock_id,
                        "hardware_id": r.stock.hardware.id,
                        "name": r.stock.hardware.name,
                        "quantity": part.quantity,
                        "total": r.stock.total,
                    }
                if r.error:
                    entry |= {"code": r.error.code, "error": r.error.message[:200]}
                results.append(entry)
            return _json({"results": results})

        return await write(app, ctx, "save_hardware_stock", op)
