"""The ``inventory`` scope: spools, materials, new hardware and hardware stock. A person's
own spools only, and nothing that feeds a printer's tray data."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools import answers
from app.mcp_tools.common import UploadTransfer, body_param, read, request_state, write
from app.mcp_tools.guide_answers import compact
from app.models.inventory import Spool, SpoolSlot, StorageLocation
from app.models.library import Material
from app.schemas.hardware import CadPoseIn, Category, HardwareAddIn, HardwareUpdateIn
from app.schemas.hardware_stock import StockSaveIn
from app.schemas.inventory import MAX_GRAMS, SpoolCreate
from app.schemas.materials import MaterialCreate, MaterialOut
from app.services import (
    assemblies,
    file_ops,
    hardware,
    hardware_cad,
    hardware_stock,
    library,
    materials,
    spool_ops,
    spoolman,
    transfer_tickets,
)
from app.services.library_ops import Actor, OpError, require_write
from app.services.spool_inventory import is_low_stock, remaining_g

SCOPE = "inventory"
_PAGE = 100
MAX_NEW_PER_HOUR = 30


def _grams(description: str) -> Any:
    return Field(None, ge=0, le=MAX_GRAMS, allow_inf_nan=False, description=description)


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

    material_type: str | None = Field(
        None,
        min_length=1,
        max_length=64,
        description="Such as PLA or PETG. A new spool needs it",
    )
    material_id: int | None = Field(
        None, gt=0, lt=2**63, description="Entry of the material list, from list_materials"
    )
    brand: str | None = Field(None, max_length=128, description="Maker")
    color_name: str | None = Field(None, max_length=128, description="Such as Galaxy Black")
    color_hex: str | None = Field(
        None, pattern=r"^#[0-9A-Fa-f]{6}$", description="Color as #RRGGBB"
    )
    label_weight_g: float | None = _grams("Filament on a full spool, grams. New: 1000")
    empty_weight_g: float | None = _grams("Weight of the empty reel, grams")
    weight_used_g: float | None = _grams("Total used so far (not the last print), grams. New: 0")
    low_stock_g: float | None = _grams("Low stock below this many grams left. New: 100")
    cost_per_kg: float | None = _grams("Price per kg")
    location_id: int | None = Field(
        None,
        gt=0,
        lt=2**63,
        description="Storage place, an id from the locations of list_spools",
    )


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
        f"Filament spools, everyone's, {_PAGE} per page, by id. Each has material, brand, "
        "color, weights in grams with remaining_g, low_stock, location, loaded_in_printer and "
        "editable (true: yours, so save_spool can change it). Returns total, items and locations:"
        " every storage place (id, name), for location_id. A long page ends with next_cursor: "
        "pass it back as cursor.",
        title="List filament spools",
        read_only=True,
    )
    async def list_spools(
        ctx: Context,
        q: Annotated[
            str | None,
            Field(description="Text in the brand, color name or material type"),
        ] = None,
        mine: Annotated[bool, Field(description="Only spools you added")] = False,
        archived: Annotated[
            bool, Field(description="The archived spools instead of the current ones")
        ] = False,
        page: Annotated[int, Field(description="From 1")] = 1,
        cursor: Annotated[
            str | None, Field(description="next_cursor of the last answer, with the same page")
        ] = None,
    ) -> str:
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
            places = await db.execute(
                select(StorageLocation.id, StorageLocation.name).order_by(StorageLocation.name_key)
            )
            return {
                "items": [_row(s, s.id in loaded, actor.user_id) for s in rows],
                "total": total or 0,
                "locations": [{"id": i, "name": name} for i, name in places],
            }

        return answers.paged(
            await read(app, ctx, op),
            ("items", "locations"),
            cursor,
            of=("list_spools", q, mine, archived, page),
            by_id=True,
        )

    @tool(
        "Add a filament spool of your own (leave spool_id out; material_type is needed), or "
        "change one you added: only the fields given change, and their old values are not "
        "kept (no undo). To record filament used, set "
        "weight_used_g to the new total. Refused: others' spools, tray and slicer preset "
        "fields, nozzle temperatures, loading into a printer, changing a loaded spool's "
        "material_type, and used weight that Spoolman owns. Returns the spool.",
        title="Add or change a filament spool",
        destructive=True,
        idempotent=False,
    )
    async def save_spool(
        ctx: Context,
        spool: body_param(SpoolFields, "The fields to set"),
        spool_id: Annotated[
            int | None,
            Field(description="From list_spools; leave out to add a new spool"),
        ] = None,
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            row = await _save(db, settings, actor, spool_id, _checked(spool))
            loaded = bool(await spool_ops.slot_printer_ids(db, row.id))
            return answers.compact(_row(row, loaded, actor.user_id))

        return await write(app, ctx, "save_spool", op)

    @tool(
        f"The material list everyone shares, {_PAGE} per page, by id: id, name, kind, color, "
        "vendor, notes. Use an id as a spool's material_id. A long page ends with "
        "next_cursor: pass it back as cursor.",
        title="List materials",
        read_only=True,
    )
    async def list_materials(
        ctx: Context,
        page: Annotated[int, Field(description="From 1")] = 1,
        cursor: Annotated[
            str | None, Field(description="next_cursor of the last answer, with the same page")
        ] = None,
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            if not 1 <= page <= 1_000_000:
                raise OpError(422, "invalid", "page must be 1 or more")
            # A short catalog: paged here, by id so that a new one shifts nothing.
            rows = sorted(await materials.list_materials(db), key=lambda m: m.id)
            items = rows[(page - 1) * _PAGE : page * _PAGE]
            return {"items": [m.model_dump() for m in items], "total": len(rows)}

        found = await read(app, ctx, op)
        return answers.paged(found, ("items",), cursor, of=("list_materials", page), by_id=True)

    @tool(
        "Add a material to the list everyone shares. Check list_materials first: an existing "
        "name is refused, and entries are never changed or removed here. At most 30 an hour. "
        "Returns the entry.",
        title="Create a material",
        idempotent=False,
    )
    async def create_material(
        ctx: Context, material: body_param(MaterialCreate, "The new material")
    ) -> MaterialOut:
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
        "Add parts to the shared hardware catalogue, any number in one call; existing entries "
        "are never changed. Each answers added, exists or invalid (say what to fix), with the "
        "id to use in a guide. Names are built from the spec. Lengths in mm. Anything without "
        "its own category is category custom with a kind. brand, part_number and hole_mm name "
        "a maker's version: it is added to the entry's sources, also of one that exists.",
        title="Add hardware",
        idempotent=True,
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
        "Change a catalogue entry you added (spec, notes), or with source_id a maker you "
        "added (brand, part_number, hole_mm, url, notes): only the fields sent. spec cannot "
        "change while someone else's guide or stock uses the entry. A new maker: add_hardware "
        "with the entry's spec.",
        title="Update hardware",
        destructive=True,
        idempotent=True,
    )
    async def update_hardware(
        ctx: Context,
        hardware_id: Annotated[int, Field(description="Catalogue entry id, from find_hardware")],
        changes: body_param(HardwareUpdateIn, "What to change"),
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            require_write(actor)
            viewer = (actor.user_id, False)
            wanted = assemblies.parse_body(HardwareUpdateIn, changes)
            sent = wanted.model_dump(mode="json", exclude_unset=True)
            if (source_id := sent.pop("source_id", None)) is None:
                await hardware.update(db, settings, viewer, hardware_id, sent)
            else:
                own = lambda creator: creator == actor.user_id  # noqa: E731
                await hardware.update_source(db, settings, own, hardware_id, source_id, sent)
            return _json(hardware.short(await hardware.get(db, hardware_id, viewer)))

        return await write(app, ctx, "update_hardware", op)

    @tool(
        "How to give a catalogue entry a file (CAD, data sheet, picture); the first STL, 3MF, "
        "OBJ, STEP or IGES one is drawn in guides: send the returned request with the file as the "
        "raw body. Where Authorization says <your key>, put your API key there. Only a file the "
        "user has or has asked you to send; never collect files from supplier sites. The server "
        "does not download from addresses. source_id: a file of that maker's version only. "
        "Only who added the entry, or that maker, can; the same name replaces.",
        title="Get hardware CAD upload",
        read_only=True,
    )
    async def get_hardware_cad_upload(
        ctx: Context,
        hardware_id: Annotated[int, Field(description="Catalogue entry id, from find_hardware")],
        filename: Annotated[str, Field(description="The file's name, with its extension")],
        source_id: Annotated[
            int | None, Field(description="Of this maker (sources[].id); none: of the entry")
        ] = None,
    ) -> UploadTransfer:
        state = request_state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> UploadTransfer:
            require_write(actor)
            viewer = (actor.user_id, False)
            await hardware_cad.check(db, viewer, hardware_id, filename, source_id)
            auth = state["mcp_auth"]
            authorization = "Bearer <your key>"
            if auth.kind != "key":
                target = transfer_tickets.hardware_upload_target(hardware_id, filename, source_id)
                authorization = f"Bearer {transfer_tickets.mint(settings, auth.key.id, target)}"
            url = f"{state['mcp_origin']}/api/ext/v2/library/hardware/{hardware_id}/files"
            of = "" if source_id is None else f"&source_id={source_id}"
            return UploadTransfer(
                method="PUT",
                url=f"{url}?name={quote(filename)}{of}",
                headers={
                    "Authorization": authorization,
                    "Content-Type": "application/octet-stream",
                },
                max_bytes=state["mcp_max_upload"],
            )

        return await write(app, ctx, "get_hardware_cad_upload", build, audit=False)

    @tool(
        "How a hardware entry's CAD file sits, or which file is drawn (file_id; the drawn one "
        "stays until it is converted, see chosen): unit (mm or "
        "inch), rotation (quaternion x, y, z, "
        "w) and seat (shift, mm): a point p of the file is at rotation * (unit * p) + seat, "
        "with the seat at 0 and z out of the hole. Only the fields sent change. For entries "
        "whose pose_sure is false: check with get_guide_step_image. source_id (or a maker's "
        "file_id): that maker's file.",
        title="Set hardware CAD pose",
        idempotent=True,
    )
    async def set_hardware_cad_pose(
        ctx: Context,
        hardware_id: Annotated[int, Field(description="Catalogue entry id, from find_hardware")],
        pose: body_param(CadPoseIn, "What to change"),
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            require_write(actor)
            viewer = (actor.user_id, False)
            item = await hardware_cad.set_pose(db, settings, viewer, hardware_id, pose)
            sent = assemblies.parse_body(CadPoseIn, pose)
            of = sent.source_id
            if sent.file_id is not None:
                of = next(f.source_id for f in item.files if f.id == sent.file_id)
            cad = item.cad if of is None else next(s.cad for s in item.sources if s.id == of)
            out = cad.model_dump(
                mode="json", include={"state", "pose", "pose_sure", "size_differs"}
            )
            # A file chosen but not drawn (yet): the fields above are of the drawn one.
            chosen = next((f for f in item.files if f.id == sent.file_id), None)
            if chosen is not None and chosen.cad_state:
                out["chosen"] = chosen.model_dump(include={"id", "cad_state", "cad_error"})
            return _json(out)

        return await write(app, ctx, "set_hardware_cad_pose", op)

    @tool(
        "How many of each hardware part people have, by category and name. owner 'me' is the "
        "signed-in person, whose stock builds and projects count; 'all' is everyone's. Rows: "
        "hardware_id, name, owner, total, and parts, one per maker (id, source_id, maker, "
        "quantity, price, place; no source_id: maker not known). A long list ends with "
        "next_cursor: pass it back as cursor.",
        title="List hardware stock",
        read_only=True,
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
        "part by hardware_id (find_hardware), or by spec or text (as written, such as 'M3x8 "
        "socket head'), which add it to the catalogue when it is missing, and "
        "its maker by source_id or brand and part_number (none: not known). Use `quantity` after a "
        "count, `add` after buying. Never lower stock because of a build: the person does that "
        "with Finish build. Only the fields given change. Each entry answers saved or invalid.",
        title="Save hardware stock",
        idempotent=False,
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
