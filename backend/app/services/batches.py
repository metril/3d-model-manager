"""T4 print batches: create, dispatch (fan out ``quantity`` queue entries
through ``queue.enqueue_file`` so Fanout/review/cost reservation still
apply), ungroup, cancel. Status ``done`` is derived from the entries."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext
from app.config import Settings
from app.models import CostCenter, Printer
from app.models.audit_log import AuditLog
from app.models.enums import QueueState
from app.models.library import File, Model, PrintBatch, PrintQueueEntry, Revision
from app.models.slicing import PrintRecipe
from app.schemas.batches import BatchIn, BatchOut, BatchPatch, BatchProgress
from app.schemas.queue import QueueEnqueueIn, QueueEnqueuePlatesIn, QueueEntryOut
from app.schemas.slice_overrides import resolve_base
from app.services import library
from app.services import queue as queue_service
from app.services.bed_fit import guard_files_fit
from app.services.dispatcher import ALL_PLATES_KEY
from app.services.mcp_guard import deny_over_mcp

_SCHEDULING = (
    "scheduled_at",
    "manual_start",
    "require_previous_success",
    "auto_off_after",
    "preheat_override",
    "preheat_chamber_target",
)
_TERMINAL = (QueueState.DONE, QueueState.FAILED, QueueState.SKIPPED)
# Entries a cancel may still remove (never ran / not in flight).
_REMOVABLE = (QueueState.WAITING, QueueState.READY, QueueState.HELD, QueueState.SKIPPED)


async def get_or_404(db: AsyncSession, batch_id: int) -> PrintBatch:
    batch = await db.get(PrintBatch, batch_id)
    if batch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"batch {batch_id} not found")
    return batch


async def _progress(db: AsyncSession, ids: list[int]) -> dict[int, BatchProgress]:
    out = {i: BatchProgress() for i in ids}
    if not ids:
        return out
    rows = await db.execute(
        select(PrintQueueEntry.batch_id, PrintQueueEntry.state, func.count())
        .where(PrintQueueEntry.batch_id.in_(ids))
        .group_by(PrintQueueEntry.batch_id, PrintQueueEntry.state)
    )
    for bid, state, n in rows:
        p = out[bid]
        p.total += n
        if state == QueueState.DONE:
            p.done += n
        elif state == QueueState.FAILED:
            p.failed += n
        elif state == QueueState.SKIPPED:
            p.skipped += n
        else:
            p.waiting += n
    return out


async def to_out(db: AsyncSession, batches: list[PrintBatch]) -> list[BatchOut]:
    progress = await _progress(db, [b.id for b in batches])
    from pathlib import Path

    model_ids = {b.model_id for b in batches if b.model_id is not None}
    file_ids = {b.file_id for b in batches if b.file_id is not None}
    names = (
        dict((await db.execute(select(Model.id, Model.name).where(Model.id.in_(model_ids)))).all())
        if model_ids
        else {}
    )
    files = (
        dict((await db.execute(select(File.id, File.rel_path).where(File.id.in_(file_ids)))).all())
        if file_ids
        else {}
    )
    result = []
    for b in batches:
        o = b.options or {}
        p = progress[b.id]
        st = "active" if b.status == "dispatching" else b.status  # transient claim
        if st == "active" and p.waiting == 0:
            st = "done"  # all terminal, or ungrouped (nothing left to track)
        result.append(
            BatchOut(
                id=b.id,
                name=b.name,
                model_id=b.model_id,
                file_id=b.file_id,
                recipe_id=b.recipe_id,
                printer_id=b.printer_id,
                quantity=b.quantity,
                status=st,
                due_date=b.due_date,
                notes=b.notes,
                plate_targets=b.plate_targets or {},
                cost_center_id=b.cost_center_id,
                created_by_user_id=b.created_by_user_id,
                created_at=b.created_at,
                model_name=names.get(b.model_id),
                file_name=Path(files[b.file_id]).name if b.file_id in files else None,
                ams_mapping=o.get("ams_mapping"),
                options=o.get("print_options"),
                copies_per_entry=o.get("copies_per_entry", 1),
                progress=p,
            )
        )
    return result


async def list_batches(db: AsyncSession) -> list[BatchOut]:
    rows = (await db.execute(select(PrintBatch).order_by(PrintBatch.id.desc()))).scalars().all()
    return await to_out(db, list(rows))


def _check_plate_sum(quantity: int, plate_targets: dict[str, int]) -> None:
    if sum(plate_targets.values()) > quantity:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "plate_targets exceed the batch quantity"
        )


async def _check_refs(
    db: AsyncSession, printer_id: int | None, recipe_id: int | None, cost_center_id: int | None
) -> None:
    for model, ref, label in (
        (Printer, printer_id, "printer"),
        (PrintRecipe, recipe_id, "recipe"),
        (CostCenter, cost_center_id, "cost center"),
    ):
        if ref is not None and await db.get(model, ref) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{label} {ref} not found")


async def create_batch(
    db: AsyncSession, settings: Settings, payload: BatchIn, ctx: AuthContext
) -> BatchOut:
    deny_over_mcp()
    if payload.file_id is None and payload.model_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "model_id or file_id required")
    model_id = payload.model_id
    if payload.file_id is not None:
        file = await library.get_live_file(db, payload.file_id)
        if file is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {payload.file_id} not found")
        rev = await db.get(Revision, file.revision_id)
        model_id = rev.model_id if rev is not None else model_id
    elif (m := await db.get(Model, payload.model_id)) is None or m.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"model {payload.model_id} not found")
    _check_plate_sum(payload.quantity, payload.plate_targets)
    await _check_refs(db, payload.printer_id, payload.recipe_id, payload.cost_center_id)
    if payload.file_id is not None:
        await library.hold_live_file(db, payload.file_id)
    batch = PrintBatch(
        name=payload.name,
        model_id=model_id,
        file_id=payload.file_id,
        recipe_id=payload.recipe_id,
        printer_id=payload.printer_id,
        quantity=payload.quantity,
        status="draft",
        due_date=payload.due_date,
        notes=payload.notes,
        plate_targets=payload.plate_targets,
        cost_center_id=payload.cost_center_id,
        options={
            **{
                k: (v.isoformat() if k == "scheduled_at" and v is not None else v)
                for k in _SCHEDULING
                for v in [getattr(payload, k)]
            },
            "ams_mapping": payload.ams_mapping,
            "print_options": payload.options.model_dump() if payload.options else None,
            "copies_per_entry": payload.copies_per_entry,
            "plate_ams_mappings": payload.plate_ams_mappings,
            "all_plates": payload.all_plates,
            "file_settings": payload.file_settings,
            "base": payload.base,
            "overrides": payload.overrides.explicit() if payload.overrides else None,
        },
        created_by_user_id=ctx.user.id,
    )
    db.add(batch)
    await db.commit()
    await db.refresh(batch)
    return (await to_out(db, [batch]))[0]


async def patch_batch(db: AsyncSession, batch_id: int, payload: BatchPatch) -> BatchOut:
    deny_over_mcp()
    batch = await get_or_404(db, batch_id)
    sent = payload.model_fields_set
    structural = {"quantity", "plate_targets", "recipe_id", "printer_id"} & sent
    if structural and batch.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, "batch already dispatched")
    await _check_refs(db, payload.printer_id, payload.recipe_id, None)
    for name in sent:
        value = getattr(payload, name)
        if name in ("name", "quantity", "notes", "plate_targets") and value is None:
            continue
        setattr(batch, name, value)
    if payload.printer_id is not None:
        options = dict(batch.options or {})
        options.pop(queue_service.HOLD_PRINTER_DELETED, None)
        batch.options = options
    _check_plate_sum(batch.quantity, batch.plate_targets or {})
    await db.commit()
    await queue_service.announce(
        await db.scalars(
            select(PrintQueueEntry.model_id).where(PrintQueueEntry.batch_id == batch_id)
        )
    )
    await db.refresh(batch)
    return (await to_out(db, [batch]))[0]


def _plate_sequence(batch: PrintBatch) -> list[int | None]:
    seq: list[int | None] = []
    for plate, qty in sorted((batch.plate_targets or {}).items(), key=lambda kv: int(kv[0])):
        seq.extend([int(plate)] * qty)
    seq.extend([None] * (batch.quantity - len(seq)))
    return seq[: batch.quantity]


async def _resolve_file_id(db: AsyncSession, settings: Settings, batch: PrintBatch) -> int:
    if batch.file_id is not None:
        return batch.file_id
    model = await db.get(Model, batch.model_id) if batch.model_id is not None else None
    if model is None or model.current_revision_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "batch has no printable file")
    found = await library.newest_printable_files(db, settings, [model.current_revision_id])
    printable = found.get(model.current_revision_id)
    if printable is None:
        detail = "batch has no printable file"
        if await library.ai_sliced_revisions(db, [model.current_revision_id]):
            detail = library.ONLY_AI_MADE
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)
    return printable.id


async def dispatch_batch(
    db: AsyncSession, settings: Settings, batch_id: int, ctx: AuthContext, force: bool = False
) -> BatchOut:
    deny_over_mcp()
    batch = await get_or_404(db, batch_id)
    if batch.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, "batch already dispatched")
    if batch.printer_id is None and (batch.options or {}).get(queue_service.HOLD_PRINTER_DELETED):
        raise HTTPException(status.HTTP_409_CONFLICT, "Choose a printer first")
    # Atomic claim: only one concurrent dispatcher wins the draft -> dispatching flip.
    claimed = await db.execute(
        update(PrintBatch)
        .where(PrintBatch.id == batch_id, PrintBatch.status == "draft")
        .values(status="dispatching")
    )
    if claimed.rowcount != 1:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "batch already dispatched")
    await db.commit()

    async def _unclaim() -> None:
        await db.rollback()
        await db.execute(
            update(PrintBatch)
            .where(PrintBatch.id == batch_id, PrintBatch.status == "dispatching")
            .values(status="draft")
        )
        await db.commit()

    try:
        file_id = await _resolve_file_id(db, settings, batch)
        opts = batch.options or {}
        if batch.recipe_id is not None and not force:
            recipe = await db.get(PrintRecipe, batch.recipe_id)
            file = await library.get_live_file(db, file_id)
            if recipe is not None and file is not None:
                await guard_files_fit(db, recipe, [file], None, settings)
    except BaseException:
        await _unclaim()
        raise
    before = await _entry_ids(db, batch_id)
    created: list[int] = []
    try:
        for plate in _plate_sequence(batch):
            entry = await queue_service.enqueue_file(
                db,
                settings,
                QueueEnqueueIn(
                    file_id=file_id,
                    plate=plate,
                    printer_id=batch.printer_id,
                    recipe_id=batch.recipe_id,
                    copies=opts.get("copies_per_entry", 1),
                    ams_mapping=(opts.get("plate_ams_mappings") or {}).get(str(plate))
                    or opts.get("ams_mapping"),
                    options=opts.get("print_options"),
                    cost_center_id=batch.cost_center_id,
                    batch_id=batch.id,
                    force=force,
                    file_settings=bool(opts.get("file_settings")),
                    base=opts.get("base"),
                    overrides=opts.get("overrides"),
                    **{k: opts[k] for k in _SCHEDULING if opts.get(k) is not None},
                ),
                ctx,
                slice_options=(
                    {ALL_PLATES_KEY: True}
                    if opts.get("all_plates")
                    and (
                        batch.recipe_id
                        or resolve_base(opts.get("base"), None, bool(opts.get("file_settings")))
                        == "file"
                    )
                    else None
                ),
            )
            created.append(entry.id)
    except BaseException:
        await db.rollback()
        await _remove_new_entries(db, batch_id, before)
        await _unclaim()
        raise
    batch = await get_or_404(db, batch_id)
    batch.status = "active"
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            action="batch_dispatch",
            payload={"batch_id": batch.id, "entries": created},
        )
    )
    await db.commit()
    await db.refresh(batch)
    return (await to_out(db, [batch]))[0]


async def _entry_ids(db: AsyncSession, batch_id: int) -> set[int]:
    return set(
        await db.scalars(select(PrintQueueEntry.id).where(PrintQueueEntry.batch_id == batch_id))
    )


async def _remove_new_entries(db: AsyncSession, batch_id: int, before: set[int]) -> None:
    """Undo a failed fan-out, including an entry committed just before the error."""
    for entry_id in await _entry_ids(db, batch_id) - before:
        await queue_service.remove_entry(db, entry_id)


async def ungroup_batch(db: AsyncSession, batch_id: int) -> BatchOut:
    deny_over_mcp()
    batch = await get_or_404(db, batch_id)
    entries = (
        (await db.execute(select(PrintQueueEntry).where(PrintQueueEntry.batch_id == batch_id)))
        .scalars()
        .all()
    )
    for e in entries:
        e.batch_id = None
    await db.commit()
    await db.refresh(batch)
    return (await to_out(db, [batch]))[0]


async def delete_batch(db: AsyncSession, batch_id: int, ctx: AuthContext) -> None:
    """First delete cancels (removes non-dispatched entries, keeps the row as
    ``cancelled``); deleting an already-cancelled batch removes the row."""
    deny_over_mcp()
    batch = await get_or_404(db, batch_id)
    removed: list[int] = []
    if batch.status == "cancelled":
        await db.delete(batch)
    else:
        entries = (
            (
                await db.execute(
                    select(PrintQueueEntry).where(
                        PrintQueueEntry.batch_id == batch_id, PrintQueueEntry.state.in_(_REMOVABLE)
                    )
                )
            )
            .scalars()
            .all()
        )
        for e in entries:
            await queue_service.remove_entry(db, e.id)
            removed.append(e.id)
        batch = await get_or_404(db, batch_id)
        batch.status = "cancelled"
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            action="batch_delete",
            payload={"batch_id": batch_id, "removed_entries": removed},
        )
    )
    await db.commit()


async def enqueue_plates(
    db: AsyncSession, settings: Settings, payload: QueueEnqueuePlatesIn, ctx: AuthContext
) -> list[QueueEntryOut]:
    """Queue every listed plate of one file as a batch of single-plate entries
    (``printer_id`` None = any printer). A recipe slices the project once and
    every plate entry reuses it (``all_plates``)."""
    deny_over_mcp()
    file = await library.get_live_file(db, payload.file_id)
    if file is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {payload.file_id} not found")
    if payload.batch_id is not None:
        return await _enqueue_plates_into(db, settings, payload, ctx)
    name = payload.name or f"{file.rel_path.rsplit('/', 1)[-1].split('.')[0]} (all plates)"
    batch = await create_batch(
        db,
        settings,
        BatchIn(
            name=name,
            file_id=payload.file_id,
            recipe_id=payload.recipe_id,
            printer_id=payload.printer_id,
            quantity=len(payload.plates),
            plate_targets={str(p): 1 for p in payload.plates},
            cost_center_id=payload.cost_center_id,
            ams_mapping=payload.ams_mapping,
            plate_ams_mappings=payload.plate_ams_mappings,
            options=payload.options,
            copies_per_entry=payload.copies,
            all_plates=True,
            file_settings=payload.file_settings,
            base=payload.base,
            overrides=payload.overrides,
            **{k: getattr(payload, k) for k in _SCHEDULING},
        ),
        ctx,
    )
    try:
        await dispatch_batch(db, settings, batch.id, ctx, force=payload.force)
    except BaseException:
        await db.rollback()
        await db.delete(await get_or_404(db, batch.id))  # no half-made draft left behind
        await db.commit()
        raise
    rows = await db.scalars(
        select(PrintQueueEntry)
        .where(PrintQueueEntry.batch_id == batch.id)
        .order_by(PrintQueueEntry.position)
    )
    return await queue_service._to_out(db, settings, list(rows))


async def _enqueue_plates_into(
    db: AsyncSession, settings: Settings, payload: QueueEnqueuePlatesIn, ctx: AuthContext
) -> list[QueueEntryOut]:
    batch = await get_or_404(db, payload.batch_id)
    if not (ctx.is_admin or ctx.can("queue:review")) and batch.created_by_user_id != ctx.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"batch {payload.batch_id} not found")
    if batch.status in ("cancelled", "done"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"batch is {batch.status}")
    before = await _entry_ids(db, batch.id)
    created: list[int] = []
    try:
        for plate in sorted(payload.plates):
            entry = await queue_service.enqueue_file(
                db,
                settings,
                QueueEnqueueIn(
                    file_id=payload.file_id,
                    plate=plate,
                    printer_id=payload.printer_id,
                    recipe_id=payload.recipe_id,
                    copies=payload.copies,
                    ams_mapping=(payload.plate_ams_mappings or {}).get(str(plate))
                    or payload.ams_mapping,
                    options=payload.options,
                    cost_center_id=payload.cost_center_id,
                    batch_id=batch.id,
                    force=payload.force,
                    file_settings=payload.file_settings,
                    base=payload.base,
                    overrides=payload.overrides,
                    **{k: getattr(payload, k) for k in _SCHEDULING if getattr(payload, k)},
                ),
                ctx,
                slice_options={ALL_PLATES_KEY: True}
                if resolve_base(payload.base, payload.recipe_id, payload.file_settings)
                else None,
            )
            created.append(entry.id)
    except BaseException:
        await db.rollback()
        await _remove_new_entries(db, payload.batch_id, before)
        raise
    rows = await db.scalars(select(PrintQueueEntry).where(PrintQueueEntry.id.in_(created)))
    return await queue_service._to_out(db, settings, sorted(rows, key=lambda e: e.position))
