"""Print queue: an ordered "models to print" worklist (Branch 4 Task 1),
extended by the P6 slicer/dispatch plan (Task 6) with per-file queue items
that carry a plate/printer/recipe and track their own slice-and-send
lifecycle through to the dispatcher (``app.services.dispatcher``).

Positions are a dense 1..n ranking over the WHOLE queue -- renumbered on
every insert/delete/reorder so the UI can always render (and PATCH back) a
contiguous list, rather than tracking gaps.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, selectinload

from app.api.deps import AuthContext, visible_printer_ids
from app.config import Settings, get_settings
from app.models import CostCenter, GroupMember, User
from app.models.audit_log import AuditLog
from app.models.enums import BlobFormat, QueueState, ReviewState
from app.models.library import Blob, File, Model, PrintBatch, PrintQueueEntry, Revision
from app.models.printing import Printer
from app.models.processing import BlobMeta
from app.models.slicing import PrintRecipe, SlicerProfile
from app.schemas.queue import (
    BatchRefOut,
    CreatedByOut,
    QueueEnqueueIn,
    QueueEntryOut,
    QueueReorderIn,
    ReviewIn,
    SlicedMetaOut,
    SlicedPlateOut,
)
from app.schemas.slice_overrides import resolve_base, slice_options_for
from app.services import billing, events, ha_state, library, review
from app.services import file_settings as file_settings_service
from app.services.app_config import get_app_config
from app.services.bed_fit import guard_plate_index, guard_recipe_fit
from app.services.dispatcher import (
    QUEUE_MAX_ATTEMPTS,
    clone_values,
    link_clone_to_project,
    needs_slice,
)
from app.services.mcp_guard import current_origin, deny_over_mcp
from app.services.print_plan import estimate_item_sync
from app.services.queue_filaments import details_for_entries
from app.services.queue_position import QUEUE_POSITION_LOCK
from app.services.queue_settings import get_queue_config
from app.services.server_config import get_server_config

# Formats the slicer sidecar can accept as input (mirrors
# `app.services.library._GLB_FORMATS` -- the mesh/cad formats the pipeline
# already knows how to hand a slicer-shaped tool). As-sliced (no-recipe)
# enqueues skip this entirely -- they must already be `GCODE_3MF`.
logger = logging.getLogger(__name__)

SLICEABLE_FORMATS = (
    BlobFormat.STL,
    BlobFormat.OBJ,
    BlobFormat.THREEMF,
    BlobFormat.STEP,
    BlobFormat.IGES,
)

# ``hold_reason`` set when the printer an entry was pinned to is deleted
# (``app.api.printers``). Only choosing a printer releases it.
HOLD_PRINTER_DELETED = "printer_deleted"
PRINTER_DELETED_DETAIL = "The printer was deleted. Choose another printer first."


def _require_printer_chosen(entry: PrintQueueEntry) -> None:
    if entry.hold_reason == HOLD_PRINTER_DELETED:
        raise HTTPException(status.HTTP_409_CONFLICT, PRINTER_DELETED_DETAIL)


# Manual retry (`POST /queue/{id}/retry`) is only ever valid from a
# terminal-ish failure state -- anything else (waiting/slicing/ready/
# dispatched/done) already has its own forward path.
RETRYABLE_STATES = (QueueState.FAILED, QueueState.HELD)


async def announce(model_ids: Iterable[int]) -> None:
    """After a commit: entries of these models changed. Never fails the change."""
    ids = sorted(set(model_ids))
    if not ids:
        return
    try:
        payload = {"type": "queue.updated", "model_ids": ids}
        await events.publish_event(get_settings().redis_url, payload)
    except Exception:  # noqa: BLE001
        logger.warning("could not announce a queue change", exc_info=True)


async def _ordered_entries(db: AsyncSession, limit: int | None = None) -> list[PrintQueueEntry]:
    stmt = select(PrintQueueEntry).order_by(PrintQueueEntry.position)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await db.execute(stmt)).scalars().all())


async def _up_next_entries(
    db: AsyncSession, printer_ids: list[int], limit_per_printer: int
) -> list[PrintQueueEntry]:
    """P6 Task 8: up to ``limit_per_printer`` non-terminal entries PER
    TARGET, in one query regardless of how many printers are visible --
    a ``row_number()`` window partitioned by each entry's target printer
    (``printer_id``, falling back to ``assigned_printer_id`` once the
    dispatcher has picked one; NULL when neither is set, which the window
    function groups into a single shared "unassigned" partition). The
    caller splits the flat result back into per-printer/unassigned buckets
    by inspecting each ``QueueEntryOut``'s ``printer_id``/
    ``assigned_printer_id`` -- cheap in Python, and avoids N extra queries.
    """
    target = func.coalesce(PrintQueueEntry.printer_id, PrintQueueEntry.assigned_printer_id)
    rn = func.row_number().over(partition_by=target, order_by=PrintQueueEntry.position)
    inner = (
        select(PrintQueueEntry.id, rn.label("rn"))
        .where(PrintQueueEntry.state != QueueState.DONE)
        .where(or_(target.is_(None), target.in_(printer_ids)))
    ).subquery()
    ranked_ids = select(inner.c.id).where(inner.c.rn <= limit_per_printer)
    stmt = (
        select(PrintQueueEntry)
        .where(PrintQueueEntry.id.in_(ranked_ids))
        .order_by(PrintQueueEntry.position)
    )
    return list((await db.execute(stmt)).scalars().all())


async def _held_printer_ids(redis: Redis, printer_ids: list[int]) -> dict[int, str]:
    """``{pid: reason}`` for every ``pid`` with a currently-firing,
    HOLDING HA alert (``ha:alert:{pid}``, P8) -- one batched ``MGET``, not
    one read per printer."""
    if not printer_ids:
        return {}
    raws = await redis.mget([ha_state.alert_key(pid) for pid in printer_ids])
    out: dict[int, str] = {}
    for pid, raw in zip(printer_ids, raws, strict=True):
        if not raw:
            continue
        try:
            alert = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if alert.get("hold") and alert.get("reason"):
            out[pid] = alert["reason"]
    # T1: queue_drying_block holds a printer while its AMS dries.
    drying_raws = await redis.mget([f"drying:hold:{pid}" for pid in printer_ids])
    for pid, raw in zip(printer_ids, drying_raws, strict=True):
        if raw and pid not in out:
            out[pid] = "drying"
    return out


async def _all_printers_held_reason(db: AsyncSession, redis: Redis) -> str | None:
    """ "All printers held" iff every ENABLED printer currently has a
    holding HA alert; ``None`` with no enabled printers at all (never
    claim "all held" of an empty set)."""
    stmt = select(Printer.id).where(Printer.enabled.is_(True))
    enabled_ids = list((await db.execute(stmt)).scalars().all())
    if not enabled_ids:
        return None
    held = await _held_printer_ids(redis, enabled_ids)
    if len(held) == len(enabled_ids):
        return "All printers held"
    return None


async def _to_out(
    db: AsyncSession,
    settings: Settings,
    entries: list[PrintQueueEntry],
    redis: Redis | None = None,
) -> list[QueueEntryOut]:
    """Attach each entry's ``ModelSummary``, reusing
    ``library.build_model_summaries`` rather than duplicating the
    aggregate-then-assemble gallery logic, plus (Round 8 Task 3) each
    entry's ``printable_file`` -- resolved in ONE batch query via
    ``library.newest_printable_files`` across every distinct current
    revision in ``entries``, never one query per row. P6 Task 6 additionally
    batches each entry's requested ``file_id``'s display name and its
    ``recipe_id``'s name the same way.
    """
    if not entries:
        return []
    model_ids = [e.model_id for e in entries]
    stmt = (
        select(Model)
        .where(Model.id.in_(model_ids))
        .options(selectinload(Model.tags), selectinload(Model.category))
    )
    models_by_id = {m.id: m for m in (await db.execute(stmt)).scalars().unique().all()}
    summaries = await library.build_model_summaries(
        db, settings, [models_by_id[e.model_id] for e in entries]
    )
    summary_by_model_id = {s.id: s for s in summaries}

    revision_ids = [
        m.current_revision_id for m in models_by_id.values() if m.current_revision_id is not None
    ]
    printable_by_revision = await library.newest_printable_files(db, settings, revision_ids)

    file_ids = [e.file_id for e in entries if e.file_id is not None]
    files_by_id: dict[int, File] = {}
    if file_ids:
        files_by_id = {
            f.id: f
            for f in (await db.execute(select(File).where(File.id.in_(file_ids)))).scalars().all()
        }

    sliced_ids = [e.sliced_file_id for e in entries if e.sliced_file_id is not None]
    sliced_source_meta: dict[int, dict] = {}
    if sliced_ids:
        sliced_source_meta = {
            fid: sm
            for fid, sm in (
                await db.execute(select(File.id, File.source_meta).where(File.id.in_(sliced_ids)))
            ).all()
            if isinstance(sm, dict)
        }

    recipe_ids = [e.recipe_id for e in entries if e.recipe_id is not None]
    recipes_by_id: dict[int, PrintRecipe] = {}
    if recipe_ids:
        recipes_by_id = {
            r.id: r
            for r in (await db.execute(select(PrintRecipe).where(PrintRecipe.id.in_(recipe_ids))))
            .scalars()
            .all()
        }

    # M6: batch the creators the same way -- one query across every
    # distinct `created_by_user_id` in `entries`, never one query per row.
    creator_ids = [e.created_by_user_id for e in entries if e.created_by_user_id is not None]
    creators_by_id: dict[int, User] = {}
    if creator_ids:
        creators_by_id = {
            u.id: u
            for u in (await db.execute(select(User).where(User.id.in_(creator_ids))))
            .scalars()
            .all()
        }

    # P8 Task 7: printer_hold_reason -- batched once across every entry's
    # target (never one Redis read per row), computed only when a redis
    # client was given.
    held_by_target: dict[int, str] = {}
    all_held_reason: str | None = None
    if redis is not None:
        target_ids = sorted({e.printer_id or e.assigned_printer_id for e in entries} - {None})
        held_by_target = await _held_printer_ids(redis, target_ids)
        if any(e.printer_id is None and e.assigned_printer_id is None for e in entries):
            all_held_reason = await _all_printers_held_reason(db, redis)

    batch_ids = {e.batch_id for e in entries if e.batch_id is not None}
    batches_by_id: dict[int, PrintBatch] = {}
    if batch_ids:
        batches_by_id = {
            b.id: b
            for b in (await db.execute(select(PrintBatch).where(PrintBatch.id.in_(batch_ids))))
            .scalars()
            .all()
        }
    plate_blocked: set[int] = set()
    if (
        any(e.state in (QueueState.WAITING, QueueState.READY) for e in entries)
        and (await get_queue_config(db)).require_plate_clear
    ):
        plate_blocked = set(
            (
                await db.execute(select(Printer.id).where(Printer.awaiting_plate_clear.is_(True)))
            ).scalars()
        )
    failed_blocked: set[int] = set()
    if any(e.state in (QueueState.WAITING, QueueState.READY) for e in entries):
        failed_blocked = set(
            (
                await db.execute(
                    select(Printer.id).where(
                        Printer.failed_at.is_not(None),
                        or_(
                            Printer.plate_cleared_at.is_(None),
                            Printer.plate_cleared_at < Printer.failed_at,
                        ),
                    )
                )
            ).scalars()
        )
    sliced_meta_by_file = await _sliced_metas(db, entries)
    details_by_entry = await details_for_entries(db, settings, entries)
    now = datetime.now(UTC)

    swap_groups = await _swap_groups(db, entries)
    out = []
    for e in entries:
        file_row = files_by_id.get(e.file_id) if e.file_id is not None else None
        recipe_row = recipes_by_id.get(e.recipe_id) if e.recipe_id is not None else None
        creator = (
            creators_by_id.get(e.created_by_user_id) if e.created_by_user_id is not None else None
        )
        target = e.printer_id or e.assigned_printer_id
        sliced_sm = sliced_source_meta.get(e.sliced_file_id) or {}
        opts = e.slice_options or {}
        entry_slice_options = (
            {"base": opts.get("base") or ("file" if opts.get("file_settings") else "recipe")}
            | ({"overrides": opts["overrides"]} if opts.get("overrides") else {})
            if (e.recipe_id is not None or opts.get("base") or opts.get("file_settings"))
            else None
        )
        printer_hold_reason = held_by_target.get(target) if target is not None else all_held_reason
        out.append(
            QueueEntryOut(
                id=e.id,
                model_id=e.model_id,
                position=e.position,
                swap_group=swap_groups[e.id],
                added_at=e.added_at,
                model=summary_by_model_id[e.model_id],
                printable_file=printable_by_revision.get(
                    models_by_id[e.model_id].current_revision_id
                ),
                printer_id=e.printer_id,
                recipe_id=e.recipe_id,
                recipe_name=recipe_row.name if recipe_row is not None else None,
                slice_options=entry_slice_options,
                effective=sliced_sm.get("effective"),
                override_mismatch=sliced_sm.get("override_mismatch") or [],
                file_id=e.file_id,
                sliced_file_id=e.sliced_file_id,
                plate=e.plate,
                copies=e.copies,
                state=e.state,
                assigned_printer_id=e.assigned_printer_id,
                print_job_id=e.print_job_id,
                attempts=e.attempts,
                last_error=e.last_error,
                last_log=e.last_log,
                sliced_meta=sliced_meta_by_file.get(e.sliced_file_id),
                file_name=Path(file_row.rel_path).name if file_row is not None else None,
                cost_center_id=e.cost_center_id,
                review_state=e.review_state,
                reviewed_by=e.reviewed_by,
                reviewed_at=e.reviewed_at,
                review_note=e.review_note,
                reserved_cost=float(e.reserved_cost) if e.reserved_cost is not None else None,
                hold_reason=e.hold_reason,
                printer_hold_reason=printer_hold_reason,
                created_by=CreatedByOut(id=creator.id, username=creator.username)
                if creator is not None
                else None,
                scheduled_at=e.scheduled_at,
                manual_start=e.manual_start,
                require_previous_success=e.require_previous_success,
                auto_off_after=e.auto_off_after,
                preheat_override=e.preheat_override,
                preheat_chamber_target=e.preheat_chamber_target,
                released_at=e.released_at,
                stage=e.stage,
                skipped_reason=e.hold_reason if e.state == QueueState.SKIPPED else None,
                waiting_reason=_waiting_reason(e, now, plate_blocked, failed_blocked),
                source=e.source,
                slots=e.slots or [],
                filaments=details_by_entry[e.id].filaments if e.id in details_by_entry else [],
                colour_mismatch=e.id in details_by_entry and details_by_entry[e.id].colour_mismatch,
                estimated_cost=details_by_entry[e.id].estimated_cost
                if e.id in details_by_entry
                else None,
                batch_id=e.batch_id,
                batch=BatchRefOut(id=e.batch_id, name=batches_by_id[e.batch_id].name)
                if e.batch_id in batches_by_id
                else None,
            )
        )
    return out


async def _sliced_metas(db: AsyncSession, entries: list[PrintQueueEntry]) -> dict:
    """`sliced_file_id` -> `SlicedMetaOut`, in two batched queries."""
    ids = {e.sliced_file_id for e in entries if e.sliced_file_id is not None}
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(File.id, File.rel_path, BlobMeta)
            .join(BlobMeta, BlobMeta.blob_hash == File.blob_hash, isouter=True)
            .where(File.id.in_(ids))
        )
    ).all()
    out = {}
    for fid, rel_path, meta in rows:
        plates = [
            SlicedPlateOut(
                index=p["index"], prediction_s=p.get("prediction_s"), weight_g=p.get("weight_g")
            )
            for p in ((meta.raw or {}).get("plates") or [] if meta is not None else [])
        ]
        out[fid] = SlicedMetaOut(
            print_time_s=meta.print_time_s if meta is not None else None,
            filament_g=meta.filament_g if meta is not None else None,
            plate_count=meta.plate_count if meta is not None else None,
            plates=plates,
            file_name=Path(rel_path).name,
        )
    return out


def _waiting_reason(
    e: PrintQueueEntry,
    now: datetime,
    plate_blocked: set[int],
    failed_blocked: frozenset[int] | set[int] = frozenset(),
) -> str | None:
    """Why a waiting/ready entry is not being dispatched right now."""
    if e.state not in (QueueState.WAITING, QueueState.READY):
        return None
    if e.scheduled_at is not None and e.scheduled_at > now:
        return "scheduled"
    if e.manual_start and e.released_at is None:
        return "manual"
    if e.hold_reason:
        return e.hold_reason
    target = e.printer_id or e.assigned_printer_id
    if target is not None and target in plate_blocked:
        return "plate"
    if target is not None and target in failed_blocked:
        return "printer_failed"
    return None


async def list_queue(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext | None = None,
    *,
    include_done: bool = False,
    limit: int | None = None,
    printer_ids: list[int] | None = None,
    limit_per_printer: int | None = None,
    redis: Redis | None = None,
    batch_id: int | None = None,
) -> list[QueueEntryOut]:
    """Visibility: a non-admin only sees entries with no specific printer
    target (``printer_id is None`` -- still eligible for any compatible
    printer) or one in their own ACL (``visible_printer_ids``); an admin
    (or no ``ctx`` -- internal callers) sees everything. ``include_done``
    additionally hides (default) or shows terminal `done` entries.

    ``printer_ids``/``limit_per_printer`` (P6 Task 8) switch to the
    per-target "up next" shape used by the printers overview: up to
    ``limit_per_printer`` non-terminal entries per printer in
    ``printer_ids``, plus up to ``limit_per_printer`` unassigned ones, all
    via ``_up_next_entries``'s single windowed query. Mutually exclusive
    with ``limit``/``include_done``/``ctx`` filtering above.
    """
    if printer_ids is not None and limit_per_printer is not None:
        entries = await _up_next_entries(db, printer_ids, limit_per_printer)
        return await _to_out(db, settings, entries, redis)

    stmt = select(PrintQueueEntry).order_by(PrintQueueEntry.position)
    if ctx is not None:
        visible = visible_printer_ids(ctx)
        if visible is not None:
            stmt = stmt.where(
                or_(
                    PrintQueueEntry.printer_id.is_(None),
                    PrintQueueEntry.printer_id.in_(list(visible)),
                ),
                or_(
                    PrintQueueEntry.assigned_printer_id.is_(None),
                    PrintQueueEntry.assigned_printer_id.in_(list(visible)),
                ),
            )
    if not include_done:
        stmt = stmt.where(PrintQueueEntry.state != QueueState.DONE)
    if batch_id is not None:
        stmt = stmt.where(PrintQueueEntry.batch_id == batch_id)
    if limit is not None:
        stmt = stmt.limit(limit)
    entries = list((await db.execute(stmt)).scalars().all())
    return await _to_out(db, settings, entries, redis)


def _may_jump(ctx: AuthContext | None) -> bool:
    """Whether ``ctx`` may put entries ahead of other people's."""
    return ctx is None or ctx.is_admin or ctx.can("queue:review")


async def _append_position(db: AsyncSession, *, front: bool) -> int:
    """The end of the queue, or (``front``) its head, shifting everyone down."""
    # Transaction-scoped: released on commit/rollback; serialises concurrent enqueues.
    await db.execute(select(func.pg_advisory_xact_lock(QUEUE_POSITION_LOCK)))
    if front:
        await db.execute(
            update(PrintQueueEntry).values(position=PrintQueueEntry.position + 1),
            execution_options={"synchronize_session": "fetch"},
        )
        return 1
    max_position = await db.scalar(select(func.max(PrintQueueEntry.position)))
    return (max_position or 0) + 1


async def enqueue_model(
    db: AsyncSession, settings: Settings, model_id: int, created_by_user_id: int | None = None
) -> tuple[QueueEntryOut, bool]:
    """Append ``model_id`` at the end of the queue. Idempotent: re-adding an
    already-queued BARE model returns its EXISTING entry (``created=False``)
    rather than erroring or duplicating it. 404s if the model doesn't exist.
    """
    deny_over_mcp()
    await library.get_model_by_id(db, model_id)  # raises 404 if unknown

    existing = await db.scalar(
        select(PrintQueueEntry).where(
            PrintQueueEntry.model_id == model_id,
            PrintQueueEntry.file_id.is_(None),
            PrintQueueEntry.state != QueueState.DONE,
        )
    )
    if existing is not None:
        out = await _to_out(db, settings, [existing])
        return out[0], False

    position = await _append_position(db, front=False)
    entry = PrintQueueEntry(
        model_id=model_id, position=position, created_by_user_id=created_by_user_id
    )
    db.add(entry)
    try:
        await db.commit()
        await announce([model_id])
    except IntegrityError:
        # Lost the race on the partial unique index: return the winner's entry.
        await db.rollback()
        existing = await db.scalar(
            select(PrintQueueEntry).where(
                PrintQueueEntry.model_id == model_id,
                PrintQueueEntry.file_id.is_(None),
                PrintQueueEntry.state != QueueState.DONE,
            )
        )
        if existing is None:
            raise
        out = await _to_out(db, settings, [existing])
        return out[0], False
    await db.refresh(entry)
    out = await _to_out(db, settings, [entry])
    return out[0], True


async def enqueue_file(
    db: AsyncSession,
    settings: Settings,
    payload: QueueEnqueueIn,
    ctx: AuthContext,
    slice_options: dict | None = None,
) -> QueueEntryOut:
    """Append a per-file queue entry (P6 Task 6). Never idempotent -- a
    model can be queued more than once as long as each extra entry names a
    specific ``file_id`` (the DB's partial unique index only covers bare
    entries).
    """
    deny_over_mcp()
    if payload.printer_id is not None:
        ctx.require_printer(payload.printer_id, "print")
        if await db.get(Printer, payload.printer_id) is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"printer {payload.printer_id} not found"
            )

    file = await library.get_live_file(db, payload.file_id)
    if file is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {payload.file_id} not found")
    revision = await db.get(Revision, file.revision_id)
    if revision is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file's revision not found")
    blob = await db.get(Blob, file.blob_hash)

    sliced_file_id: int | None = None
    base = resolve_base(payload.base, payload.recipe_id, payload.file_settings)
    if base == "recipe" and payload.recipe_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "base=recipe needs recipe_id")
    if base is not None:
        slice_options = slice_options_for(base, payload.overrides, slice_options)
    if base is not None:
        if not (await get_server_config(db, settings)).slicer_enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, "slicer_disabled")
        recipe = None
        if payload.recipe_id is not None:
            recipe = await db.get(PrintRecipe, payload.recipe_id)
            if recipe is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, f"recipe {payload.recipe_id} not found"
                )
        if blob is None or blob.format not in SLICEABLE_FORMATS:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "file is not in a format the slicer can accept",
            )
        await guard_plate_index(db, file, payload.plate)
        if base == "file":
            await file_settings_service.require_usable(
                db,
                settings,
                file,
                recipe.printer_profile_id if recipe is not None else None,
                payload.printer_id,
                payload.overrides.explicit() if payload.overrides is not None else None,
            )
        if recipe is not None and not payload.force:
            await guard_recipe_fit(db, recipe, file, slice_options, settings, payload.plate)
        state = QueueState.WAITING
    else:
        if blob is None or blob.format != BlobFormat.GCODE_3MF:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "only sliced .gcode.3mf files can be queued without a recipe",
            )
        await guard_plate_index(db, file, payload.plate)
        state = QueueState.READY
        sliced_file_id = file.id  # already sliced -- nothing for slice_file to do

    if payload.batch_id is not None:
        batch = await db.get(PrintBatch, payload.batch_id)
        # Another person's batch doesn't exist for you (as in `services.batches`).
        if batch is None or not (_may_jump(ctx) or batch.created_by_user_id == ctx.user.id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"batch {payload.batch_id} not found")

    await library.hold_live_file(db, file.id)  # not trashed since it was read
    # A member's "front" means ahead of their own entries only: append, then swap below.
    position = await _append_position(db, front=payload.front and _may_jump(ctx))
    entry = PrintQueueEntry(
        model_id=revision.model_id,
        file_id=file.id,
        sliced_file_id=sliced_file_id,
        printer_id=payload.printer_id,
        recipe_id=payload.recipe_id,
        plate=payload.plate,
        slice_options=slice_options,
        copies=payload.copies,
        state=state,
        position=position,
        ams_mapping=payload.ams_mapping,
        print_options=payload.options.model_dump() if payload.options is not None else None,
        created_by_user_id=ctx.user.id,
        scheduled_at=payload.scheduled_at,
        manual_start=payload.manual_start,
        require_previous_success=payload.require_previous_success,
        auto_off_after=payload.auto_off_after,
        preheat_override=payload.preheat_override,
        preheat_chamber_target=payload.preheat_chamber_target,
        batch_id=payload.batch_id,
    )
    db.add(entry)
    await db.flush()
    cfg = await get_app_config(db, settings)

    def _review_and_billing(sync_session) -> None:
        current = sync_session.get(PrintQueueEntry, entry.id)
        targets = review.item_targets(sync_session, current)
        current.review_state = (
            ReviewState.PENDING if review.needs_review(ctx, targets) else ReviewState.NONE
        )
        if not cfg.billing_enabled:
            return
        if payload.cost_center_id is not None:
            cc = sync_session.get(CostCenter, payload.cost_center_id)
            if cc is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, f"cost center {payload.cost_center_id} not found"
                )
            is_member = cc.owner_user_id == ctx.user.id or (
                cc.group_id is not None
                and sync_session.scalar(
                    select(GroupMember).where(
                        GroupMember.group_id == cc.group_id, GroupMember.user_id == ctx.user.id
                    )
                )
                is not None
            )
            if not is_member:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, "cost center is not usable by this user"
                )
            if not cc.active:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "cost center is inactive"
                )
        else:
            cc = billing.ensure_private_center(sync_session, ctx.user.id)
        current.cost_center_id = cc.id
        if current.sliced_file_id is not None:
            est = estimate_item_sync(sync_session, settings, current)
            billing.reserve(
                sync_session,
                cfg,
                current,
                Decimal(str(est)) if est is not None else None,
                user_id=ctx.user.id,
            )

    await db.run_sync(_review_and_billing)
    if payload.front and not _may_jump(ctx):
        await _front_of_own(db, entry, ctx)

    await db.commit()
    await announce([entry.model_id])
    await db.refresh(entry)
    out = await _to_out(db, settings, [entry])
    return out[0]


async def _get_entry_or_404(db: AsyncSession, entry_id: int) -> PrintQueueEntry:
    entry = await db.get(PrintQueueEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"queue entry {entry_id} not found")
    return entry


async def retry_entry(db: AsyncSession, settings: Settings, entry_id: int) -> QueueEntryOut:
    """Manual retry: only valid from `failed`/`held` (409 otherwise). Resets
    the attempt counter and dispatch bookkeeping so the dispatcher's own
    eligibility filter (`waiting`/`ready`, `attempts < QUEUE_MAX_ATTEMPTS`)
    picks it back up on its next tick -- re-slicing first if it has a
    recipe, otherwise going straight back to `ready`. A recipe entry drops
    its sliced file (and slice bookkeeping) so it re-slices with the
    *current* profiles; a pre-sliced upload (no recipe) keeps its file.
    """
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    _require_printer_chosen(entry)
    if entry.hold_reason == billing.HOLD_OVER_BUDGET:
        # P7: an over-budget hold sits independent of `state`/`attempts` --
        # retrying it just re-attempts the reservation against (possibly)
        # newly-freed budget, leaving everything else untouched.
        cfg = await get_app_config(db, settings)

        def _retry_reserve(sync_session) -> None:
            current = sync_session.get(PrintQueueEntry, entry.id)
            billing.reserve(
                sync_session,
                cfg,
                current,
                current.reserved_cost,
                user_id=current.created_by_user_id,
            )

        await db.run_sync(_retry_reserve)
        await db.commit()
        await announce([entry.model_id])
        await db.refresh(entry)
        out = await _to_out(db, settings, [entry])
        return out[0]
    if entry.state not in RETRYABLE_STATES:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"cannot retry from state {entry.state.value}"
        )

    # C1: a prior attempt that already posted a `charge` (settled via the
    # normal archive path, e.g. a partial failure) can never be billed
    # again on THIS id -- `billing.append`'s own (queue_id, kind)
    # idempotency index would silently drop the retried print's charge.
    # Clone into a fresh queue row (new id -> fresh reservation keys) and
    # retire the old one instead of resetting it in place.
    already_charged = await db.run_sync(lambda s: billing.charged(s, entry.id))
    reslice = needs_slice(entry)
    used = [entry.file_id, None if reslice else entry.sliced_file_id]
    for file_id in filter(None, used):
        try:
            await library.hold_live_file(db, file_id)
        except HTTPException:
            raise HTTPException(status.HTTP_409_CONFLICT, "its file is in the trash") from None
    if already_charged:
        new_state = QueueState.WAITING if reslice else QueueState.READY
        position = await _append_position(db, front=False)
        values = clone_values(entry)
        # Same as the in-place retry below: slice again, and wait to be released.
        values.update(released_at=None, released_by_user_id=None)
        if reslice:
            values["sliced_file_id"] = None
        clone = PrintQueueEntry(**values, copies=entry.copies, state=new_state, position=position)
        db.add(clone)
        entry.state = QueueState.DONE
        await db.flush()
        await db.run_sync(link_clone_to_project, entry.id, clone.id)

        cfg = await get_app_config(db, settings)

        def _reserve_clone(sync_session) -> None:
            current = sync_session.get(PrintQueueEntry, clone.id)
            if current.cost_center_id is None or current.sliced_file_id is None:
                return
            est = estimate_item_sync(sync_session, settings, current)
            billing.reserve(
                sync_session,
                cfg,
                current,
                Decimal(str(est)) if est is not None else None,
                user_id=current.created_by_user_id,
            )

        await db.run_sync(_reserve_clone)
        await db.commit()
        await announce([entry.model_id])
        await db.refresh(clone)
        out = await _to_out(db, settings, [clone])
        return out[0]

    if reslice:
        entry.sliced_file_id = None
        entry.slice_task_id = None
        entry.slicing_started_at = None
    entry.state = QueueState.WAITING if reslice else QueueState.READY
    entry.attempts = 0
    entry.last_error = None
    entry.last_log = None
    entry.assigned_printer_id = None
    entry.print_job_id = None
    entry.hold_reason = None
    entry.stage = None
    entry.released_at = None
    await db.commit()
    await announce([entry.model_id])
    await db.refresh(entry)
    out = await _to_out(db, settings, [entry])
    return out[0]


async def cancel_slicing(db: AsyncSession, settings: Settings, entry_id: int) -> QueueEntryOut:
    """Cancel an in-flight slice: the entry goes `failed` (`last_error:
    cancelled`, retryable), the sidecar kills its CLI and the Celery task is
    revoked. 409 unless the entry is `slicing`."""
    deny_over_mcp()
    from app.services import slice_jobs
    from app.tasks.slicing import queue_job_id

    entry = await _get_entry_or_404(db, entry_id)
    if entry.state != QueueState.SLICING:
        raise HTTPException(status.HTTP_409_CONFLICT, "entry is not slicing")
    task_id = entry.slice_task_id
    res = await db.execute(
        update(PrintQueueEntry)
        .where(PrintQueueEntry.id == entry_id, PrintQueueEntry.state == QueueState.SLICING)
        .values(
            state=QueueState.FAILED,
            last_error="cancelled",
            last_log=None,
            slicing_started_at=None,
            slice_task_id=None,
        )
    )
    await db.commit()
    await announce([entry.model_id])
    if not res.rowcount:  # lost a race (finished/cancelled meanwhile)
        raise HTTPException(status.HTTP_409_CONFLICT, "entry is not slicing")
    await slice_jobs.stop_slice(db, settings, queue_job_id(entry_id), task_id)
    await db.refresh(entry)
    return (await _to_out(db, settings, [entry]))[0]


async def remove_entry(db: AsyncSession, entry_id: int) -> None:
    """Delete the entry, then compact the remaining positions back to a
    contiguous 1..n.

    C2: a DISPATCHED or SLICING entry is already live against a printer or
    the slicer sidecar -- deleting it here would silently abandon that
    in-flight work without ever settling its reservation (the dispatcher/
    archive path is the only thing that calls `billing.release`/`charge`
    for it). 409 instead; the reservation stays open and settles normally
    once the print finishes (or fails) through the usual archive path.
    """
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    if entry.state in (QueueState.DISPATCHED, QueueState.SLICING):
        raise HTTPException(status.HTTP_409_CONFLICT, "cancel the print first")

    def _release(sync_session) -> None:
        current = sync_session.get(PrintQueueEntry, entry.id)
        billing.release(sync_session, current)

    await db.run_sync(_release)

    removed_position, model_id = entry.position, entry.model_id
    await db.delete(entry)
    await db.flush()

    await db.execute(
        update(PrintQueueEntry)
        .where(PrintQueueEntry.position > removed_position)
        .values(position=PrintQueueEntry.position - 1),
        execution_options={"synchronize_session": "fetch"},
    )
    await db.commit()
    await announce([model_id])


async def move_entry(
    db: AsyncSession,
    settings: Settings,
    entry_id: int,
    position: int,
    ctx: AuthContext | None = None,
) -> list[QueueEntryOut]:
    """Move ``entry_id`` to 1-based ``position``, clamped to ``[1, n]``,
    shifting every other entry to make room. Returns the whole reordered
    queue (the UI re-renders the whole thing on any reorder) -- I8: through
    the same visibility filter (``ctx``) ``list_queue`` applies everywhere
    else, so a reorder never hands a non-admin back entries on printers
    outside their own ACL.
    """
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    total = await db.scalar(select(func.count()).select_from(PrintQueueEntry)) or 0
    clamped = max(1, min(position, total))
    old = entry.position
    if clamped < old and not _may_jump(ctx) and await _move_among_own(db, entry, clamped, ctx):
        await db.commit()
        await announce([entry.model_id])
        return await list_queue(db, settings, ctx)
    # Shift only the rows between the old and new slot by one (dense order kept).
    pos = PrintQueueEntry.position
    if clamped < old:
        shift = update(PrintQueueEntry).where(pos >= clamped, pos < old).values(position=pos + 1)
    elif clamped > old:
        shift = update(PrintQueueEntry).where(pos > old, pos <= clamped).values(position=pos - 1)
    else:
        shift = None
    if shift is not None:
        await db.execute(shift, execution_options={"synchronize_session": "fetch"})
        entry.position = clamped
    await db.commit()
    await announce([entry.model_id])

    return await list_queue(db, settings, ctx)


async def _move_among_own(
    db: AsyncSession, entry: PrintQueueEntry, target: int, ctx: AuthContext
) -> bool:
    """Move earlier without getting ahead of anyone else: when other people's
    waiting entries lie in between, the caller's entries swap places among
    themselves and everyone else stays put; 403 when there is nothing to swap.
    False when only the caller's own lie in between (a plain move is fine)."""
    await db.execute(select(func.pg_advisory_xact_lock(QUEUE_POSITION_LOCK)))
    waiting = list(
        (
            await db.scalars(
                select(PrintQueueEntry)
                .where(
                    PrintQueueEntry.position >= target,
                    PrintQueueEntry.position <= entry.position,
                    PrintQueueEntry.state != QueueState.DONE,
                )
                .order_by(PrintQueueEntry.position)
            )
        ).all()
    )
    if all(e.created_by_user_id == ctx.user.id for e in waiting):
        return False
    own = [e for e in waiting if e.created_by_user_id == ctx.user.id]
    groups = await _swap_groups(db, [entry, *own])
    group = groups[entry.id]
    mine = [e for e in own if group is not None and groups[e.id] == group]
    if len(mine) < 2:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "You can't move your print ahead of other people's prints.",
        )
    _take_first_slot(entry, mine)
    return True


async def _swap_groups(db: AsyncSession, entries: list[PrintQueueEntry]) -> dict[int, str | None]:
    """Which entries may trade places: ready ones that can run on the same
    printers (a named printer, else the same model and nozzle). Swapping inside
    a group leaves every printer's order of everyone else as it was. ``None``
    (not ready: finished, printing, failed, held, in review or not yet due) means
    the entry neither moves past others nor gives up its place to one that would."""
    recipe_ids = {e.recipe_id for e in entries if e.recipe_id is not None}
    recipes = {}
    if recipe_ids:
        rows = await db.execute(
            select(
                PrintRecipe.id,
                PrintRecipe.target_printer_id,
                PrintRecipe.target_printer_model,
                SlicerProfile.id.label("profile_id"),
                SlicerProfile.printer_model,
                SlicerProfile.nozzle_mm,
            )
            .join(SlicerProfile, SlicerProfile.id == PrintRecipe.printer_profile_id)
            .where(PrintRecipe.id.in_(recipe_ids))
        )
        recipes = {r.id: r for r in rows}
    file_ids = {e.sliced_file_id or e.file_id for e in entries if e.recipe_id is None} - {None}
    sliced_for = {}
    if file_ids:
        rows = await db.execute(
            select(File.id, BlobMeta.printer_model, BlobMeta.nozzle)
            .join(BlobMeta, BlobMeta.blob_hash == File.blob_hash)
            .where(File.id.in_(file_ids))
        )
        sliced_for = {r.id: f"{r.printer_model}/{r.nozzle}" for r in rows}

    now = datetime.now(UTC)
    out = {}
    for e in entries:
        recipe = recipes.get(e.recipe_id)
        printer_id = e.printer_id or (recipe.target_printer_id if recipe else None)
        if printer_id is not None:
            target = f"printer:{printer_id}"
        elif recipe is not None:
            model = recipe.printer_model or f"profile {recipe.profile_id}"
            target = f"model:{recipe.target_printer_model}/{model}/{recipe.nozzle_mm}"
        else:
            target = f"model:{sliced_for.get(e.sliced_file_id or e.file_id)}"
        ready = (
            e.state in (QueueState.WAITING, QueueState.SLICING, QueueState.READY)
            and e.file_id is not None
            and e.hold_reason is None
            and e.review_state in (ReviewState.NONE, ReviewState.APPROVED)
            and e.attempts < QUEUE_MAX_ATTEMPTS
            and not (e.manual_start and e.released_at is None)
            and not (e.scheduled_at is not None and e.scheduled_at > now)
        )
        out[e.id] = target if ready else None
    return out


def _take_first_slot(entry: PrintQueueEntry, mine: list[PrintQueueEntry]) -> None:
    """``entry`` gets the earliest of ``mine``'s places; the rest follow in order
    in the places left. Nobody else's position changes."""
    slots = sorted(e.position for e in mine)
    ordered = [entry, *sorted((e for e in mine if e.id != entry.id), key=lambda e: e.position)]
    for row, slot in zip(ordered, slots, strict=True):
        row.position = slot


async def _front_of_own(db: AsyncSession, entry: PrintQueueEntry, ctx: AuthContext) -> None:
    rows = await db.scalars(
        select(PrintQueueEntry).where(PrintQueueEntry.created_by_user_id == ctx.user.id)
    )
    own = list(rows)
    groups = await _swap_groups(db, own)
    if groups[entry.id] is None:
        return  # not ready: it stays at the end
    _take_first_slot(entry, [e for e in own if groups[e.id] == groups[entry.id]])


async def requeue_retargeted(db: AsyncSession, recipe_id: int, ctx: AuthContext) -> None:
    """``recipe_id`` is about to point elsewhere: the caller's entries that take
    their printer from it go behind those already waiting. Other people's stay
    where they are, so nobody is pushed back for the caller's edit."""
    if current_origin().via != "app":
        waiting = await db.scalar(
            select(PrintQueueEntry.id)
            .where(
                PrintQueueEntry.recipe_id == recipe_id,
                PrintQueueEntry.state.not_in((QueueState.DONE, QueueState.DISPATCHED)),
            )
            .limit(1)
        )
        if waiting is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "prints are waiting on this recipe: save a copy instead",
            )
        return  # nothing to move, so the queue lock isn't taken
    if _may_jump(ctx):
        return
    await db.execute(select(func.pg_advisory_xact_lock(QUEUE_POSITION_LOCK)))
    ids = await db.scalars(
        select(PrintQueueEntry.id)
        .where(
            PrintQueueEntry.recipe_id == recipe_id,
            PrintQueueEntry.printer_id.is_(None),
            PrintQueueEntry.created_by_user_id == ctx.user.id,
            PrintQueueEntry.state.not_in((QueueState.DONE, QueueState.DISPATCHED)),
        )
        .order_by(PrintQueueEntry.position)
    )
    for entry_id in ids.all():  # in order, so they keep theirs among themselves
        entry = await db.get(PrintQueueEntry, entry_id, populate_existing=True)
        await _send_to_back(db, entry)
        await db.flush()


async def _send_to_back(db: AsyncSession, entry: PrintQueueEntry) -> None:
    """Behind everything already queued, closing the gap it leaves."""
    await db.execute(select(func.pg_advisory_xact_lock(QUEUE_POSITION_LOCK)))
    last = await db.scalar(select(func.max(PrintQueueEntry.position)))
    await db.execute(
        update(PrintQueueEntry)
        .where(PrintQueueEntry.position > entry.position)
        .values(position=PrintQueueEntry.position - 1),
        execution_options={"synchronize_session": "fetch"},
    )
    entry.position = last


_SCHEDULING_FIELDS = (
    "scheduled_at",
    "manual_start",
    "require_previous_success",
    "auto_off_after",
    "preheat_override",
    "preheat_chamber_target",
)


async def update_entry(
    db: AsyncSession,
    settings: Settings,
    entry_id: int,
    payload: QueueReorderIn,
    ctx: AuthContext | None = None,
) -> list[QueueEntryOut]:
    """T4 ``PATCH``: apply the scheduling fields present in the body (an
    explicit ``null`` clears), then reorder when ``position`` is given."""
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    sent = payload.model_fields_set
    if "printer_id" in sent and payload.printer_id != entry.printer_id:
        await _change_printer(db, settings, entry, payload.printer_id, ctx)
    for name in _SCHEDULING_FIELDS:
        if name not in sent:
            continue
        value = getattr(payload, name)
        if value is None and name in ("manual_start", "require_previous_success", "auto_off_after"):
            continue  # booleans cannot be null
        setattr(entry, name, value)
        if name == "manual_start" and not value:
            entry.released_at = None
            entry.released_by_user_id = None
    if payload.position is not None:
        return await move_entry(db, settings, entry_id, payload.position, ctx)
    await db.commit()
    await announce([entry.model_id])
    return await list_queue(db, settings, ctx)


async def _change_printer(
    db: AsyncSession,
    settings: Settings,
    entry: PrintQueueEntry,
    printer_id: int | None,
    ctx: AuthContext | None,
) -> None:
    """Choose a new printer for an entry whose printer was deleted, applying
    the review and budget gates again for the new target."""
    if entry.hold_reason != HOLD_PRINTER_DELETED:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "only an entry whose printer was deleted can be moved"
        )
    if ctx is None or printer_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, PRINTER_DELETED_DETAIL)
    ctx.require_printer(printer_id, "print")
    if await db.get(Printer, printer_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"printer {printer_id} not found")
    if not _may_jump(ctx):
        await _send_to_back(db, entry)  # behind those already waiting for that printer
    entry.printer_id = printer_id
    entry.assigned_printer_id = None
    entry.ams_mapping = None  # mapped for the previous printer's trays
    entry.hold_reason = None
    entry.last_error = None
    held = entry.state == QueueState.HELD  # a FAILED entry waits for a retry
    if held:
        entry.attempts = 0
        entry.print_job_id = None
        if needs_slice(entry):  # slice again, for the new printer
            entry.sliced_file_id = None
            entry.slice_task_id = None
            entry.slicing_started_at = None
        entry.state = QueueState.READY if entry.sliced_file_id else QueueState.WAITING
    await db.flush()
    cfg = await get_app_config(db, settings)

    def _gates(sync_session) -> None:
        current = sync_session.get(PrintQueueEntry, entry.id)
        if review.needs_review(ctx, review.item_targets(sync_session, current)):
            current.review_state = ReviewState.PENDING
        if held and current.sliced_file_id is not None:
            est = current.reserved_cost
            if est is None:
                found = estimate_item_sync(sync_session, settings, current)
                est = Decimal(str(found)) if found is not None else None
            billing.reserve(sync_session, cfg, current, est, user_id=current.created_by_user_id)

    await db.run_sync(_gates)


async def start_entry(
    db: AsyncSession, settings: Settings, entry_id: int, ctx: AuthContext
) -> QueueEntryOut:
    """Release a ``manual_start`` entry for dispatch."""
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    _require_printer_chosen(entry)
    if entry.state not in (QueueState.WAITING, QueueState.READY, QueueState.HELD):
        raise HTTPException(status.HTTP_409_CONFLICT, f"cannot start a {entry.state.value} entry")
    entry.released_at = datetime.now(UTC)
    entry.released_by_user_id = ctx.user.id
    await db.commit()
    await announce([entry.model_id])
    await db.refresh(entry)
    return (await _to_out(db, settings, [entry]))[0]


async def cancel_schedule(db: AsyncSession, settings: Settings, entry_id: int) -> QueueEntryOut:
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)
    entry.scheduled_at = None
    await db.commit()
    await announce([entry.model_id])
    await db.refresh(entry)
    return (await _to_out(db, settings, [entry]))[0]


async def resume_printer_queue(db: AsyncSession, printer_id: int, ctx: AuthContext) -> int:
    """Re-queue a printer's SKIPPED entries (``previous_failed`` skips).
    Resuming acknowledges the earlier failure, so the entries stop requiring
    a successful predecessor."""
    deny_over_mcp()
    rows = list(
        (
            await db.execute(
                select(PrintQueueEntry).where(
                    PrintQueueEntry.state == QueueState.SKIPPED,
                    PrintQueueEntry.assigned_printer_id == printer_id,
                )
            )
        )
        .scalars()
        .all()
    )
    for e in rows:
        e.state = QueueState.WAITING if e.sliced_file_id is None else QueueState.READY
        e.hold_reason = None
        e.last_error = None
        e.assigned_printer_id = None
        e.require_previous_success = False
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            printer_id=printer_id,
            action="queue_resume",
            payload={"entry_ids": [e.id for e in rows]},
        )
    )
    await db.commit()
    await announce([e.model_id for e in rows])
    return len(rows)


# ---------------------------------------------------------------------------
# P7 review/billing plan Task 6: review inbox + approve/reject.
# ---------------------------------------------------------------------------


def _reviewable_ids_sync(s: Session, ctx: AuthContext) -> list[int]:
    """Every ``pending`` entry ``ctx`` is allowed to act on
    (``app.services.review.can_review``), oldest position first."""
    items = (
        s.execute(
            select(PrintQueueEntry)
            .where(PrintQueueEntry.review_state == ReviewState.PENDING)
            .order_by(PrintQueueEntry.position)
        )
        .scalars()
        .all()
    )
    return [item.id for item in items if review.can_review(ctx, s, item)]


async def review_inbox(
    db: AsyncSession, settings: Settings, ctx: AuthContext
) -> list[QueueEntryOut]:
    ids = await db.run_sync(_reviewable_ids_sync, ctx)
    if not ids:
        return []
    entries = list(
        (
            await db.execute(
                select(PrintQueueEntry)
                .where(PrintQueueEntry.id.in_(ids))
                .order_by(PrintQueueEntry.position)
            )
        )
        .scalars()
        .all()
    )
    return await _to_out(db, settings, entries)


async def review_inbox_count(db: AsyncSession, ctx: AuthContext) -> int:
    ids = await db.run_sync(_reviewable_ids_sync, ctx)
    return len(ids)


async def review_entry(
    db: AsyncSession,
    settings: Settings,
    entry_id: int,
    payload: ReviewIn,
    ctx: AuthContext,
) -> QueueEntryOut:
    """Approve/reject a pending review. 404 unknown; 403 unless
    ``can_review``; 409 unless ``review_state == pending``. A reject also
    releases the item's open reservation (``billing.release``) -- one
    commit covers the state transition and the release together.
    """
    deny_over_mcp()
    entry = await _get_entry_or_404(db, entry_id)

    def _apply(s: Session) -> None:
        current = s.get(PrintQueueEntry, entry.id)
        if not review.can_review(ctx, s, current):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "not a reviewer for this item")
        if current.review_state != ReviewState.PENDING:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"cannot review from state {current.review_state.value}",
            )
        current.review_state = (
            ReviewState.APPROVED if payload.action == "approve" else ReviewState.REJECTED
        )
        current.reviewed_by = ctx.user.id
        current.reviewed_at = datetime.now(UTC)
        current.review_note = payload.note
        if payload.action == "reject":
            billing.release(s, current, user_id=ctx.user.id)

    await db.run_sync(_apply)
    await db.commit()
    await announce([entry.model_id])
    await db.refresh(entry)
    out = await _to_out(db, settings, [entry])
    return out[0]
