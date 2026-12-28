"""Which runs made which files, and what was on the plate: shared by project
progress and guide builds."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import BigInteger, ColumnElement, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, visible_jobs
from app.models.enums import ArchiveResult, PrintResult
from app.models.library import File, FilePart, Print, PrintQueueEntry
from app.models.printing import PrintArchive, PrintJob


@dataclass
class Run:
    id: int
    model_id: int | None
    plate: int | None
    duration_s: int | None
    filament_g: float | None
    total_cost: float | None
    explicit: bool
    result: str
    created_at: datetime | None  # when it ran
    print_job_id: int  # this run's job
    latest: bool  # the run the archive row itself describes
    file_ids: frozenset[int] = frozenset()  # the file sent and the one it was sliced from
    printed: tuple[int, ...] = ()  # ``file_ids``, the file sent first
    by_user_id: int | None = None  # who started the job
    skipped: frozenset[int] = frozenset()  # objects skipped during it


@dataclass(frozen=True)
class OnPlate:
    """One ``file_parts`` row of a sliced file."""

    part_file_id: int
    part_key: str | None
    plate: int | None  # None: any plate
    count: int
    part_hash: str | None = None  # its content when printed; None: what it holds now
    part_print: str | None = None
    object_ids: frozenset[int] = frozenset()  # as a skip names the copies


async def plate_rows(db: AsyncSession, file_ids: Iterable[int]) -> dict[int, list[OnPlate]]:
    """The recorded parts of each of ``file_ids``; one that matched no file has
    ``part_file_id`` 0."""
    ids = list(set(file_ids))
    out: dict[int, list[OnPlate]] = {}
    if not ids:
        return out
    stmt = select(
        FilePart.file_id,
        FilePart.part_file_id,
        FilePart.part_key,
        FilePart.plate,
        FilePart.count,
        FilePart.part_hash,
        FilePart.part_print,
        FilePart.object_ids,
    ).where(FilePart.file_id == func.any(literal(ids, ARRAY(BigInteger))))
    for fid, part_file_id, *rest, ids in await db.execute(stmt):
        out.setdefault(fid, []).append(OnPlate(part_file_id or 0, *rest, frozenset(ids or ())))
    return out


def parts_on(
    rows: dict[int, list[OnPlate]],
    files: Sequence[int],
    plate: int | None,
    skipped: frozenset[int] = frozenset(),
) -> dict[tuple[int, str | None, str | None, str | None], int]:
    """``(part file, part key, content, fingerprint) -> copies`` on ``plate`` of the
    first of
    ``files`` that has it recorded; empty when none has. Objects in ``skipped`` are
    left out, so a part's copies may come to 0."""
    for fid in files:
        found = [r for r in rows.get(fid, ()) if r.plate is None or r.plate == (plate or 1)]
        if found:
            out: dict[tuple[int, str | None, str | None, str | None], int] = {}
            for r in found:
                if r.part_file_id:
                    key = (r.part_file_id, r.part_key, r.part_hash, r.part_print)
                    out[key] = out.get(key, 0) + max(0, r.count - len(skipped & r.object_ids))
            return out
    return {}


def spread[T](rooms: Sequence[tuple[T, int]], count: int) -> list[tuple[T, int]]:
    """``count`` over lines in order, each up to its room; what is left over
    goes to the first."""
    take = []
    left = count
    for _, room in rooms:
        n = min(max(0, room), left)
        take.append(n)
        left -= n
    if take:
        take[0] += left
    return [(line, n) for (line, _), n in zip(rooms, take, strict=True) if n]


async def file_families(db: AsyncSession, ids: set[int]) -> dict[int, frozenset[int]]:
    """Each file id with the id it was sliced from, if any."""
    if not ids:
        return {}
    rows = await db.execute(select(File.id, File.source_meta).where(File.id.in_(ids)))
    out = {}
    for fid, meta in rows:
        src = ((meta or {}).get("sliced_from") or {}).get("file_id")
        out[fid] = frozenset({fid, src} - {None})
    return out


def _among(column, values: Iterable[int | None]) -> ColumnElement[bool]:
    return column == func.any(literal([v for v in values if v is not None], ARRAY(BigInteger)))


async def runs(
    db: AsyncSession,
    scope: ColumnElement[bool],
    ctx: AuthContext | None = None,
    when: Callable[[PrintArchive, datetime | None], bool] | None = None,
) -> list[Run]:
    """One row per run (a reprint folded into an earlier archive is its own run),
    newest first; an archive with no logged run counts once. ``scope`` is about
    ``print_archives`` alone.

    Ids first, one table at a time: a join of archives to their runs has an OR
    in it, which compares every run with every archive while the planner has no
    statistics (after an import or a restore)."""
    archives = list(await db.scalars(select(PrintArchive).where(scope)))
    logged: dict[int, list[Print]] = {}
    if archives:
        for run in await db.scalars(
            select(Print).where(_among(Print.archive_id, [a.id for a in archives]))
        ):
            logged.setdefault(run.archive_id, []).append(run)
    by_job: dict[int, Print] = {}
    if job_ids := [a.print_job_id for a in archives if a.print_job_id is not None]:
        found = await db.scalars(
            select(Print).where(_among(Print.print_job_id, job_ids), Print.archive_id.is_(None))
        )
        by_job = {run.print_job_id: run for run in found}
    pairs = []  # (archive, run or None, its job, when it ran)
    for a in archives:
        mine = list(logged.get(a.id, ()))
        if a.print_job_id in by_job:
            mine.append(by_job[a.print_job_id])
        for run in mine or [None]:
            job_id = a.print_job_id
            if run is not None and run.print_job_id is not None:
                job_id = run.print_job_id
            # The later of when the run printed and, for the archive's own run,
            # when it was archived.
            times = [run.printed_at] if run is not None else []
            if job_id is not None and job_id == a.print_job_id:
                times.append(a.created_at)
            pairs.append((a, run, job_id, max(times, default=None)))
    stmt = select(
        PrintJob.id, PrintJob.file_id, PrintJob.created_by_user_id, PrintJob.skipped_objects
    ).where(_among(PrintJob.id, {p[2] for p in pairs}))
    visible = visible_jobs(ctx) if ctx is not None else None
    if visible is not None:
        stmt = stmt.where(visible)
    jobs = {j.id: j for j in await db.execute(stmt)} if pairs else {}
    if visible is not None:
        pairs = [p for p in pairs if p[2] in jobs]
    if when is not None:
        pairs = [p for p in pairs if when(p[0], p[3])]
    oldest = datetime.min.replace(tzinfo=UTC)
    pairs.sort(
        key=lambda p: (
            p[3] is None,
            p[3] or oldest,
            p[0].id,
            p[1] is None,
            p[1].id if p[1] is not None else 0,
        ),
        reverse=True,
    )
    queued_from: dict[int, set[int]] = {}
    if jobs:
        for job_id, file_id, sliced_id in await db.execute(
            select(
                PrintQueueEntry.print_job_id,
                PrintQueueEntry.file_id,
                PrintQueueEntry.sliced_file_id,
            ).where(_among(PrintQueueEntry.print_job_id, jobs))
        ):
            queued_from.setdefault(job_id, set()).update({file_id, sliced_id} - {None})
    families = await file_families(db, {j.file_id for j in jobs.values() if j.file_id is not None})
    out = []
    for a, run, job_id, ran_at in pairs:
        job = jobs.get(job_id)
        file_id = job.file_id if job else None
        latest = job_id == a.print_job_id
        if latest:
            result = str(a.result_override or a.result)
        else:
            ok = run is not None and run.result == PrintResult.SUCCESS
            result = (ArchiveResult.COMPLETED if ok else ArchiveResult.FAILED).value
        duration = a.duration_s
        if not latest:
            duration = run.duration_min * 60 if run and run.duration_min is not None else None
        files = families.get(file_id, frozenset()) | queued_from.get(job_id, set())
        out.append(
            Run(
                a.id,
                a.model_id,
                a.plate,
                duration,
                run.filament_g if run else None,
                run.total_cost if run else None,
                a.project_id is not None,
                result,
                ran_at,
                job_id,
                latest,
                files,
                tuple(sorted(files, key=lambda f: (f != file_id, f))),
                job.created_by_user_id if job else None,
                frozenset(job.skipped_objects or ()) if job else frozenset(),
            )
        )
    return out
