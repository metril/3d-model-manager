"""Print recipes: the reads and writes of ``app.api.profiles`` and of the MCP
recipe tools. As with profiles, the AI changes a recipe in place only when it is
the person's own and nothing that could still print reads it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, visible_printer_ids
from app.config import Settings
from app.models import Printer, PrintRecipe, SlicerProfile, SlicerVersion
from app.models.enums import Fanout, ProfileKind
from app.schemas.slicing import RecipeIn, RecipeOut, RecipeUpdate
from app.services import ownership, profile_ops, slicer_history
from app.services import queue as queue_service
from app.services.print_plan import recipe_compatibility_reason, recipe_scope_reason
from app.services.profile_names import ai_name, without_hidden

# What a recipe option may be over MCP (all on/off), and the plates the slicer knows.
OPTIONS = ("auto_orient", "arrange", "bed_levelling", "flow_cali", "timelapse")
BED_TYPES = (
    "cool_plate",
    "textured_cool_plate",
    "engineering_plate",
    "high_temp_plate",
    "textured_plate",
    "textured_pei_plate",
    "supertack_plate",
)
# What the AI may clear, and what that leaves.
_DEFAULTS: dict[str, Any] = {
    "filament_profile_ids": [],
    "bed_type": "textured_plate",
    "options": {},
    "target_printer_id": None,
    "target_printer_model": None,
}
RESETTABLE = tuple(_DEFAULTS)
_FIELDS = slicer_history._FIELDS[PrintRecipe]
_TARGET = ("target_printer_id", "target_printer_model", "printer_profile_id")


async def get_or_404(db: AsyncSession, recipe_id: int) -> PrintRecipe:
    recipe = await db.get(PrintRecipe, recipe_id)
    if recipe is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "recipe not found")
    return recipe


async def outs(db: AsyncSession, ctx: AuthContext, rows: Sequence[PrintRecipe]) -> list[RecipeOut]:
    """``RecipeOut`` rows with their process profile's name + layer height,
    resolved with one query for all recipes (no N+1)."""
    ids = {r.process_profile_id for r in rows} | {r.printer_profile_id for r in rows}
    found_rows: dict[int, tuple[str, float | None, float | None]] = {}
    if ids:
        found = await db.execute(
            select(
                SlicerProfile.id,
                SlicerProfile.name,
                SlicerProfile.layer_height_mm,
                SlicerProfile.nozzle_mm,
            ).where(SlicerProfile.id.in_(ids))
        )
        found_rows = {pid: (name, lh, nz) for pid, name, lh, nz in found.all()}
    out = []
    for row in rows:
        item = RecipeOut.model_validate(row, from_attributes=True)
        proc = found_rows.get(row.process_profile_id)
        printer = found_rows.get(row.printer_profile_id)
        item.process_profile_name = proc[0] if proc else None
        item.process_layer_height_mm = proc[1] if proc else None
        item.printer_profile_name = printer[0] if printer else None
        item.printer_nozzle_mm = printer[2] if printer else None
        out.append(item)
    await ownership.stamp(db, ctx, [(o, o.created_by_user_id) for o in out], perm="inventory:write")
    await slicer_history.stamp(db, SlicerVersion.recipe_id, [(o, o.id) for o in out])
    return out


async def validate(
    db: AsyncSession, ctx: AuthContext, data: dict[str, Any], *, existing: PrintRecipe | None
) -> None:
    merged = {
        "printer_profile_id": existing.printer_profile_id if existing else None,
        "process_profile_id": existing.process_profile_id if existing else None,
        "filament_profile_ids": existing.filament_profile_ids if existing else [],
        "fanout": existing.fanout if existing else Fanout.SINGLE,
        "n": existing.n if existing else None,
        "target_printer_id": existing.target_printer_id if existing else None,
    }
    merged.update({k: v for k, v in data.items() if k in merged})

    def bad(detail: str) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)

    printer_profile = await db.get(SlicerProfile, merged["printer_profile_id"])
    if printer_profile is None or printer_profile.kind != ProfileKind.PRINTER:
        raise bad("printer_profile_id must be a kind=printer profile")

    process_profile = await db.get(SlicerProfile, merged["process_profile_id"])
    if process_profile is None or process_profile.kind != ProfileKind.PROCESS:
        raise bad("process_profile_id must be a kind=process profile")

    for filament_id in merged["filament_profile_ids"] or []:
        if filament_id is None:
            continue
        filament_profile = await db.get(SlicerProfile, filament_id)
        if filament_profile is None or filament_profile.kind != ProfileKind.FILAMENT:
            raise bad(f"filament_profile_ids[{filament_id}] must be a kind=filament profile")

    if merged["fanout"] == Fanout.FIRST_N and not (merged["n"] and merged["n"] >= 1):
        raise bad("fanout=first_n requires n >= 1")

    target_printer_id = merged["target_printer_id"]
    if target_printer_id is not None:
        printer = await db.get(Printer, target_printer_id)
        if printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "target printer not found")
        ctx.require_printer(target_printer_id, "print")


async def listing(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    *,
    printer_id: int | None = None,
    nozzle_mm: float | None = None,
    layer_height_mm: float | None = None,
    compatible_only: bool = False,
    q: str | None = None,
) -> list[RecipeOut]:
    stmt = select(PrintRecipe).order_by(PrintRecipe.name)
    if q and q.strip():
        pattern = profile_ops.ilike_escape(q.strip())
        stmt = stmt.where(PrintRecipe.name.ilike(pattern, escape="\\"))
    rows = (await db.execute(stmt)).scalars().all()
    out = await outs(db, ctx, rows)
    scoped = printer_id is not None or nozzle_mm is not None or layer_height_mm is not None
    if not scoped:
        return out
    # resolve_scope first: an invisible printer is a 404 just like a missing one.
    printer_key, nozzle, _source = await profile_ops.resolve_scope(
        db, settings, ctx, printer_id, nozzle_mm
    )
    printer = None
    if printer_id is not None:
        printer = await db.get(Printer, printer_id)
        if printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
        ctx.require_printer(printer_id, "print")
    profiles = {p.id: p for p in (await db.execute(select(SlicerProfile))).scalars().all()}
    names = {pid: name for pid, name in (await db.execute(select(Printer.id, Printer.name))).all()}
    kept: list[RecipeOut] = []
    for recipe, item in zip(rows, out, strict=True):
        reason = None
        if printer is not None:
            printer_profile = profiles.get(recipe.printer_profile_id)
            reason = recipe_compatibility_reason(
                recipe,
                printer_profile.printer_model if printer_profile else None,
                printer,
                names.get(recipe.target_printer_id),
            )
        reason = reason or recipe_scope_reason(
            recipe, printer_key, nozzle, profiles, layer_height_mm
        )
        item.compatible = reason is None
        item.incompatible_reason = reason
        if reason is None or not compatible_only:
            kept.append(item)
    return kept


async def create(db: AsyncSession, ctx: AuthContext, payload: RecipeIn) -> RecipeOut:
    data = payload.model_dump()
    await validate(db, ctx, data, existing=None)
    recipe = PrintRecipe(**data, created_by_user_id=ctx.user.id)
    db.add(recipe)
    await db.commit()
    await db.refresh(recipe)
    return (await outs(db, ctx, [recipe]))[0]


async def _apply(
    db: AsyncSession, ctx: AuthContext, recipe: PrintRecipe, changes: dict[str, Any]
) -> RecipeOut:
    """``changes`` to a locked recipe, with its history entry; commits."""
    before = slicer_history.snapshot(recipe)
    await validate(db, ctx, changes, existing=recipe)
    if any(f in changes and changes[f] != getattr(recipe, f) for f in _TARGET):
        await queue_service.requeue_retargeted(db, recipe.id, ctx)
    for field, value in changes.items():
        setattr(recipe, field, value)
    await db.run_sync(slicer_history.record, recipe, before, ctx.user.id)
    await db.commit()
    await db.refresh(recipe)
    return (await outs(db, ctx, [recipe]))[0]


async def update(
    db: AsyncSession, ctx: AuthContext, recipe_id: int, payload: RecipeUpdate
) -> RecipeOut:
    recipe = await get_or_404(db, recipe_id)
    ownership.require_edit(ctx, recipe.created_by_user_id, "recipe", "edit")
    changes = payload.model_dump(exclude_unset=True)
    await db.run_sync(slicer_history.lock, recipe)
    return await _apply(db, ctx, recipe, changes)


async def restore_for_person(
    db: AsyncSession, ctx: AuthContext, recipe_id: int, version: int
) -> RecipeOut:
    recipe = await get_or_404(db, recipe_id)
    ownership.require_edit(ctx, recipe.created_by_user_id, "recipe", "edit")
    await db.run_sync(slicer_history.lock, recipe)
    snap = await slicer_history.version_of(db, SlicerVersion.recipe_id, recipe.id, version)
    return await _restore(db, ctx, recipe, snap)


async def _restore(
    db: AsyncSession, ctx: AuthContext, recipe: PrintRecipe, snap: dict
) -> RecipeOut:
    changes = {f: snap[f] for f in _FIELDS if f != "fanout" and snap[f] != getattr(recipe, f)}
    if Fanout(snap["fanout"]) != recipe.fanout:
        changes["fanout"] = Fanout(snap["fanout"])
    try:
        return await _apply(db, ctx, recipe, changes)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "recipe_name_taken") from None


# -- over MCP --------------------------------------------------------------


async def in_use(db: AsyncSession, recipe: PrintRecipe, user_id: int) -> str | None:
    if recipe.created_by_user_id != user_id:
        return "it is another person's recipe"
    return await profile_ops.recipes_in_use(db, {recipe.id})


async def ai_restore(db: AsyncSession, ctx: AuthContext, recipe_id: int, version: int) -> dict:
    def theirs(row: PrintRecipe) -> None:
        if row.created_by_user_id != ctx.user.id:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "it is another person's recipe: you can't restore it"
            )

    theirs(await get_or_404(db, recipe_id))
    recipe = await profile_ops.lock_usage(db, PrintRecipe, recipe_id)
    theirs(recipe)
    if reason := await profile_ops.recipes_in_use(db, {recipe.id}):
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{reason}: save a copy with save_recipe instead"
        )
    snap = await slicer_history.version_of(db, SlicerVersion.recipe_id, recipe.id, version)
    if Fanout(snap["fanout"]) != recipe.fanout or snap["n"] != recipe.n:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "this version changes how many printers it goes to: undo it in the app",
        )
    out = await _restore(db, ctx, recipe, snap)
    return {"id": out.id, "name": out.name, "restored_version": version}


def _check_ai_fields(fields: dict[str, Any]) -> None:
    def bad(detail: str) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)

    if "bed_type" in fields and fields["bed_type"] not in BED_TYPES:
        raise bad("bed_type must be one of " + ", ".join(BED_TYPES))
    for key, value in (fields.get("options") or {}).items():
        if key not in OPTIONS or not isinstance(value, bool):
            raise bad("options may only be true/false for " + ", ".join(OPTIONS))
    if len(fields.get("filament_profile_ids") or []) > 32:
        raise bad("at most 32 filament slots")


async def _free_name(db: AsyncSession, wanted: str) -> str:
    wanted = without_hidden(wanted)
    n = 1
    while await db.scalar(
        select(PrintRecipe.id).where(PrintRecipe.name == (name := ai_name(wanted, n)))
    ):
        n += 1
    return name


async def ai_histories(db: AsyncSession, recipe_ids: Sequence[int]) -> dict[int, list[dict]]:
    """Each recipe's last changes that can be undone, newest first."""
    found = await slicer_history.recent_changes(db, recipe_ids, limit=5)
    return {
        recipe_id: [
            {"version": v, "at": at, "by_ai": by_ai, "changed": sorted(keys)}
            for v, at, by_ai, keys in changes
        ]
        for recipe_id, changes in found.items()
    }


async def ai_printers(db: AsyncSession, ctx: AuthContext) -> list[dict]:
    """The printers ``ctx`` may see; nothing about how they are reached."""
    stmt = select(Printer.id, Printer.name, Printer.model).order_by(Printer.id)
    if (visible := visible_printer_ids(ctx)) is not None:
        stmt = stmt.where(Printer.id.in_(visible))
    return [
        {
            "id": i,
            "name": name,
            "model": model,
            # As naming it in a recipe asks.
            "can_print": "printers:print" in ctx.perms
            and (acl := ctx.printer_acl.get(i)) is not None
            and acl.can_print,
        }
        for i, name, model in await db.execute(stmt)
    ]


async def ai_save(
    db: AsyncSession,
    ctx: AuthContext,
    source_id: int | None,
    fields: dict[str, Any],
    reset: Sequence[str] = (),
) -> dict:
    """Create (no ``source_id``), copy (``name`` given) or edit a recipe."""
    fields = dict(fields)
    if "name" in fields:
        fields["name"] = profile_ops.check_new_name(fields["name"])
    _check_ai_fields(fields)
    if both := sorted(fields.keys() & set(reset)):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{', '.join(both)}: give a value or reset it, not both",
        )
    if reset and source_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "reset goes with source_id only")
    cleared = {key: _DEFAULTS[key] for key in reset}
    user_id = ctx.user.id
    name = fields.pop("name", None)
    reason = None
    source = None
    if source_id is None:
        if name is None or not {"printer_profile_id", "process_profile_id"} <= fields.keys():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "a new recipe needs name, printer_profile_id and process_profile_id",
            )
        data = {
            "filament_profile_ids": [],
            "bed_type": "textured_plate",
            "options": {},
            **fields,
        }
    else:
        source = await get_or_404(db, source_id)
        # Another person's recipe always ends in a copy: no lock for that.
        if name is None and source.created_by_user_id == user_id:
            source = await profile_ops.lock_usage(db, PrintRecipe, source_id)
        if "options" in fields:
            fields["options"] = {**(source.options or {}), **fields["options"]}
        fields |= cleared  # after the merge: a reset leaves nothing over
        if name is None:
            changes = {k: v for k, v in fields.items() if v != getattr(source, k)}
            if not changes:
                unchanged = {"id": source.id, "name": source.name, "saved_as_copy": False}
                await db.rollback()  # expires the row
                return unchanged
            reason = await in_use(db, source, user_id)
            if reason is None:
                changed = sorted(changes)
                out = await _apply(db, ctx, source, changes)
                return {"id": out.id, "name": out.name, "saved_as_copy": False, "changed": changed}
        data = {f: getattr(source, f) for f in _FIELDS if f != "name"}
        target = data["target_printer_id"]
        if target is not None and "target_printer_id" not in fields:
            try:
                ctx.require_printer(target, "print")
            except HTTPException:
                data["target_printer_id"] = None  # someone else's printer is not carried over
        data.update(fields)
    if name is not None:
        wanted = ai_name(name)
        if await db.scalar(select(PrintRecipe.id).where(PrintRecipe.name == wanted)):
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"a recipe named {wanted!r} exists; choose another name"
            )
    else:
        wanted = await _free_name(db, source.name)
    data["name"] = wanted
    await validate(db, ctx, data, existing=None)
    recipe = PrintRecipe(**data, created_by_user_id=user_id)
    db.add(recipe)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "recipe_name_taken") from None
    copied_from = None
    if source is not None:
        owner = await ownership.usernames(db, [source.created_by_user_id])
        copied_from = {
            "id": source.id,
            "name": source.name,
            "owner": owner.get(source.created_by_user_id),
        }
    await db.run_sync(slicer_history.record_created, recipe, user_id, copied_from)
    await db.commit()
    result = {"id": recipe.id, "name": wanted, "saved_as_copy": source_id is not None}
    if copied_from:
        result["copied_from"] = copied_from
    if reason:
        result["reason"] = f"{reason}, so the original is unchanged"
    return result
