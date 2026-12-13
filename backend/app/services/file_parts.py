"""Links from a sliced print to the part files on its plate (``file_parts``)."""

from __future__ import annotations

import logging
import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.models.library import File, FilePart
from app.schemas.library import FilePartOut
from app.services import layout
from app.services.slicer_naming import strip_known_ext

log = logging.getLogger(__name__)

_PLATE_SUFFIX = re.compile(r"_plate_\d+$", re.I)  # OrcaSlicer's, on a multi-plate project


def link_ids_sync(session: SyncSession, part_file_id: int) -> list[int]:
    """Ids of the links pointing at ``part_file_id`` (taken before that row is replaced)."""
    return list(session.scalars(select(FilePart.id).where(FilePart.part_file_id == part_file_id)))


async def link_ids(db: AsyncSession, part_file_id: int) -> list[int]:
    return list(
        (await db.scalars(select(FilePart.id).where(FilePart.part_file_id == part_file_id))).all()
    )


def repoint_stmt(ids: Sequence[int], new_file_id: int):
    return update(FilePart).where(FilePart.id.in_(list(ids))).values(part_file_id=new_file_id)


async def repoint_part_async(db: AsyncSession, old_id: int, new_id: int) -> None:
    await db.execute(
        update(FilePart).where(FilePart.part_file_id == old_id).values(part_file_id=new_id)
    )


def copy_rows(rows: Iterable[FilePart], mapping: dict[int, int]) -> list[FilePart]:
    """Copies of ``rows`` for a copied revision; ``mapping`` is old file id -> new file id."""
    return [
        FilePart(
            file_id=mapping[r.file_id],
            part_file_id=mapping.get(r.part_file_id) if r.part_file_id is not None else None,
            name=r.name,
            count=r.count,
            position=r.position,
        )
        for r in rows
        if r.file_id in mapping
    ]


async def for_files(
    db: AsyncSession, file_ids: Sequence[int]
) -> tuple[dict[int, list[FilePartOut]], dict[int, list[int]]]:
    """``(parts by print id, printed-in print ids by part id)`` for the files of ONE
    revision, in one query. A link to a file outside ``file_ids`` stays a name only."""
    if not file_ids:
        return {}, {}
    rows = (
        await db.scalars(
            select(FilePart).where(FilePart.file_id.in_(file_ids)).order_by(FilePart.position)
        )
    ).all()
    here = set(file_ids)
    parts: dict[int, list[FilePartOut]] = {}
    printed_in: dict[int, list[int]] = {}
    for r in rows:
        linked = r.part_file_id if r.part_file_id in here else None
        parts.setdefault(r.file_id, []).append(
            FilePartOut(file_id=linked, name=r.name, count=r.count)
        )
        if linked is not None and r.file_id not in printed_in.setdefault(linked, []):
            printed_in[linked].append(r.file_id)
    return parts, printed_in


@dataclass(frozen=True)
class PartLink:
    name: str
    count: int
    file_id: int | None = None


def _folder(rel_paths: Iterable[str]) -> str | None:
    """The one directory all ``rel_paths`` share (``""`` = top), else None."""
    dirs = {posixpath.dirname(p) for p in rel_paths}
    if len(dirs) != 1:
        return None
    return dirs.pop()


def plan_sync(
    session: SyncSession,
    revision_id: int,
    parts: Sequence[tuple[str, int]],
    opened: Sequence[tuple[int, str]],
    filename: str = "",
) -> tuple[list[PartLink], str]:
    """Match a print's ``parts`` (name, copies) to the revision's files and pick the folder
    to store it in. ``opened`` is the slicer session's ``(file id, name)``. A part matches
    its session name first (while that file is still in the revision), else a unique
    case-insensitive basename. The folder is that of the opened ``.3mf`` project the print
    (``filename``) is named after, else the one the matched parts share, else (nothing
    matched) the one the opened files share, else the top. Current rel_paths only."""
    rows = session.execute(
        select(File.id, File.rel_path).where(File.revision_id == revision_id)
    ).all()
    paths = {i: p for i, p in rows if not layout.is_snapshot_path(p)}
    by_session: dict[str, int] = {}
    for fid, name in opened:
        if fid in paths:
            by_session.setdefault(name, fid)
    by_base: dict[str, list[int]] = {}
    for fid, p in paths.items():
        by_base.setdefault(posixpath.basename(p).casefold(), []).append(fid)
    links: list[PartLink] = []
    for name, count in parts:
        fid = by_session.get(name)
        if fid is None:
            cands = by_base.get(name.casefold(), [])
            fid = cands[0] if len(cands) == 1 else None
        links.append(PartLink(name, count, fid))
    stem = _PLATE_SUFFIX.sub("", strip_known_ext(filename)).casefold()
    for name, fid in by_session.items():
        if name.lower().endswith(".3mf") and strip_known_ext(name).casefold() == stem:
            return links, posixpath.dirname(paths[fid])
    matched = [paths[link.file_id] for link in links if link.file_id is not None]
    folder = _folder(matched) if matched else _folder(paths[i] for i in by_session.values())
    return links, folder or ""


def record_sync(session: SyncSession, file_id: int, links: Sequence[PartLink]) -> None:
    """Store ``links`` for the print ``file_id`` unless it already has some; never raises
    (a failure only loses the links)."""
    if not links:
        return
    try:
        with session.begin_nested():
            if session.scalar(select(FilePart.id).where(FilePart.file_id == file_id).limit(1)):
                return
            session.add_all(
                FilePart(
                    file_id=file_id,
                    part_file_id=link.file_id,
                    name=link.name,
                    count=link.count,
                    position=i,
                )
                for i, link in enumerate(links)
            )
        session.commit()
    except Exception:  # noqa: BLE001
        log.warning("could not record the parts of file %s", file_id, exc_info=True)
        session.rollback()
