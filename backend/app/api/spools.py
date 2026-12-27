"""Spool inventory CRUD + manual usage (P5 spool tray plan, Task 6).

Slot assignment (``PUT /printers/{id}/slots/{unit}/{slot}``) lives in
``app.api.printers`` instead, next to the other per-printer control routes --
see that module.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    require_perm,
    require_session,
    visible_jobs,
)
from app.config import Settings, get_settings
from app.db import get_db
from app.models import Model, Print
from app.models.enums import SpoolUsageSource
from app.models.inventory import Spool, SpoolSlot, SpoolUsage
from app.models.printing import PrintArchive, PrintJob
from app.schemas.inventory import (
    ManualUsageIn,
    SeriesPoint,
    SpoolCreate,
    SpoolDetailOut,
    SpoolOut,
    SpoolSlotOut,
    SpoolUpdate,
    UsageRowOut,
)
from app.services import ownership, printer_events, spool_ops
from app.services.housekeeping import spool_suppliers

router = APIRouter(prefix="/spools", tags=["spools"])


async def _get_editable(db: AsyncSession, ctx: AuthContext, spool_id: int, action: str) -> Spool:
    spool = await spool_ops.get_or_404(db, spool_id)
    ownership.require_edit(ctx, spool.created_by_user_id, "spool", action)
    return spool


async def _stamp(db: AsyncSession, ctx: AuthContext, outs: list[SpoolOut]) -> list[SpoolOut]:
    await ownership.stamp(
        db, ctx, [(o, o.created_by_user_id) for o in outs], perm="inventory:write"
    )
    return outs


async def _out(db: AsyncSession, ctx: AuthContext, s: Spool) -> SpoolOut:
    return (await _stamp(db, ctx, [SpoolOut.from_model(s, await spool_ops.slot_for(db, s.id))]))[0]


@router.get("", response_model=list[SpoolOut])
async def list_spools(
    archived: bool = False,
    low_stock: bool | None = None,
    material_type: str | None = None,
    q: str | None = Query(default=None),
    needs_drying: bool = False,
    drying_days: int = Query(default=30, ge=1),
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[SpoolOut]:
    stmt = select(Spool)
    stmt = stmt.where(Spool.archived_at.is_not(None) if archived else Spool.archived_at.is_(None))
    if material_type is not None:
        stmt = stmt.where(Spool.material_type == material_type)
    if q:
        like = f"%{q}%"
        num = q.strip().lstrip("#")
        conds = [Spool.brand.ilike(like), Spool.color_name.ilike(like)]
        if num.isdigit() and len(num) < 18:
            conds.append(Spool.id == int(num))  # "find by label number"
        stmt = stmt.where(or_(*conds))
    if needs_drying:
        cutoff = datetime.now(UTC) - timedelta(days=drying_days)
        stmt = stmt.where(or_(Spool.last_dried_at.is_(None), Spool.last_dried_at < cutoff))
    rows = (await db.execute(stmt.order_by(Spool.id))).scalars().all()
    slots = {
        sl.spool_id: SpoolSlotOut(printer_id=sl.printer_id, ams_unit=sl.ams_unit, slot=sl.slot)
        for sl in (
            await db.scalars(select(SpoolSlot).where(SpoolSlot.spool_id.in_([s.id for s in rows])))
        ).all()
    }
    out = [SpoolOut.from_model(s, slots.get(s.id)) for s in rows]
    if low_stock is not None:
        out = [o for o in out if o.low_stock == low_stock]
    return await _stamp(db, ctx, out)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SpoolOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def create_spool(
    payload: SpoolCreate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> SpoolOut:
    spool = await spool_ops.create(db, payload.model_dump(), ctx.user.id)
    return await _out(db, ctx, spool)


@router.get("/{spool_id}", response_model=SpoolDetailOut)
async def get_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> SpoolDetailOut:
    spool = await spool_ops.get_or_404(db, spool_id)
    visible = visible_jobs(ctx)
    seen = true() if visible is None else func.coalesce(visible, false())
    rows = (
        await db.execute(
            select(SpoolUsage, PrintArchive, Model, seen)
            .outerjoin(PrintJob, PrintJob.id == SpoolUsage.print_job_id)
            .outerjoin(Print, Print.print_job_id == PrintJob.id)
            .outerjoin(
                PrintArchive,
                (PrintArchive.print_job_id == PrintJob.id) | (PrintArchive.id == Print.archive_id),
            )
            .outerjoin(Model, Model.id == PrintArchive.model_id)
            .where(SpoolUsage.spool_id == spool_id)
            .order_by(SpoolUsage.created_at)
        )
    ).all()
    usage = [
        UsageRowOut(
            id=u.id,
            print_job_id=u.print_job_id,
            # The grams are the spool's; the print is named only to who may see it.
            archive_id=arc.id if arc and ok else None,
            model_name=model.name if model and ok else None,
            grams=u.grams,
            source=u.source,
            created_at=u.created_at,
        )
        for u, arc, model, ok in rows
    ]
    # `weight_used_g` can include usage never backed by a `spool_usage` row
    # (e.g. a direct PATCH) -- start the series at `label - (weight_used_g -
    # Σ(usage rows))` instead of flatly at `label_weight_g`, so the series'
    # first point lines up with the spool's actual current `remaining_g`
    # once every usage row below has been replayed.
    usage_sum = sum(row[0].grams for row in rows)
    baseline_used = spool.weight_used_g - usage_sum
    start_remaining = spool.label_weight_g - baseline_used
    series: list[SeriesPoint] = [SeriesPoint(t=spool.created_at, remaining_g=start_remaining)]
    remaining = start_remaining
    for u, *_named in rows:
        remaining = max(remaining - u.grams, 0.0)
        series.append(SeriesPoint(t=u.created_at, remaining_g=remaining))
    base = await _out(db, ctx, spool)
    return SpoolDetailOut(
        **base.model_dump(),
        suppliers=await spool_suppliers(db, spool_id),
        usage=usage,
        series=series,
    )


@router.patch(
    "/{spool_id}",
    response_model=SpoolOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def update_spool(
    spool_id: int,
    payload: SpoolUpdate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> SpoolOut:
    spool = await _get_editable(db, ctx, spool_id, "edit")
    spool = await spool_ops.update(db, settings, spool, payload.model_dump(exclude_unset=True))
    return await _out(db, ctx, spool)


@router.delete(
    "/{spool_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def delete_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> None:
    spool = await _get_editable(db, ctx, spool_id, "delete")
    has_usage = (
        await db.execute(select(SpoolUsage.id).where(SpoolUsage.spool_id == spool_id).limit(1))
    ).first()
    if has_usage is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "spool has usage history; archive it instead")
    pids = await spool_ops.slot_printer_ids(db, spool_id)  # slot rows cascade away with the spool
    await db.delete(spool)
    await db.commit()
    for pid in pids:
        await printer_events.anotify_spools_url(settings.redis_url, pid)


@router.post(
    "/{spool_id}/usage",
    status_code=status.HTTP_201_CREATED,
    response_model=UsageRowOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def add_manual_usage(
    spool_id: int,
    payload: ManualUsageIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> UsageRowOut:
    spool = await _get_editable(db, ctx, spool_id, "edit")
    row = SpoolUsage(spool_id=spool_id, grams=payload.grams, source=SpoolUsageSource.MANUAL)
    spool.weight_used_g += payload.grams
    db.add(row)
    await db.commit()
    await spool_ops.wake_slot_printers(db, settings, spool_id)
    await db.refresh(row)
    return UsageRowOut(
        id=row.id,
        print_job_id=row.print_job_id,
        archive_id=None,
        model_name=None,
        grams=row.grams,
        source=row.source,
        created_at=row.created_at,
    )
