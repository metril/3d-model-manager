"""A person's build of a guide: needed = the list x copies, set against what
was printed, is printing or is queued, and what the whole costs. Own builds
only, and only of a model the person can read."""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import logging
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal

import anyio
from fastapi import HTTPException, status
from sqlalchemy import BigInteger, String, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import visible_jobs, visible_printer_ids
from app.config import Settings
from app.models import BlobMeta, BlobParts, GuideBuild, GuideProgress
from app.models.enums import ArchiveResult, BlobFormat, PrintJobState, QueueState
from app.models.library import Blob, File, PrintQueueEntry, Revision
from app.models.printing import PrintArchive, PrintJob
from app.schemas.builds import (
    BuildCost,
    BuildFinishIn,
    BuildFinishOut,
    BuildItem,
    BuildLast,
    BuildOut,
    BuildPart,
    BuildPrint,
    BuildPutIn,
    BuildStock,
    BuildUnpriced,
    BuildUsed,
    FinishedBuild,
    FinishedBuilds,
)
from app.services import (
    events,
    file_parts,
    guides,
    hardware_match,
    hardware_stock,
    library,
    print_match,
)
from app.services.app_config import get_app_config
from app.services.costing import CostRates, estimate_cost
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version
from app.services.mcp_guard import deny_over_mcp
from app.services.redis_pool import get_async_redis
from app.text import csv_safe

logger = logging.getLogger(__name__)

EVENT = "guide_build.updated"
_ACTIVE = (
    PrintJobState.UPLOADING,
    PrintJobState.STARTING,
    PrintJobState.PRINTING,
    PrintJobState.PAUSED,
)
_ENDED = (PrintJobState.FINISHED, PrintJobState.FAILED, PrintJobState.CANCELED)
_TERMINAL = (QueueState.DONE, QueueState.FAILED, QueueState.SKIPPED)


def _any(values: Iterable[int]):
    return func.any(literal(list(values), ARRAY(BigInteger)))


# -- matching -------------------------------------------------------------


@dataclass(frozen=True)
class _File:
    path: str
    blob_hash: str


@dataclass
class _Matcher:
    """Which list lines a file, or a part inside it, is."""

    # (path, part key) -> (lines in list order, blob hash now, fingerprint now)
    lines: dict[tuple[str, str | None], tuple[list[int], str, str | None]]
    files: dict[int, _File]  # of this model
    prints: dict[tuple[str, str], str] = field(default_factory=dict)  # fingerprints by blob
    # sliced file -> (the file it was sliced from, what that held)
    sliced_from: dict[int, tuple[int, str]] = field(default_factory=dict)

    def match(
        self, fid: int, key: str | None, content: str | None = None, printed: str | None = None
    ) -> list[int]:
        """``content`` and ``printed``: what the file held, and the part's fingerprint,
        when it was printed."""
        file = self.files.get(fid)
        if file is None:
            return []
        found = self.lines.get((file.path, key))
        if found is None:
            return []
        lines, blob, fingerprint = found
        content = content or file.blob_hash
        if content == blob:
            return lines
        same = key is not None and (printed or self.prints.get((content, key))) == fingerprint
        return lines if same else []

    def units(
        self,
        rows: dict,
        printed: Sequence[int],
        files: Iterable[int],
        plate: int | None,
        skipped: frozenset[int] = frozenset(),
    ) -> list[tuple[list[int], int]]:
        """What one run gives, as ``(lines, copies)``: every part recorded on
        the plate, else one of the whole file printed or sliced."""
        on_plate = print_match.parts_on(rows, printed, plate, skipped)
        out = [(found, n) for row, n in on_plate.items() if n and (found := self.match(*row))]
        recorded = {(fid, key) for fid, key, *_ in on_plate}
        # all of a file's objects skipped: the whole file was not made either
        left: dict[int, int] = {}
        for (fid, *_), n in on_plate.items():
            left[fid] = left.get(fid, 0) + n
        recorded |= {(fid, None) for fid, n in left.items() if not n}
        held = dict(self.sliced_from[f] for f in printed if f in self.sliced_from)
        for fid in (*printed, *sorted(set(files) - set(printed))):
            if (fid, None) not in recorded and (found := self.match(fid, None, held.get(fid))):
                out.append((found, 1))
                break
        return out


def _give(units: list[tuple[list[int], int]], needed: list[int], into: list[int], taken) -> None:
    """Add ``units`` to ``into``; lines sharing a part fill in list order.
    ``taken`` are the counts that already use up a line's room."""
    for lines, count in units:
        rooms = [(i, needed[i] - sum(c[i] for c in taken)) for i in lines]
        for i, n in print_match.spread(rooms, count):
            into[i] += n


# -- reading --------------------------------------------------------------


async def _mine(db: AsyncSession, model_id: int, user_id: int):
    """``(open build or None, since when the count runs)``."""
    mine = (GuideBuild.model_id == model_id, GuideBuild.user_id == user_id)
    row = await db.scalar(
        select(GuideBuild)
        .where(*mine, GuideBuild.finished_at.is_(None))
        .execution_options(populate_existing=True)
    )
    if row is not None:
        return row, row.started_at
    return None, await db.scalar(select(func.max(GuideBuild.finished_at)).where(*mine))


@dataclass
class _Printed:
    """A queue entry or job that has not ended."""

    printed: tuple[int, ...]
    files: frozenset[int]
    plate: int | None
    copies: int
    printing: bool
    skipped: frozenset[int] = frozenset()


async def _pending(db: AsyncSession, actor: Actor, model_id: int, others: set) -> list[_Printed]:
    ctx = actor.view
    stmt = select(PrintQueueEntry).where(
        PrintQueueEntry.model_id == model_id, PrintQueueEntry.state.notin_(_TERMINAL)
    )
    if ctx is not None and (visible := visible_printer_ids(ctx)) is not None:
        for column in (PrintQueueEntry.printer_id, PrintQueueEntry.assigned_printer_id):
            stmt = stmt.where(or_(column.is_(None), column.in_(list(visible))))
    entries = list(await db.scalars(stmt.execution_options(populate_existing=True)))
    linked = {e.print_job_id for e in entries if e.print_job_id is not None}
    states, skips = {}, {}
    if linked:
        for job_id, state, skipped in await db.execute(
            select(PrintJob.id, PrintJob.state, PrintJob.skipped_objects).where(
                PrintJob.id == _any(linked)
            )
        ):
            states[job_id], skips[job_id] = state, frozenset(skipped or ())
    jobs = select(
        PrintJob.id, PrintJob.file_id, PrintJob.plate, PrintJob.state, PrintJob.skipped_objects
    ).where(
        PrintJob.state.in_((PrintJobState.QUEUED, *_ACTIVE)),
        PrintJob.file_id.in_(
            select(File.id)
            .join(Revision, Revision.id == File.revision_id)
            .where(Revision.model_id == model_id)
        ),
    )
    if ctx is not None and (seen := visible_jobs(ctx)) is not None:
        jobs = jobs.where(seen)
    if others:
        jobs = jobs.where(
            or_(PrintJob.created_by_user_id.is_(None), PrintJob.created_by_user_id.notin_(others))
        )
    entries_jobs = {e.print_job_id for e in entries}
    loose = [j for j in await db.execute(jobs) if j.id not in entries_jobs]
    entries = [
        e
        for e in entries
        if e.created_by_user_id not in others and states.get(e.print_job_id) not in _ENDED
    ]
    families = await print_match.file_families(
        db,
        {f for e in entries for f in (e.file_id, e.sliced_file_id) if f is not None}
        | {j.file_id for j in loose},
    )
    none = frozenset()
    out = [
        _Printed(
            tuple(f for f in (e.sliced_file_id, e.file_id) if f is not None),
            families.get(e.sliced_file_id, none) | families.get(e.file_id, none),
            e.plate,
            e.copies,
            states.get(e.print_job_id) in _ACTIVE,
            # one job's skips say nothing of the entry's other copies
            skips.get(e.print_job_id, frozenset()) if e.copies == 1 else frozenset(),
        )
        for e in entries
    ]
    out += [
        _Printed(
            (j.file_id,),
            families.get(j.file_id, none),
            j.plate,
            1,
            j.state in _ACTIVE,
            frozenset(j.skipped_objects or ()),
        )
        for j in loose
    ]
    return out


@dataclass
class _Plate:
    """A plate of a sliced file of the version that could be printed."""

    file_id: int
    plate: int
    blob_hash: str
    created_at: datetime
    data: dict  # the slicer's facts about it
    units: list[tuple[list[int], int]] = field(default_factory=list)
    gives: dict[int, int] = field(default_factory=dict)  # line -> copies per run


async def _matcher(db: AsyncSession, ctx: guides.Context, model_id: int, ids: set[int]):
    """The matcher, and the recorded parts of ``ids``."""
    rows = await print_match.plate_rows(db, ids)
    ids = ids | {r.part_file_id for found in rows.values() for r in found if r.part_file_id}
    files = {
        fid: _File(path, blob)
        for fid, path, blob in await db.execute(
            select(File.id, File.rel_path, File.blob_hash)
            .join(Revision, Revision.id == File.revision_id)
            .where(File.id == _any(ids), Revision.model_id == model_id)
        )
    }
    lines: dict = {}
    for i, part in enumerate(ctx.parts):
        file = ctx.targets.files.get(part.ref.path)
        if file is None:
            continue
        key, fingerprint = part.ref.part, None
        if key is not None:
            _, found = await ctx.targets.parts(file.blob_hash)
            if key not in found:
                continue
            fingerprint = found[key].fingerprint
        lines.setdefault((part.ref.path, key), ([], file.blob_hash, fingerprint))[0].append(i)
    matcher = _Matcher(lines, files)
    for fid, meta in await db.execute(
        select(File.id, File.source_meta).where(File.id == _any(ids))
    ):
        src = (meta or {}).get("sliced_from") or {}
        if src.get("file_id") is not None and src.get("blob_hash"):
            matcher.sliced_from[fid] = (src["file_id"], src["blob_hash"])
    keyed = {
        r.part_hash or files[r.part_file_id].blob_hash
        for found in rows.values()
        for r in found
        if r.part_key is not None and r.part_file_id in files
    }
    if keyed:
        found_parts = await db.execute(
            select(BlobParts.blob_hash, BlobParts.parts).where(
                BlobParts.blob_hash == func.any(literal(list(keyed), ARRAY(String)))
            )
        )
        for blob, parts in found_parts:
            matcher.prints.update({(blob, p["key"]): p["fingerprint"] for p in parts or []})
    return matcher, rows


async def _sliced(db: AsyncSession, revision_id: int) -> list:
    """The version's sliced files that may be picked without being asked for."""
    return list(
        await db.execute(
            select(File.id, File.blob_hash, File.created_at, File.source_meta, BlobMeta)
            .join(Blob, Blob.hash == File.blob_hash)
            .outerjoin(BlobMeta, BlobMeta.blob_hash == File.blob_hash)
            .where(
                File.revision_id == revision_id,
                Blob.format == BlobFormat.GCODE_3MF,
                library.may_pick_automatically(),
            )
        )
    )


def _source(meta: dict | None) -> list[int]:
    found = ((meta or {}).get("sliced_from") or {}).get("file_id")
    return [] if found is None else [found]


def _plates(sliced: list, matcher: _Matcher, rows: dict) -> list[_Plate]:
    out = []
    for fid, blob, created_at, meta, blob_meta in sliced:
        raw = {p.get("index") or 1: p for p in library._raw_plates(blob_meta) or []}
        source = _source(meta)
        by_plate: dict = {}
        for r in rows.get(fid, ()):
            by_plate.setdefault(r.plate, []).append(r)
        for plate, data in sorted((raw or {1: {}}).items()):
            mine = {f: rows.get(f, ()) for f in source}
            mine[fid] = by_plate.get(plate, []) + by_plate.get(None, [])
            units = matcher.units(mine, (fid,), source, plate)
            if not units:
                continue
            found = _Plate(fid, plate, blob, created_at, data, units)
            for lines, n in units:
                for i in lines:
                    found.gives[i] = found.gives.get(i, 0) + n
            out.append(found)
    return out


def _run_price(plate: _Plate, history: dict, rates: CostRates) -> Decimal | None:
    """What one run of it cost so far, else the estimate; None when unknown."""
    costs = history.get((plate.blob_hash, plate.plate))
    if costs:
        return sum(costs, Decimal(0)) / len(costs)
    usages = [
        (None, f["used_g"])
        for f in plate.data.get("filaments") or []
        if f.get("used_g") is not None
    ]
    if not usages and plate.data.get("weight_g") is None:
        return None
    found = estimate_cost(plate.data, usages, rates)
    return None if found is None else Decimal(str(found))


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def _money(value: Decimal) -> float:
    return float(_cents(value))


async def _build(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    model,
    revision_id: int,
    row,
    shopping: list | None = None,
) -> BuildOut:
    """``shopping`` is filled with ``(guide item, BuildItem, unit price)``."""
    ctx = await guides._context(db, actor, model, revision_id, row.version, row.doc)
    build, since = await _mine(db, model.id, actor.user_id)
    copies = build.copies if build is not None else 1
    others = set(
        await db.scalars(
            select(GuideBuild.user_id).where(
                GuideBuild.model_id == model.id,
                GuideBuild.finished_at.is_(None),
                GuideBuild.user_id != actor.user_id,
            )
        )
    )
    closed: dict[int, list] = {}  # another's finished builds: their prints stay in them
    for user_id, start, end in await db.execute(
        select(GuideBuild.user_id, GuideBuild.started_at, GuideBuild.finished_at).where(
            GuideBuild.model_id == model.id,
            GuideBuild.finished_at.is_not(None),
            GuideBuild.user_id != actor.user_id,
        )
    ):
        closed.setdefault(user_id, []).append((start, end))

    def theirs(run: print_match.Run) -> bool:
        at = run.created_at
        return run.by_user_id in others or (
            at is not None
            and any((s is None or at > s) and at <= e for s, e in closed.get(run.by_user_id, ()))
        )

    # every finished run, of any time: the older ones say what a plate costs
    runs = [
        r
        for r in await print_match.runs(db, PrintArchive.model_id == model.id, actor.view)
        if r.result == ArchiveResult.COMPLETED.value
    ]
    pending = await _pending(db, actor, model.id, others)
    sliced = await _sliced(db, revision_id)
    ids = {f for r in runs for f in r.file_ids}
    ids |= {f for p in pending for f in (*p.printed, *p.files)}
    ids |= {f for s in sliced for f in (s.id, *_source(s.source_meta))}
    matcher, rows = await _matcher(db, ctx, model.id, ids)

    needed = [p.quantity * copies for p in ctx.parts]
    done, printing, queued = ([0] * len(needed) for _ in range(3))
    succeeded: dict[tuple[int, int], datetime] = {}
    history: dict[tuple[str, int], list[Decimal]] = {}
    for run in runs:
        if run.printed:
            fid, plate = run.printed[0], run.plate or 1
            if run.created_at is not None:
                succeeded.setdefault((fid, plate), run.created_at)  # newest first
            if run.total_cost is not None and fid in matcher.files:
                key = (matcher.files[fid].blob_hash, plate)
                history.setdefault(key, []).append(Decimal(str(run.total_cost)))
        new = since is None or (run.created_at is not None and run.created_at > since)
        if new and not theirs(run):
            units = matcher.units(rows, run.printed, run.file_ids, run.plate, run.skipped)
            _give(units, needed, done, [done])
    for bucket, is_printing in ((printing, True), (queued, False)):
        for item in pending:
            if item.printing == is_printing:
                units = matcher.units(rows, item.printed, item.files, item.plate, item.skipped)
                units = [(lines, n * item.copies) for lines, n in units]
                _give(
                    units, needed, bucket, [done, printing, *([queued] if not is_printing else [])]
                )

    ticks = set(
        (
            await db.execute(
                select(GuideProgress.kind, GuideProgress.item_id).where(
                    GuideProgress.revision_id == revision_id,
                    GuideProgress.user_id == actor.user_id,
                )
            )
        ).all()
    )

    plates = _plates(sliced, matcher, rows)
    plates.sort(
        key=lambda p: (
            (at := succeeded.get((p.file_id, p.plate))) is not None,
            at or p.created_at,
            p.created_at,
            p.file_id,
            -p.plate,
        ),
        reverse=True,
    )
    chosen: dict[int, _Plate] = {}
    for p in plates:
        for i in p.gives:
            chosen.setdefault(i, p)

    parts = []
    for i, part in enumerate(ctx.parts):
        ticked = ("part", part.id) in ticks
        missing = 0 if ticked else max(0, needed[i] - done[i] - printing[i] - queued[i])
        plate = chosen.get(i)
        parts.append(
            BuildPart(
                id=part.id,
                needed=needed[i],
                done=done[i],
                printing=printing[i],
                queued=queued[i],
                missing=missing,
                ticked=ticked,
                print=plate
                and BuildPrint(
                    file_id=plate.file_id,
                    plate=plate.plate,
                    gives=plate.gives[i],
                    runs=math.ceil(missing / plate.gives[i]),
                ),
            )
        )

    cfg = await get_app_config(db, settings)
    rates = CostRates.from_config(cfg)
    unpriced: dict[tuple[str, str], BuildUnpriced] = {}

    def leave_out(kind: str, at: int, reason: str) -> None:
        line = ctx.parts[at] if kind == "part" else ctx.items[at]
        found = BuildUnpriced(kind=kind, id=line.id, name=line.name, reason=reason)
        unpriced.setdefault((kind, line.id), found)

    printed_cost = Decimal(0)
    covered = [0] * len(needed)
    for i in range(len(needed)):
        uncovered = needed[i] - covered[i]
        if uncovered <= 0:
            continue
        plate = chosen.get(i)
        if plate is None:
            leave_out("part", i, "not_sliced")
            continue
        count = math.ceil(uncovered / plate.gives[i])
        before = list(covered)
        _give([(lines, n * count) for lines, n in plate.units], needed, covered, [covered])
        price = _run_price(plate, history, rates)
        if price is None:
            for j in range(len(needed)):
                if covered[j] > before[j] and before[j] < needed[j]:
                    leave_out("part", j, "no_cost")
        else:
            printed_cost += price * count

    bought = Decimal(0)
    items = []
    wanted = [(i.hardware_id, i.source_id) for i in ctx.items]
    owned = await hardware_match.matching_ids(
        db, actor.user_id, [w for w in wanted if w[0] is not None]
    )
    # One rounding for need, suggestion and take: stock counts hundredths, a
    # need rounds up to them once, after the copies.
    needs = [
        (guides._exact(item.quantity) * copies).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        for item in ctx.items
    ]
    found = [owned.get(w) or hardware_match.Found() for w in wanted]
    shares = hardware_match.allocate(list(zip(needs, found, strict=True)))
    for i, item in enumerate(ctx.items):
        need, rows, kept = needs[i], found[i].rows, shares[i]
        ticked = ("item", item.id) in ticks
        stocked = item.hardware_id is not None
        assigned = sum((n for _, n in kept), Decimal(0))
        to_buy = Decimal(0) if ticked else max(Decimal(0), need - assigned)
        price = None
        if item.unit_cost is not None:
            price = guides._exact(item.unit_cost)
        else:
            price = next((o.unit_cost for o in rows if o.unit_cost is not None), None)
        cost = None
        if price is None:
            leave_out("item", i, "no_price")
        else:
            cost = _cents(price * need)
            bought += cost
        line = BuildItem(
            id=item.id,
            needed=float(need),
            ticked=ticked,
            cost=None if cost is None else float(cost),
            hardware_id=item.hardware_id,
            source=item.source,
            unknown_maker=float(found[i].unknown),
            have=found[i].made_of(),
            have_total=float(found[i].total()) if stocked else None,
            assigned=float(assigned) if stocked else None,
            to_buy=float(to_buy),
            assigned_stock=[
                BuildStock(
                    stock_id=o.stock_id,
                    name=o.name,
                    source=o.source,
                    material=o.material,
                    quantity=float(n),
                )
                for o, n in kept
            ],
        )
        items.append(line)
        if shopping is not None:
            shopping.append((item, line, price))

    unread = await _unread(db, model.id)
    last = await _last_finished(db, model.id, actor.user_id)
    return BuildOut(
        id=build.id if build is not None else None,
        copies=copies,
        started_at=since,
        reading=bool(unread),
        parts=parts,
        items=items,
        cost=BuildCost(
            print=_money(printed_cost),
            bought=_money(bought),
            total=_money(_cents(printed_cost) + bought),
            complete=not unpriced,
            currency=cfg.currency,
            unpriced=list(unpriced.values()),
        ),
        # What ``undo`` takes: the newest one, while no build is open.
        last_finished=None
        if last is None
        else BuildLast(id=last.id, finished_at=last.finished_at, can_undo=build is None),
    )


async def _last_finished(db: AsyncSession, model_id: int, user_id: int) -> GuideBuild | None:
    return await db.scalar(
        select(GuideBuild)
        .where(
            GuideBuild.model_id == model_id,
            GuideBuild.user_id == user_id,
            GuideBuild.finished_at.is_not(None),
        )
        .order_by(GuideBuild.finished_at.desc())
        .limit(1)
    )


async def _unread(db: AsyncSession, model_id: int) -> list[int]:
    """Versions of the model with sliced files whose plates were never read."""
    return list(
        await db.scalars(
            select(File.revision_id)
            .join(Revision, Revision.id == File.revision_id)
            .join(Blob, Blob.hash == File.blob_hash)
            .where(
                Revision.model_id == model_id,
                Blob.format == BlobFormat.GCODE_3MF,
                File.verified_at.is_not(None),
                file_parts.unread(),
            )
            .distinct()
        )
    )


async def _read_later(settings: Settings, revision_ids: list[int]) -> None:
    from app.tasks.slicing import read_plate_parts  # imports services that import this

    client = get_async_redis(settings.redis_url)
    try:
        for revision_id in revision_ids:
            if await client.set(f"plate_parts:{revision_id}", "1", nx=True, ex=300):
                send = functools.partial(read_plate_parts.apply_async, args=[revision_id])
                await anyio.to_thread.run_sync(send)
    except Exception:
        logger.warning("could not queue a reading of plates", exc_info=True)
    finally:
        await client.aclose()


async def _guide(db: AsyncSession, actor: Actor, revision_id: int):
    """The read check, then the guide; 404 ``no_guide``."""
    model, revision_id, row = await guides.open_guide(db, actor, revision_id)
    if guides.is_blank(row.doc):
        raise guides.no_guide(revision_id)
    return model, revision_id, row


async def read(db: AsyncSession, settings: Settings, actor: Actor, revision_id: int) -> BuildOut:
    async with guides.snapshot(db):
        model, revision_id, row = await _guide(db, actor, revision_id)
        out = await _build(db, settings, actor, model, revision_id, row)
        unread = await _unread(db, model.id) if out.reading else []
    if unread:
        await _read_later(settings, unread)
    return out


async def to_buy_csv(
    db: AsyncSession, settings: Settings, actor: Actor, revision_id: int
) -> tuple[str, bytes]:
    """``(file name, content)``: the bought lines with something left to buy."""
    shopping: list = []
    async with guides.snapshot(db):
        model, revision_id, row = await _guide(db, actor, revision_id)
        await _build(db, settings, actor, model, revision_id, row, shopping)
    buf = io.StringIO()
    w = csv.writer(buf)
    head = ("name", "standard", "maker", "part_number", "have in total", "assigned here")
    w.writerow((*head, "to buy", "unit", "price", "link"))
    for item, line, price in shopping:
        if line.to_buy <= 0:
            continue
        cells = (
            item.name,
            item.hardware.standard if item.hardware else None,
            line.source.brand if line.source else None,
            line.source.part_number if line.source else None,
            None if line.have_total is None else guides._plain(guides._exact(line.have_total)),
            None if line.assigned is None else guides._plain(guides._exact(line.assigned)),
            guides._plain(guides._exact(line.to_buy)),
            item.unit,
            None if price is None else guides._plain(price),
            item.url or (line.source.url if line.source else None),
        )
        w.writerow([csv_safe(v) if isinstance(v, str) else v for v in cells])
    return f"{model.name}-to-buy.csv", ("\ufeff" + buf.getvalue()).encode("utf-8", "replace")


def answer(out: BuildOut, if_none_match: str | None) -> tuple[str, bytes | None]:
    """``(ETag, body)``; no body when the caller's copy is current."""
    body = out.model_dump_json().encode()
    tag = f'"{hashlib.sha256(body).hexdigest()[:20]}"'
    return tag, None if guides.fresh(if_none_match, tag) else body


# -- changing -------------------------------------------------------------


async def _locked(db: AsyncSession, model_id: int, user_id: int):
    """``_mine``, holding one person's changes of one model apart."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"guide_build:{model_id}:{user_id}")))
    )
    return await _mine(db, model_id, user_id)


async def _announce(settings: Settings, actor: Actor, model_id: int) -> None:
    payload = {"type": EVENT, "model_id": model_id, "user_id": actor.user_id}
    await events.publish_event(settings.redis_url, payload)


async def put(
    db: AsyncSession, settings: Settings, actor: Actor, revision_id: int, body: BuildPutIn
) -> BuildOut:
    """Change the copies of the open build, making one if there is none."""
    deny_over_mcp()
    model, revision_id, _ = await _guide(db, actor, revision_id)
    model_id = model.id
    row, since = await _locked(db, model_id, actor.user_id)
    if row is None:
        await db.execute(
            insert(GuideBuild).values(
                model_id=model_id,
                revision_id=revision_id,
                user_id=actor.user_id,
                copies=body.copies,
                started_at=since,
            )
        )
    else:
        row.copies, row.revision_id = body.copies, revision_id
    await db.commit()
    await _announce(settings, actor, model_id)
    return await read(db, settings, actor, revision_id)


async def finish(
    db: AsyncSession, settings: Settings, actor: Actor, revision_id: int, body: BuildFinishIn
) -> BuildFinishOut:
    """Close the build the person sees; the next count starts now. Their ticks
    on this version are cleared, and kept for ``undo``, and ``body.take`` leaves
    their stock. The same finish sent again is answered as the first was and takes
    nothing; a build with nothing in it stays open."""
    deny_over_mcp()
    model, revision_id, guide = await _guide(db, actor, revision_id)
    model_id = model.id
    row, since = await _locked(db, model_id, actor.user_id)
    last = await _last_finished(db, model_id, actor.user_id)
    if (
        last is not None
        and last.started_at == body.started_at
        and last.copies == body.copies
        and body.build in (None, last.id)
        and _asked(body) == _was_taken(last.taken)
    ):
        return BuildFinishOut(id=last.id, finished_at=last.finished_at, used=_used(last.taken))
    seen = (row.id if row else None, row.copies if row else 1, since)
    if (body.build, body.copies, body.started_at) != seen:
        raise OpError(status.HTTP_409_CONFLICT, "build_changed", "the build changed: read it again")
    now = await _build(db, settings, actor, model, revision_id, guide)
    ticked_step = select(GuideProgress.item_id).where(
        GuideProgress.revision_id == revision_id,
        GuideProgress.user_id == actor.user_id,
        GuideProgress.kind == "step",
    )
    if not (
        body.take
        or any(p.done or p.ticked for p in now.parts)
        or any(i.ticked for i in now.items)
        or await db.scalar(ticked_step.limit(1))
    ):
        raise OpError(
            status.HTTP_409_CONFLICT,
            "empty_build",
            "nothing is printed, ticked or taken in this build",
        )
    if row is None:
        row = GuideBuild(
            model_id=model_id, user_id=actor.user_id, copies=body.copies, started_at=since
        )
        db.add(row)
    takes = [(t.item_id, t.stock_id, t.quantity) for t in body.take]
    taken = await hardware_stock.take(db, actor.user_id, takes) if takes else []
    ticks = await db.execute(
        delete(GuideProgress)
        .where(GuideProgress.revision_id == revision_id, GuideProgress.user_id == actor.user_id)
        .returning(GuideProgress.kind, GuideProgress.item_id)
    )
    row.taken = {"ticks": [list(t) for t in ticks], "stock": taken}
    row.revision_id = revision_id
    row.finished_at = datetime.now(UTC)
    await db.flush()
    out = BuildFinishOut(id=row.id, finished_at=row.finished_at, used=_used(row.taken))
    cleared = bool(row.taken["ticks"])
    await db.commit()
    await _announce(settings, actor, model_id)
    if cleared:
        await _ticks_changed(settings, actor, revision_id)
    if taken:
        await hardware_stock.announce(settings, actor.user_id)
    return out


def _asked(body: BuildFinishIn) -> list[tuple]:
    return sorted((t.item_id or "", t.stock_id, t.quantity) for t in body.take)


def _was_taken(taken: dict | None) -> list[tuple]:
    return sorted(
        (t["item"] or "", t["stock_id"], Decimal(t["quantity"]))
        for t in (taken or {}).get("stock") or []
    )


def _used(taken: dict | None) -> list[BuildUsed]:
    keys = ("hardware_id", "name", "maker", "quantity")
    return [
        BuildUsed(item_id=t["item"], **{k: t[k] for k in keys})
        for t in (taken or {}).get("stock") or []
    ]


async def finished(
    db: AsyncSession, actor: Actor, revision_id: int, cursor: int | None, limit: int
) -> FinishedBuilds:
    """The person's finished builds of the model, newest first."""
    model, _, _ = await _guide(db, actor, revision_id)
    limit = guides._limit(limit, 20, 100)
    stmt = select(GuideBuild).where(
        GuideBuild.model_id == model.id,
        GuideBuild.user_id == actor.user_id,
        GuideBuild.finished_at.is_not(None),
    )
    if cursor is not None:
        stmt = stmt.where(GuideBuild.id < min(cursor, 2**63 - 1))
    rows = list(await db.scalars(stmt.order_by(GuideBuild.id.desc()).limit(limit + 1)))
    items = [
        FinishedBuild(id=r.id, finished_at=r.finished_at, copies=r.copies, used=_used(r.taken))
        for r in rows[:limit]
    ]
    return FinishedBuilds(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


async def _ticks_changed(settings: Settings, actor: Actor, revision_id: int) -> None:
    payload = {
        "type": "guide_progress.updated",
        "revision_id": revision_id,
        "user_id": actor.user_id,
    }
    await events.publish_event(settings.redis_url, payload)


async def undo(db: AsyncSession, settings: Settings, actor: Actor, build_id: int) -> BuildOut:
    """Open the person's newest build again and put its ticks back."""
    deny_over_mcp()
    missing = HTTPException(status.HTTP_404_NOT_FOUND, f"build {build_id} not found")
    found = await db.get(GuideBuild, build_id) if 0 < build_id < 2**63 else None
    if found is None or found.user_id != actor.user_id:
        raise missing
    model_id = found.model_id
    current = await db.scalar(
        select(Revision.id).where(Revision.id == found.revision_id, Revision.deleted_at.is_(None))
    )
    if current is None:
        current = (await library.get_model_by_id(db, model_id)).current_revision_id
    model, revision = await readable_version(db, actor, current)
    revision_id = revision.id
    await _guide(db, actor, revision_id)
    opened, latest = await _locked(db, model_id, actor.user_id)
    row = await db.get(GuideBuild, build_id, populate_existing=True)
    if row is None or opened is not None or row.finished_at != latest:
        raise OpError(
            status.HTTP_409_CONFLICT, "not_last", "only the newest finished build can be undone"
        )
    ticks = (row.taken or {}).get("ticks") or []
    restored = ticks and row.revision_id is not None
    if restored:
        await db.execute(
            insert(GuideProgress)
            .values(
                [
                    {
                        "revision_id": row.revision_id,
                        "user_id": actor.user_id,
                        "kind": kind,
                        "item_id": item_id,
                    }
                    for kind, item_id in ticks
                ]
            )
            .on_conflict_do_nothing()
        )
    taken = (row.taken or {}).get("stock") or []
    if taken:
        await hardware_stock.give_back(db, actor.user_id, taken)
    await db.execute(
        update(GuideBuild).where(GuideBuild.id == build_id).values(finished_at=None, taken=None)
    )
    await db.commit()
    await _announce(settings, actor, model_id)
    if restored:
        await _ticks_changed(settings, actor, revision_id)
    if taken:
        await hardware_stock.announce(settings, actor.user_id)
    return await read(db, settings, actor, revision_id)
