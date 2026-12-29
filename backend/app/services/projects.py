"""V4 projects: CRUD, BOM, progress/cost rollups, timeline, templates,
export and "queue remaining"."""

from __future__ import annotations

import csv
import io
import json
import math
import shutil
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import anyio
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.archives import can_write
from app.api.deps import AuthContext, require_owner_or_admin, visible_jobs
from app.config import Settings
from app.models import HardwareItem, HardwareSource
from app.models.audit_log import AuditLog
from app.models.enums import ArchiveResult, QueueState
from app.models.library import File, Model, PrintQueueEntry, Revision
from app.models.printing import PrintArchive, PrintJob
from app.models.projects import Project, ProjectAttachment, ProjectEvent, ProjectItem
from app.schemas import projects as s
from app.schemas.hardware import HardwareSourceOut
from app.schemas.queue import QueueEnqueueIn
from app.services import guides, hardware, hardware_match, library, print_match
from app.services import queue as queue_service
from app.services import tags as tags_svc
from app.services.library_ops import Actor
from app.services.mcp_guard import deny_over_mcp
from app.text import csv_safe, plural

_TERMINAL = (QueueState.DONE, QueueState.FAILED, QueueState.SKIPPED)
MAX_ATTACHMENT = 50 * 1024 * 1024


async def get_or_404(db: AsyncSession, project_id: int) -> Project:
    p = await db.get(Project, project_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"project {project_id} not found")
    return p


async def get_owned(db: AsyncSession, ctx: AuthContext, project_id: int) -> Project:
    """Project for a MUTATION: creator or admin only (like models)."""
    p = await get_or_404(db, project_id)
    require_owner_or_admin(ctx, p.created_by_user_id, "change", "project")
    return p


async def log(
    db: AsyncSession,
    ctx: AuthContext | None,
    project: Project,
    kind: str,
    message: str,
    payload: dict | None = None,
) -> None:
    uid = ctx.user.id if ctx else None
    db.add(
        ProjectEvent(
            project_id=project.id, user_id=uid, kind=kind, message=message, payload=payload
        )
    )
    db.add(
        AuditLog(
            user_id=uid,
            created_by_user_id=uid,
            action=f"project_{kind}",
            payload={"project_id": project.id, "message": message, **(payload or {})},
        )
    )


# ---------------------------------------------------------------- rollups


@dataclass
class _Rollup:
    items: list[ProjectItem]
    models: dict[int, Model]
    files: dict[int, File]
    done: dict[int, int] = field(default_factory=dict)
    queued: dict[int, int] = field(default_factory=dict)
    arcs: dict[int, list[tuple[print_match.Run, int]]] = field(default_factory=dict)  # by item id
    # by item id, purchased: what fits, and this line's share of it
    stock: dict[int, tuple[hardware_match.Found, Decimal]] = field(default_factory=dict)
    sources: dict[int, HardwareSourceOut] = field(default_factory=dict)  # by id


def _matches(item: ProjectItem, model_id: int | None, plate: int | None, files) -> bool:
    return (
        item.model_id == model_id
        and (item.plate is None or item.plate == plate)
        and (item.file_id is None or item.file_id in files)
    )


async def _completed_archives(
    db: AsyncSession, project: Project, model_ids: set[int], ctx: AuthContext | None = None
) -> list[print_match.Run]:
    """The project's runs: those linked to it, and its models' since it began."""

    own = PrintArchive.project_id == project.id
    if not model_ids:
        return await print_match.runs(db, own, ctx)
    theirs = PrintArchive.project_id.is_(None) & PrintArchive.model_id.in_(model_ids)

    def since_it_began(a: PrintArchive, ran_at: datetime | None) -> bool:
        return a.project_id == project.id or (ran_at is not None and ran_at >= project.created_at)

    return await print_match.runs(db, own | theirs, ctx, since_it_began)


async def _parts(db: AsyncSession, project_id: int) -> list[ProjectItem]:
    rows = await db.scalars(
        select(ProjectItem)
        .where(
            ProjectItem.project_id == project_id,
            ProjectItem.kind == "part",
            ProjectItem.model_id.is_not(None),
        )
        .order_by(ProjectItem.position, ProjectItem.id)
    )
    return list(rows)


def _count_done(
    parts: list[ProjectItem], runs: list[print_match.Run], rows: dict
) -> tuple[dict[int, int], dict[int, list[tuple[print_match.Run, int]]], dict[int, int]]:
    """Copies done per line, ``(run, copies)`` for each run a line took, and the
    copies by runs alone. A completed run counts once for one line; every part
    recorded on its plate then tops up the lines naming that part's file, so a
    record only ever adds."""
    done: dict[int, int] = {}
    arcs: dict[int, list[tuple[print_match.Run, int]]] = {}

    def give(item_id: int, run: print_match.Run, copies: int) -> None:
        done[item_id] = done.get(item_id, 0) + copies
        arcs.setdefault(item_id, []).append((run, copies))

    counted: list[tuple[print_match.Run, int | None]] = []
    for a in runs:
        if a.result != ArchiveResult.COMPLETED.value:
            continue
        # A hand-linked run whose file is unknown still counts for its model.
        files = a.file_ids or ({i.file_id for i in parts} if a.explicit else set())
        gone = _skipped_whole(rows, a.printed, a.plate, a.skipped)
        cands = [
            i for i in parts if i.file_id not in gone and _matches(i, a.model_id, a.plate, files)
        ]
        # Prefer the most specific line, then the first with room left.
        cands.sort(
            key=lambda i: (i.plate is None, i.file_id is None, done.get(i.id, 0) >= i.quantity)
        )
        if cands:
            give(cands[0].id, a, 1)
        counted.append((a, cands[0].id if cands else None))
    alone = dict(done)
    for a, taken in counted:
        for fid, count in _on_plate(rows, a.printed, a.plate, a.skipped).items():
            cands = [
                i for i in parts if i.file_id == fid and _matches(i, a.model_id, a.plate, {fid})
            ]
            cands.sort(key=lambda i: (i.plate is None, done.get(i.id, 0) >= i.quantity))
            if any(i.id == taken for i in cands):
                count -= 1  # it has that one already
            rooms = [(i.id, i.quantity - done.get(i.id, 0)) for i in cands]
            for item_id, copies in print_match.spread(rooms, count):
                give(item_id, a, copies)
    return done, arcs, alone


def _skipped_whole(rows: dict, files, plate: int | None, skipped: frozenset) -> set[int]:
    """Files every one of whose objects on the plate was skipped."""
    if not skipped:
        return set()
    left: dict[int, int] = {}
    for (fid, *_), count in print_match.parts_on(rows, files, plate, skipped).items():
        left[fid] = left.get(fid, 0) + count
    return {fid for fid, count in left.items() if not count}


def _on_plate(
    rows: dict, files, plate: int | None, skipped: frozenset = frozenset()
) -> dict[int, int]:
    """Copies of whole files recorded on the plate (not parts inside one)."""
    out: dict[int, int] = {}
    for (fid, key, *_), count in print_match.parts_on(rows, files, plate, skipped).items():
        if key is None:
            out[fid] = out.get(fid, 0) + count
    return out


async def _count_queued(
    db: AsyncSession,
    project: Project,
    parts: list[ProjectItem],
    done: dict[int, int],
    alone: dict[int, int],
    finished_jobs: set[int],
) -> dict[int, int]:
    """Copies still to print per item of ``project``. Each queue entry goes to one
    item of one project: the project that queued it, else the oldest open one
    with room for it."""
    mids = {i.model_id for i in parts}
    entries = [
        e
        for e in await db.scalars(
            select(PrintQueueEntry)
            .where(PrintQueueEntry.model_id.in_(mids), PrintQueueEntry.state.notin_(_TERMINAL))
            .order_by(PrintQueueEntry.position, PrintQueueEntry.id)
        )
        if e.print_job_id is None or e.print_job_id not in finished_jobs
    ]
    if not entries:
        return {}
    owner: dict[int, int] = {}
    for pid, payload in await db.execute(
        select(ProjectEvent.project_id, ProjectEvent.payload).where(ProjectEvent.kind == "queue")
    ):
        owner.update(dict.fromkeys((payload or {}).get("entries") or [], pid))
    others = await db.scalars(
        select(Project)
        .join(ProjectItem, ProjectItem.project_id == Project.id)
        .where(
            Project.id != project.id,
            Project.is_template.is_(False),
            Project.status.notin_(("completed", "archived")),
            ProjectItem.kind == "part",
            ProjectItem.model_id.in_(mids),
        )
        .distinct()
    )
    competing = []  # (project, parts, done by runs alone, done)
    for p in sorted([project, *others], key=lambda p: (p.created_at, p.id)):
        if p.id == project.id:
            competing.append((p, parts, alone, done))
            continue
        theirs = await _parts(db, p.id)
        runs = await _completed_archives(db, p, {i.model_id for i in theirs})
        rows = await print_match.plate_rows(db, {f for a in runs for f in a.printed})
        counts = _count_done(theirs, runs, rows)
        competing.append((p, theirs, counts[2], counts[0]))
    families = await print_match.file_families(
        db, {f for e in entries for f in (e.file_id, e.sliced_file_id) if f is not None}
    )
    rows = await print_match.plate_rows(db, {f for fs in families.values() for f in fs})
    queued: dict[int, int] = {}

    skips: dict[int, frozenset[int]] = {}  # by entry; one job's say nothing of other copies
    single = {e.print_job_id: e.id for e in entries if e.print_job_id and e.copies == 1}
    if single:
        found = await db.execute(
            select(PrintJob.id, PrintJob.skipped_objects).where(PrintJob.id.in_(single))
        )
        skips = {single[job_id]: frozenset(ids) for job_id, ids in found if ids}

    def best(e: PrintQueueEntry, files, full: bool, fid: int | None = None) -> list[tuple]:
        """The lines ``e`` may go to, best first (those naming ``fid`` only, if given);
        ``full`` counts what the plates recorded."""
        return sorted(
            (
                got.get(i.id, 0) + queued.get(i.id, 0) >= i.quantity,
                rank,
                i.plate is None,
                i.file_id is None,
                n,
                i.id,
                i.quantity - got.get(i.id, 0) - queued.get(i.id, 0),
            )
            for rank, (p, items, alone_, done_) in enumerate(competing)
            for got in [done_ if full else alone_]
            if owner.get(e.id, p.id) == p.id
            for n, i in enumerate(items)
            if (fid is None or i.file_id == fid) and _matches(i, e.model_id, e.plate or 1, files)
        )

    def files_of(e: PrintQueueEntry) -> frozenset[int]:
        return families.get(e.file_id, frozenset()) | families.get(e.sliced_file_id, frozenset())

    # Entries with a known owner take their room first.
    entries.sort(key=lambda e: e.id not in owner)
    taken: dict[int, int] = {}
    line_file = {i.id: i.file_id for _, items, *_ in competing for i in items}
    for e in entries:
        printed = [f for f in (e.sliced_file_id, e.file_id) if f is not None]
        gone = _skipped_whole(rows, printed, e.plate, skips.get(e.id, frozenset()))
        cands = [c for c in best(e, files_of(e), False) if line_file[c[-2]] not in gone]
        if cands:
            item_id = taken[e.id] = cands[0][-2]
            queued[item_id] = queued.get(item_id, 0) + e.copies
    for e in entries:
        printed = [f for f in (e.sliced_file_id, e.file_id) if f is not None]
        lost = skips.get(e.id, frozenset())
        for fid, count in _on_plate(rows, printed, e.plate, lost).items():
            rooms = [(c[-2], c[-1]) for c in best(e, {fid}, True, fid)]
            copies = count * e.copies
            if any(line == taken.get(e.id) for line, _ in rooms):
                copies -= e.copies  # it has those already
            for item_id, n in print_match.spread(rooms, copies):
                queued[item_id] = queued.get(item_id, 0) + n
    return {i.id: queued.get(i.id, 0) for i in parts}


async def _rollup(db: AsyncSession, project: Project, ctx: AuthContext | None = None) -> _Rollup:
    items = list(
        (
            await db.execute(
                select(ProjectItem)
                .where(ProjectItem.project_id == project.id)
                .order_by(ProjectItem.position, ProjectItem.id)
            )
        )
        .scalars()
        .all()
    )
    parts = [i for i in items if i.kind == "part" and i.model_id is not None]
    mids = {i.model_id for i in parts if i.model_id is not None}
    models = (
        {
            m.id: m
            for m in (
                await db.execute(
                    select(Model).where(Model.id.in_(mids), Model.deleted_at.is_(None))
                )
            ).scalars()
        }
        if mids
        else {}
    )
    fids = {i.file_id for i in parts if i.file_id is not None}
    files = (
        {
            f.id: f
            for f in await db.scalars(
                select(File)
                .join(Revision, Revision.id == File.revision_id)
                .where(File.id.in_(fids), Revision.deleted_at.is_(None))
            )
        }
        if fids
        else {}
    )
    r = _Rollup(items, models, files)
    runs = await _completed_archives(db, project, mids, ctx)
    rows = await print_match.plate_rows(db, {f for a in runs for f in a.printed})
    r.done, r.arcs, alone = _count_done(parts, runs, rows)
    if mids:
        finished = {a.print_job_id for a in runs}
        r.queued = await _count_queued(db, project, parts, r.done, alone, finished)
    return r


async def _makers(db: AsyncSession, r: _Rollup) -> None:
    ids = {i.source_id for i in r.items if i.source_id is not None}
    if ids:
        rows = await db.scalars(select(HardwareSource).where(HardwareSource.id.in_(ids)))
        r.sources = {s.id: hardware.source_out(s) for s in rows}


async def _stock(db: AsyncSession, project: Project, r: _Rollup) -> None:
    """What the owner has of the purchased lines, handed out in line order.
    Nothing is reserved: two projects may count the same parts."""
    await _makers(db, r)
    lines = [i for i in r.items if i.kind == "purchased" and i.hardware_id is not None]
    owner = project.created_by_user_id
    if not lines:
        return
    wanted = [(i.hardware_id, i.source_id) for i in lines]
    found = {} if owner is None else await hardware_match.matching_ids(db, owner, wanted)
    fits = [found.get(w) or hardware_match.Found() for w in wanted]
    needs = [Decimal(max(0, i.quantity - i.acquired)) for i in lines]
    shares = hardware_match.allocate(list(zip(needs, fits, strict=True)))
    for i, fit, kept in zip(lines, fits, shares, strict=True):
        r.stock[i.id] = fit, sum((n for _, n in kept), Decimal(0))


def _to_buy(i: ProjectItem, r: _Rollup) -> float | None:
    if i.kind != "purchased":
        return None
    assigned = r.stock[i.id][1] if i.id in r.stock else 0
    return float(max(0, i.quantity - i.acquired - assigned))


def _item_out(i: ProjectItem, r: _Rollup) -> s.ItemOut:
    m = r.models.get(i.model_id) if i.model_id else None
    f = r.files.get(i.file_id) if i.file_id else None
    done = r.done.get(i.id, 0)
    queued = r.queued.get(i.id, 0)
    fit, assigned = r.stock.get(i.id, (None, None))
    unit = float(i.unit_cost) if i.unit_cost is not None else None
    return s.ItemOut(
        id=i.id,
        kind=i.kind,
        position=i.position,
        name=i.name or (m.name if m else None),
        model_id=i.model_id,
        model_slug=m.slug if m else None,
        model_name=m.name if m else None,
        file_id=i.file_id,
        file_name=f.rel_path.rsplit("/", 1)[-1] if f else None,
        plate=i.plate,
        quantity=i.quantity,
        done=done if i.kind == "part" else 0,
        queued=queued,
        outstanding=max(0, i.quantity - done - queued) if i.kind == "part" else 0,
        acquired=i.acquired,
        unit_cost=unit,
        line_cost=None if unit is None or i.kind == "part" else round(unit * i.quantity, 2),
        url=i.url,
        notes=i.notes,
        hardware_id=i.hardware_id,
        source=r.sources.get(i.source_id),
        have=fit.made_of() if fit else [],
        have_total=float(fit.total()) if fit else None,
        assigned=None if assigned is None else float(assigned),
        to_buy=_to_buy(i, r),
    )


def _progress(r: _Rollup) -> s.ProgressOut:
    parts = [i for i in r.items if i.kind == "part"]
    buy = [i for i in r.items if i.kind == "purchased"]
    pt = sum(i.quantity for i in parts)
    pd = sum(min(r.done.get(i.id, 0), i.quantity) for i in parts)
    bt = sum(i.quantity for i in buy)
    ba = sum(min(i.acquired, i.quantity) for i in buy)
    total, got = pt + bt, pd + ba
    return s.ProgressOut(
        parts_total=pt,
        parts_done=pd,
        parts_queued=sum(r.queued.get(i.id, 0) for i in parts),
        purchased_total=bt,
        purchased_acquired=ba,
        percent=round(100 * got / total) if total else 0,
    )


def _cost(r: _Rollup) -> s.CostRollup:
    """A run feeding several lines is counted once, shared by copies."""
    runs: dict[int, tuple[print_match.Run, int]] = {}  # -> the run, its copies here
    for arcs in r.arcs.values():
        for a, n in arcs:
            runs[id(a)] = (a, runs.get(id(a), (a, 0))[1] + n)
    g = sum(a.filament_g or 0 for a, _ in runs.values())
    t = sum(a.duration_s or 0 for a, _ in runs.values())
    cost = sum(a.total_cost or 0 for a, _ in runs.values())
    est = 0.0
    unpriced: list[s.UnpricedOut] = []
    for i in r.items:
        arcs = r.arcs.get(i.id, [])
        reason = None
        if i.kind == "part":
            priced = [(a, n) for a, n in arcs if a.total_cost is not None]
            if priced:
                share = sum((a.total_cost or 0) * n / runs[id(a)][1] for a, n in priced)
                avg = share / sum(n for _, n in priced)
                est += avg * max(0, i.quantity - r.done.get(i.id, 0))
            if len(priced) < len(arcs):
                reason = "no_cost"
        elif i.unit_cost is None:
            reason = "no_price"
        if reason:
            model = r.models.get(i.model_id) if i.model_id else None
            kind = "part" if i.kind == "part" else "item"
            name = i.name or (model.name if model else "")
            unpriced.append(s.UnpricedOut(kind=kind, id=i.id, name=name, reason=reason))
    buy = sum(float(i.unit_cost or 0) * i.quantity for i in r.items if i.kind == "purchased")
    return s.CostRollup(
        filament_g=round(g, 1),
        print_time_s=int(t),
        print_cost=round(cost, 2),
        purchased_cost=round(buy, 2),
        total_cost=round(round(cost, 2) + round(buy, 2), 2),
        estimated_remaining_cost=round(est, 2),
        complete=not unpriced,
        unpriced=unpriced,
    )


async def _attachments(db: AsyncSession, project_id: int) -> list[s.AttachmentOut]:
    rows = (
        (
            await db.execute(
                select(ProjectAttachment)
                .where(ProjectAttachment.project_id == project_id)
                .order_by(ProjectAttachment.id)
            )
        )
        .scalars()
        .all()
    )
    refs = await tags_svc.refs_for(db, "attachment", [a.id for a in rows])
    return [
        s.AttachmentOut(
            id=a.id,
            filename=a.filename,
            content_type=a.content_type,
            size=a.size,
            created_at=a.created_at,
            tag_refs=refs.get(a.id, []),
        )
        for a in rows
    ]


async def _summary_fields(db: AsyncSession, p: Project, r: _Rollup) -> dict:
    cover_id = p.cover_model_id
    if cover_id is None:
        cover_id = next((i.model_id for i in r.items if i.kind == "part" and i.model_id), None)
    slug = None
    if cover_id is not None:
        cm = r.models.get(cover_id) or await db.get(Model, cover_id)
        slug = cm.slug if cm else None
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "status": p.status,
        "due_date": p.due_date,
        "overdue": bool(
            p.due_date and p.status not in ("completed", "archived") and p.due_date < date.today()
        ),
        "cover_model_id": cover_id,
        "cover_model_slug": slug,
        "tags": list(p.tags or []),
        "tag_refs": (await tags_svc.refs_for(db, "project", [p.id])).get(p.id, []),
        "is_template": p.is_template,
        "completed_at": p.completed_at,
        "created_by_user_id": p.created_by_user_id,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
        "progress": _progress(r),
        "cost": _cost(r),
    }


async def to_summary(
    db: AsyncSession, p: Project, ctx: AuthContext | None = None
) -> s.ProjectSummary:
    r = await _rollup(db, p, ctx)
    return s.ProjectSummary(**await _summary_fields(db, p, r))


async def to_out(db: AsyncSession, p: Project, ctx: AuthContext | None = None) -> s.ProjectOut:
    r = await _rollup(db, p, ctx)
    await _stock(db, p, r)
    return s.ProjectOut(
        **await _summary_fields(db, p, r),
        notes=p.notes,
        items=[_item_out(i, r) for i in r.items],
        attachments=await _attachments(db, p.id),
    )


# ---------------------------------------------------------------- CRUD


async def list_projects(
    db: AsyncSession,
    *,
    status_: str | None,
    q: str | None,
    template: bool,
    tag: str | None,
    ctx: AuthContext | None = None,
    tag_ids: Sequence[int] = (),
    tag_mode: tags_svc.TagMode = "any",
) -> list[s.ProjectSummary]:
    stmt = select(Project).where(Project.is_template.is_(template))
    if status_:
        stmt = stmt.where(Project.status == status_)
    elif not template:
        pass
    if q:
        like = f"%{q.replace('%', '').replace('_', '')}%"
        stmt = stmt.where(Project.name.ilike(like) | Project.description.ilike(like))
    if tag:
        stmt = stmt.where(Project.tags.any(tag))
    if tag_ids:
        stmt = stmt.where(tags_svc.tag_filter("project", Project.id, tag_ids, tag_mode))
    stmt = stmt.order_by(Project.updated_at.desc(), Project.id.desc())
    return [await to_summary(db, p, ctx) for p in (await db.execute(stmt)).scalars().all()]


async def _check_model(db: AsyncSession, model_id: int | None) -> None:
    if model_id is not None:
        await library.get_model_by_id(db, model_id)  # 404s on missing / trashed


async def create_project(db: AsyncSession, ctx: AuthContext, payload: s.ProjectIn) -> Project:
    await _check_model(db, payload.cover_model_id)
    p = Project(
        name=payload.name.strip(),
        description=payload.description,
        status=payload.status,
        due_date=payload.due_date,
        cover_model_id=payload.cover_model_id,
        tags=s._clean_tags(payload.tags),
        notes=payload.notes,
        created_by_user_id=ctx.user.id,
        completed_at=datetime.now(UTC) if payload.status == "completed" else None,
    )
    db.add(p)
    await db.flush()
    await log(db, ctx, p, "create", f"Created project {p.name}")
    await db.commit()
    await db.refresh(p)
    return p


async def patch_project(
    db: AsyncSession, ctx: AuthContext, project_id: int, payload: s.ProjectPatch
) -> Project:
    p = await get_owned(db, ctx, project_id)
    sent = payload.model_fields_set
    changed: list[str] = []
    if "cover_model_id" in sent:
        await _check_model(db, payload.cover_model_id)
    for f in ("name", "description", "notes", "due_date", "cover_model_id"):
        if f in sent:
            v = getattr(payload, f)
            if f in ("name", "description", "notes") and v is None:
                continue
            setattr(p, f, v.strip() if f == "name" else v)
            changed.append(f)
    if "tags" in sent and payload.tags is not None:
        p.tags = s._clean_tags(payload.tags)
        changed.append("tags")
    if "status" in sent and payload.status and payload.status != p.status:
        old = p.status
        p.status = payload.status
        p.completed_at = datetime.now(UTC) if p.status == "completed" else None
        await log(
            db, ctx, p, "status", f"Status {old} -> {p.status}", {"from": old, "to": p.status}
        )
    elif changed:
        await log(db, ctx, p, "update", f"Updated {', '.join(changed)}", {"fields": changed})
    p.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(p)
    return p


def _attachment_dir(settings: Settings, project_id: int) -> Path:
    return settings.data_dir / "projects" / str(project_id)


async def delete_project(
    db: AsyncSession, settings: Settings, ctx: AuthContext, project_id: int
) -> None:
    deny_over_mcp()
    p = await get_owned(db, ctx, project_id)
    db.add(
        AuditLog(
            user_id=ctx.user.id,
            created_by_user_id=ctx.user.id,
            action="project_delete",
            payload={"project_id": p.id, "name": p.name},
        )
    )
    await db.delete(p)
    await db.commit()
    await anyio.to_thread.run_sync(
        lambda: shutil.rmtree(_attachment_dir(settings, project_id), ignore_errors=True)
    )


# ---------------------------------------------------------------- BOM


async def _next_position(db: AsyncSession, project_id: int) -> int:
    mx = (
        await db.execute(
            select(func.max(ProjectItem.position)).where(ProjectItem.project_id == project_id)
        )
    ).scalar()
    return 0 if mx is None else mx + 1


async def _validate_part(db: AsyncSession, model_id: int | None, file_id: int | None) -> None:
    if model_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "part needs model_id")
    await _check_model(db, model_id)
    if file_id is not None:
        await library.hold_live_file(db, file_id)
        row = (
            await db.execute(
                select(Revision.model_id)
                .join(File, File.revision_id == Revision.id)
                .where(File.id == file_id, Revision.deleted_at.is_(None))
            )
        ).scalar()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {file_id} not found")
        if row != model_id:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "file is not on that model")


async def _check_hardware(db: AsyncSession, hardware_id: int | None, source_id: int | None) -> None:
    """The entry exists, and the maker is one of its."""
    refused = status.HTTP_422_UNPROCESSABLE_CONTENT
    if hardware_id is not None and await db.get(HardwareItem, hardware_id) is None:
        raise HTTPException(refused, f"no hardware {hardware_id}")
    if source_id is None:
        return
    source = await db.get(HardwareSource, source_id)
    if source is None or source.hardware_id != hardware_id:
        raise HTTPException(refused, f"no maker {source_id} of this part")


async def add_item(
    db: AsyncSession, ctx: AuthContext, project_id: int, payload: s.ItemIn
) -> ProjectItem:
    p = await get_owned(db, ctx, project_id)
    if payload.kind == "part":
        await _validate_part(db, payload.model_id, payload.file_id)
    elif not (payload.name or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "purchased item needs a name")
    bought = payload.kind == "purchased"
    if bought:
        await _check_hardware(db, payload.hardware_id, payload.source_id)
    item = ProjectItem(
        hardware_id=payload.hardware_id if bought else None,
        source_id=payload.source_id if bought else None,
        project_id=p.id,
        kind=payload.kind,
        position=await _next_position(db, p.id),
        name=(payload.name or "").strip() or None,
        model_id=payload.model_id if payload.kind == "part" else None,
        file_id=payload.file_id if payload.kind == "part" else None,
        plate=payload.plate if payload.kind == "part" else None,
        quantity=payload.quantity,
        acquired=payload.acquired if payload.kind == "purchased" else 0,
        unit_cost=payload.unit_cost if payload.kind == "purchased" else None,
        url=payload.url if payload.kind == "purchased" else None,
        notes=payload.notes,
    )
    db.add(item)
    await db.flush()
    await log(
        db, ctx, p, "bom_add", f"Added BOM item {item.name or item.model_id}", {"item_id": item.id}
    )
    p.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(item)
    return item


async def add_models(
    db: AsyncSession, ctx: AuthContext, project_id: int, payload: s.AddModelsIn
) -> int:
    """Bulk "add to project": one whole-model part per model not already a
    whole-model line. Returns how many were added."""
    p = await get_owned(db, ctx, project_id)
    ids = list(dict.fromkeys(payload.model_ids))
    found = set(
        (
            await db.execute(select(Model.id).where(Model.id.in_(ids), Model.deleted_at.is_(None)))
        ).scalars()
    )
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"models not found: {missing}")
    existing = set(
        (
            await db.execute(
                select(ProjectItem.model_id).where(
                    ProjectItem.project_id == p.id,
                    ProjectItem.kind == "part",
                    ProjectItem.file_id.is_(None),
                    ProjectItem.plate.is_(None),
                )
            )
        ).scalars()
    )
    pos = await _next_position(db, p.id)
    added = []
    for mid in ids:
        if mid in existing:
            continue
        db.add(
            ProjectItem(
                project_id=p.id, kind="part", model_id=mid, quantity=payload.quantity, position=pos
            )
        )
        pos += 1
        added.append(mid)
    if added:
        await log(
            db, ctx, p, "models_add", f"Added {plural(len(added), 'model')}", {"model_ids": added}
        )
        p.updated_at = datetime.now(UTC)
    await db.commit()
    return len(added)


# ---------------------------------------------------------------- from a guide

_HAND_EDITED = ("notes", "url", "unit_cost")  # kept when changed by hand


def _guide_entries(guide: guides.Context, copies: int) -> dict[str, dict]:
    """The item each entry of a guide's lists asks for, by ``guide_ref``."""
    out = {}
    for part in guide.parts:
        out[f"part:{part.id}"] = {
            "kind": "part",
            "name": part.name,
            "file_id": part.file_id,
            "quantity": part.quantity * copies,
            "unit_cost": None,
            "url": None,
            "notes": part.print_notes,
            "hardware_id": None,
            "source_id": None,
        }
    for item in guide.items:
        name = item.name or item.id
        cost = item.unit_cost
        out[f"item:{item.id}"] = {
            "kind": "purchased",
            "name": f"{name} ({item.unit})" if item.unit else name,
            "file_id": None,
            # Lines count whole units: 0.35 m twice is 1.
            "quantity": math.ceil(Decimal(repr(item.quantity)) * copies),
            "unit_cost": None if cost is None else round(cost, 2),
            "url": item.url,
            "notes": item.notes,
            "hardware_id": item.hardware.id if item.hardware else None,
            "source_id": item.source.id if item.source else None,
        }
    return out


def _stored(item: ProjectItem, key: str):
    """A column's value in the type a guide's is written in."""
    value = getattr(item, key)
    return float(value) if isinstance(value, Decimal) else value


async def add_from_guide(
    db: AsyncSession, ctx: AuthContext, actor: Actor, project_id: int, body: s.FromGuideIn
) -> s.FromGuideOut:
    """The guide's printed and bought parts, ``copies`` times. Lines that came
    from the same model's guide before are updated, not doubled."""
    await get_owned(db, ctx, project_id)
    model, revision_id, row = await guides.open_guide(db, actor, body.revision_id)
    if guides.is_blank(row.doc):
        raise guides.no_guide(body.revision_id)
    guide = await guides._context(db, actor, model, revision_id, row.version, row.doc)
    wanted = _guide_entries(guide, body.copies)
    # Two adds of one guide wait for each other.
    project = await db.get(Project, project_id, with_for_update=True, populate_existing=True)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"project {project_id} not found")
    stmt = select(ProjectItem).where(
        ProjectItem.project_id == project_id,
        ProjectItem.guide_model_id == model.id,
        ProjectItem.guide_ref.is_not(None),
    )
    have = {i.guide_ref: i for i in await db.scalars(stmt)}
    position = await _next_position(db, project_id)
    added = updated = unchanged = 0
    for ref, values in wanted.items():
        given = {k: values[k] for k in (*_HAND_EDITED, "source_id")}
        item = have.get(ref)
        if item is None:
            db.add(
                ProjectItem(
                    project_id=project_id,
                    position=position + added,
                    model_id=model.id if values["kind"] == "part" else None,
                    guide_model_id=model.id,
                    guide_ref=ref,
                    guide_values=given,
                    **values,
                )
            )
            added += 1
            continue
        changes = {k: values[k] for k in ("name", "file_id", "quantity", "hardware_id")}
        before = item.guide_values or {}
        for key in _HAND_EDITED:
            if _stored(item, key) == before.get(key):
                changes[key] = values[key]
        # A maker chosen by hand stays, unless the guide now names another part.
        if item.source_id == before.get("source_id") or item.hardware_id != values["hardware_id"]:
            changes["source_id"] = values["source_id"]
        changes = {k: v for k, v in changes.items() if _stored(item, k) != v}
        for key, value in changes.items():
            setattr(item, key, value)
        item.guide_values = given
        updated += bool(changes)
        unchanged += not changes
    if added or updated:
        await log(
            db,
            ctx,
            project,
            "bom_guide",
            f"Added from the assembly guide of {model.name}: {added} new, {updated} updated",
            {"model_id": model.id, "revision_id": revision_id},
        )
        project.updated_at = datetime.now(UTC)
    await db.commit()
    return s.FromGuideOut(added=added, updated=updated, unchanged=unchanged)


async def _item_or_404(db: AsyncSession, project_id: int, item_id: int) -> ProjectItem:
    i = await db.get(ProjectItem, item_id)
    if i is None or i.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"item {item_id} not found")
    return i


async def patch_item(
    db: AsyncSession, ctx: AuthContext, project_id: int, item_id: int, payload: s.ItemPatch
) -> ProjectItem:
    p = await get_owned(db, ctx, project_id)
    i = await _item_or_404(db, project_id, item_id)
    sent = payload.model_fields_set
    if "file_id" in sent and i.kind == "part":
        await _validate_part(db, i.model_id, payload.file_id)
    for f in ("name", "quantity", "notes", "file_id", "plate", "acquired", "unit_cost", "url"):
        if f not in sent:
            continue
        if f in ("file_id", "plate") and i.kind != "part":
            continue
        if f in ("acquired", "unit_cost", "url") and i.kind != "purchased":
            continue
        v = getattr(payload, f)
        if f in ("quantity", "acquired") and v is None:
            continue
        setattr(i, f, v)
    if i.kind == "purchased" and sent & {"hardware_id", "source_id"}:
        hardware_id = payload.hardware_id if "hardware_id" in sent else i.hardware_id
        source_id = payload.source_id if "source_id" in sent else i.source_id
        # Another part: the maker goes unless one is named with it.
        if hardware_id != i.hardware_id and "source_id" not in sent:
            source_id = None
        await _check_hardware(db, hardware_id, source_id)
        i.hardware_id, i.source_id = hardware_id, source_id
    await log(
        db, ctx, p, "bom_update", f"Updated BOM item {i.name or i.model_id}", {"item_id": i.id}
    )
    p.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(i)
    return i


async def delete_item(db: AsyncSession, ctx: AuthContext, project_id: int, item_id: int) -> None:
    p = await get_owned(db, ctx, project_id)
    i = await _item_or_404(db, project_id, item_id)
    await log(
        db, ctx, p, "bom_remove", f"Removed BOM item {i.name or i.model_id}", {"item_id": i.id}
    )
    await db.delete(i)
    p.updated_at = datetime.now(UTC)
    await db.commit()


async def item_out(db: AsyncSession, project_id: int, item_id: int) -> s.ItemOut:
    p = await get_or_404(db, project_id)
    r = await _rollup(db, p)
    await _stock(db, p, r)
    return _item_out(next(i for i in r.items if i.id == item_id), r)


# ---------------------------------------------------------------- archives


async def list_archives(
    db: AsyncSession, project_id: int, ctx: AuthContext | None = None
) -> list[s.ProjectArchiveOut]:
    p = await get_or_404(db, project_id)
    r = await _rollup(db, p, ctx)
    mids = {i.model_id for i in r.items if i.kind == "part" and i.model_id}
    arcs = [a for a in await _completed_archives(db, p, mids, ctx) if a.latest]
    names = (
        {
            m.id: m.name
            for m in (
                await db.execute(
                    select(Model).where(Model.id.in_({a.model_id for a in arcs if a.model_id}))
                )
            ).scalars()
        }
        if arcs
        else {}
    )
    return [
        s.ProjectArchiveOut(
            id=a.id,
            model_id=a.model_id,
            model_name=names.get(a.model_id) if a.model_id else None,
            plate=a.plate,
            result=a.result,
            duration_s=a.duration_s,
            filament_g=a.filament_g,
            total_cost=a.total_cost,
            explicit=a.explicit,
            created_at=a.created_at,
        )
        for a in arcs
    ]


async def link_archives(
    db: AsyncSession, ctx: AuthContext, project_id: int, ids: list[int], *, unlink: bool
) -> tuple[int, list[int]]:
    """Returns ``(changed, skipped ids)``. Linking takes only prints the caller
    may edit (it can move them out of another project); unlinking from your own
    project takes any."""
    p = await get_owned(db, ctx, project_id)
    astmt = (
        select(PrintArchive, PrintJob)
        .join(PrintJob, PrintJob.id == PrintArchive.print_job_id)
        .where(PrintArchive.id.in_(ids))
    )
    visible = visible_jobs(ctx)
    if visible is not None:
        astmt = astmt.where(visible)
    rows = (await db.execute(astmt)).all()
    skipped = [] if unlink else [a.id for a, job in rows if not can_write(ctx, job)]
    arcs = [a for a, _ in rows if a.id not in skipped]
    n = 0
    for a in arcs:
        if unlink:
            if a.project_id == p.id:
                a.project_id = None
                n += 1
        elif a.project_id != p.id:
            a.project_id = p.id
            n += 1
    if n:
        await log(
            db,
            ctx,
            p,
            "archives_unlink" if unlink else "archives_link",
            f"{'Unlinked' if unlink else 'Linked'} {plural(n, 'archive')}",
            {"archive_ids": [a.id for a in arcs]},
        )
        p.updated_at = datetime.now(UTC)
    await db.commit()
    return n, skipped


async def timeline(
    db: AsyncSession, project_id: int, ctx: AuthContext | None = None
) -> list[s.TimelineEntry]:
    p = await get_or_404(db, project_id)
    evs = (
        (
            await db.execute(
                select(ProjectEvent)
                .where(ProjectEvent.project_id == p.id)
                .order_by(ProjectEvent.created_at.desc(), ProjectEvent.id.desc())
            )
        )
        .scalars()
        .all()
    )
    out = [
        s.TimelineEntry(
            at=e.created_at, kind=e.kind, message=e.message, user_id=e.user_id, payload=e.payload
        )
        for e in evs
    ]
    for a in await list_archives(db, p.id, ctx):
        out.append(
            s.TimelineEntry(
                at=a.created_at,
                kind="print",
                message=f"Print {a.result}: {a.model_name or 'unknown model'}",
                payload={"archive_id": a.id, "result": a.result},
            )
        )
    out.sort(key=lambda e: e.at, reverse=True)
    return out


# ---------------------------------------------------------------- attachments


def _safe_filename(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    if not base or base in (".", ".."):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid filename")
    return base[:200]


async def add_attachment(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    project_id: int,
    filename: str,
    content_type: str | None,
    body: AsyncIterator[bytes],
) -> ProjectAttachment:
    """Stream ``body`` to disk (never buffered), enforcing ``MAX_ATTACHMENT``."""
    p = await get_owned(db, ctx, project_id)
    name = _safe_filename(filename)
    stored = f"{uuid.uuid4().hex}"
    d = _attachment_dir(settings, p.id)
    await anyio.to_thread.run_sync(lambda: d.mkdir(parents=True, exist_ok=True))
    dest = d / stored
    size = 0
    fh = await anyio.to_thread.run_sync(lambda: dest.open("wb"))
    try:
        async for chunk in body:
            size += len(chunk)
            if size > MAX_ATTACHMENT:
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "attachment too large")
            await anyio.to_thread.run_sync(fh.write, chunk)
        if size == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty upload body")
    except BaseException:
        await anyio.to_thread.run_sync(fh.close)
        await anyio.to_thread.run_sync(lambda: dest.unlink(missing_ok=True))
        raise
    await anyio.to_thread.run_sync(fh.close)
    a = ProjectAttachment(
        project_id=p.id,
        filename=name,
        stored_name=stored,
        content_type=content_type,
        size=size,
        created_by_user_id=ctx.user.id,
    )
    db.add(a)
    try:
        await db.flush()
        await log(db, ctx, p, "attachment_add", f"Attached {name}", {"attachment_id": a.id})
        await db.commit()
    except BaseException:
        await anyio.to_thread.run_sync(lambda: dest.unlink(missing_ok=True))
        raise
    await db.refresh(a)
    return a


async def get_attachment(
    db: AsyncSession, settings: Settings, project_id: int, attachment_id: int
) -> tuple[ProjectAttachment, Path]:
    a = await db.get(ProjectAttachment, attachment_id)
    if a is None or a.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment not found")
    path = _attachment_dir(settings, project_id) / a.stored_name
    if not await anyio.to_thread.run_sync(path.is_file):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment file missing")
    return a, path


async def delete_attachment(
    db: AsyncSession, settings: Settings, ctx: AuthContext, project_id: int, attachment_id: int
) -> None:
    deny_over_mcp()
    p = await get_owned(db, ctx, project_id)
    a = await db.get(ProjectAttachment, attachment_id)
    if a is None or a.project_id != p.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment not found")
    apath = _attachment_dir(settings, p.id) / a.stored_name
    await anyio.to_thread.run_sync(lambda: apath.unlink(missing_ok=True))
    await log(db, ctx, p, "attachment_remove", f"Removed attachment {a.filename}")
    await db.delete(a)
    await db.commit()


# ---------------------------------------------------------------- templates


async def _copy_items(db: AsyncSession, src: Project, dst: Project) -> None:
    items = (
        (
            await db.execute(
                select(ProjectItem)
                .where(ProjectItem.project_id == src.id)
                .order_by(ProjectItem.position, ProjectItem.id)
            )
        )
        .scalars()
        .all()
    )
    for i in items:
        db.add(
            ProjectItem(
                project_id=dst.id,
                kind=i.kind,
                position=i.position,
                name=i.name,
                model_id=i.model_id,
                file_id=i.file_id,
                plate=i.plate,
                quantity=i.quantity,
                acquired=0,
                unit_cost=i.unit_cost,
                url=i.url,
                notes=i.notes,
                guide_model_id=i.guide_model_id,
                hardware_id=i.hardware_id,
                source_id=i.source_id,
                guide_ref=i.guide_ref,
                guide_values=i.guide_values,
            )
        )


async def create_template(
    db: AsyncSession, ctx: AuthContext, project_id: int, name: str
) -> Project:
    src = await get_or_404(db, project_id)
    t = Project(
        name=name.strip(),
        description=src.description,
        status="planning",
        cover_model_id=src.cover_model_id,
        tags=list(src.tags or []),
        notes=src.notes,
        is_template=True,
        created_by_user_id=ctx.user.id,
    )
    db.add(t)
    await db.flush()
    await _copy_items(db, src, t)
    await log(
        db, ctx, t, "create_template", f"Template from project {src.name}", {"source": src.id}
    )
    await db.commit()
    await db.refresh(t)
    return t


async def from_template(
    db: AsyncSession, ctx: AuthContext, template_id: int, payload: s.FromTemplateIn
) -> Project:
    t = await get_or_404(db, template_id)
    if not t.is_template:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "not a template")
    p = Project(
        name=payload.name.strip(),
        description=t.description,
        status="planning",
        due_date=payload.due_date,
        cover_model_id=t.cover_model_id,
        tags=list(t.tags or []),
        notes=t.notes,
        created_by_user_id=ctx.user.id,
    )
    db.add(p)
    await db.flush()
    await _copy_items(db, t, p)
    await log(db, ctx, p, "create", f"Created from template {t.name}", {"template": t.id})
    await db.commit()
    await db.refresh(p)
    return p


# ---------------------------------------------------------------- queue remaining


async def queue_remaining(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    project_id: int,
    payload: s.QueueRemainingIn,
) -> s.QueueRemainingOut:
    deny_over_mcp()
    p = await get_owned(db, ctx, project_id)
    r = await _rollup(db, p)
    todo = [
        (i, max(0, i.quantity - r.done.get(i.id, 0) - r.queued.get(i.id, 0)))
        for i in r.items
        if i.kind == "part" and i.model_id in r.models  # trashed models drop out
    ]
    todo = [(i, n) for i, n in todo if n > 0]
    # Whole-model lines pick the model's newest sliced file.
    rev_ids = [
        r.models[i.model_id].current_revision_id
        for i, _ in todo
        if i.file_id is None and r.models[i.model_id].current_revision_id
    ]
    newest = await library.newest_printable_files(db, settings, rev_ids)
    ai_only = await library.ai_sliced_revisions(db, rev_ids)
    enqueued: list[dict] = []
    skipped: list[dict] = []
    for i, n in todo:
        m = r.models[i.model_id]
        file_id = i.file_id
        if file_id is None and m.current_revision_id in newest:
            file_id = newest[m.current_revision_id].id
        if file_id is None:
            reason = library.ONLY_AI_MADE if m.current_revision_id in ai_only else "no sliced file"
            skipped.append({"item_id": i.id, "model": m.name, "reason": reason})
            continue
        left = n
        try:
            while left > 0:
                copies = min(left, 50)
                entry = await queue_service.enqueue_file(
                    db,
                    settings,
                    QueueEnqueueIn(
                        file_id=file_id,
                        plate=i.plate,
                        copies=copies,
                        printer_id=payload.printer_id,
                        recipe_id=payload.recipe_id,
                    ),
                    ctx,
                )
                enqueued.append({"item_id": i.id, "queue_id": entry.id, "copies": copies})
                left -= copies
        except HTTPException as e:
            skipped.append({"item_id": i.id, "model": m.name, "reason": str(e.detail)})
    if enqueued:
        if p.status == "planning":
            p.status = "active"
        await log(
            db,
            ctx,
            p,
            "queue",
            f"Queued {plural(sum(e['copies'] for e in enqueued), 'outstanding print')}",
            {"entries": [e["queue_id"] for e in enqueued]},
        )
        p.updated_at = datetime.now(UTC)
    await db.commit()
    return s.QueueRemainingOut(enqueued=enqueued, skipped=skipped)


# ---------------------------------------------------------------- export


def _made_of(item: s.ItemOut) -> str:
    """``100 ruthex; 40 maker not known, brass``."""
    parts = []
    for h in item.have:
        maker = hardware.maker(h.source) or "maker not known"
        material = f", {h.material}" if h.material else ""
        parts.append(f"{h.quantity:.10g} {maker}{material}")
    return "; ".join(parts)


def bom_csv(out: s.ProjectOut) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "kind",
            "name",
            "model",
            "file",
            "plate",
            "quantity",
            "done",
            "acquired",
            "unit_cost",
            "line_cost",
            "url",
            "notes",
            "have_in_total",
            "have_made_of",
            "assigned_here",
            "to_buy",
            "maker",
        ]
    )
    for i in out.items:
        row = [
            i.kind,
            i.name or "",
            i.model_name or "",
            i.file_name or "",
            i.plate or "",
            i.quantity,
            i.done if i.kind == "part" else "",
            i.acquired if i.kind == "purchased" else "",
            "" if i.unit_cost is None else i.unit_cost,
            "" if i.line_cost is None else i.line_cost,
            i.url or "",
            i.notes or "",
            "" if i.have_total is None else i.have_total,
            csv_safe(_made_of(i)),
            "" if i.assigned is None else i.assigned,
            "" if i.to_buy is None else i.to_buy,
            hardware.maker(i.source),
        ]
        w.writerow([csv_safe(v) if isinstance(v, str) else v for v in row])
    return buf.getvalue()


def export_json(out: s.ProjectOut) -> str:
    return json.dumps(out.model_dump(mode="json"), indent=2)
