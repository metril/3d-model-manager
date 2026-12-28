"""Links from a sliced print to the part files on its plate (``file_parts``)."""

from __future__ import annotations

import logging
import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.models.library import File, FilePart
from app.models.processing import BlobParts
from app.pipeline import slicedmeta
from app.schemas.library import FilePartOut
from app.services import blob_parts, layout
from app.services.slicer_naming import strip_known_ext
from app.virtual_printer import print_name

log = logging.getLogger(__name__)

PLATE_PARTS_V = 1  # what ``File.plate_parts_v`` says has been read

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
            plate=r.plate,
            part_key=r.part_key,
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
    listed: dict[tuple, FilePartOut] = {}  # one line per part, over all plates
    for r in rows:
        linked = r.part_file_id if r.part_file_id in here else None
        line = listed.get((r.file_id, linked, r.name))
        if line is None:
            line = listed[r.file_id, linked, r.name] = FilePartOut(
                file_id=linked, name=r.name, count=r.count
            )
            parts.setdefault(r.file_id, []).append(line)
        else:
            line.count += r.count
        if linked is not None and r.file_id not in printed_in.setdefault(linked, []):
            printed_in[linked].append(r.file_id)
    return parts, printed_in


@dataclass(frozen=True)
class PartLink:
    name: str
    count: int
    file_id: int | None = None
    plate: int | None = None
    part_key: str | None = None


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


def _source_links(
    session: SyncSession, source: File, counts: Sequence[tuple[str, int]]
) -> list[PartLink] | None:
    """``counts`` against the file they were sliced from; None while its parts
    are still being found."""
    whole = [PartLink(name, count, source.id) for name, count in counts]
    if not blob_parts.is_multi_part_format(source.blob.format):
        return whole
    row = session.get(BlobParts, source.blob_hash)
    if row is None or row.status.value == "pending":
        return None
    found = row.parts or []
    if row.status.value == "single" or len(found) == 1:
        return whole
    keys: dict[str, list[str]] = {}
    for part in found:
        keys.setdefault(part["name"].casefold(), []).append(part["key"])
    out = []
    for name, count in counts:
        named = keys.get(name.casefold(), [])
        key = named[0] if len(named) == 1 else None
        out.append(PartLink(name, count, source.id if key else None, part_key=key))
    return out


def plate_links_sync(
    session: SyncSession, sliced: File, path: Path, source: File | None
) -> list[PartLink] | None:
    """What is on every plate of the sliced file at ``path``. Matched to the
    file it was sliced from, else by name to the revision's files. None when
    that cannot be told yet."""
    out: list[PartLink] = []
    for plate in sorted(p["index"] for p in slicedmeta.parse_gcode_3mf(path).plates):
        found = print_name.plate_objects(path, plate)
        counts = print_name.part_counts(found[0]) if found else []
        if not counts:
            continue
        if source is None:
            links, _ = plan_sync(session, sliced.revision_id, counts, [])
        else:
            links = _source_links(session, source, counts)
            if links is None:
                return None
        out += [replace(link, plate=plate) for link in links]
    return out


def mark_read_sync(session: SyncSession, file_id: int) -> None:
    session.execute(update(File).where(File.id == file_id).values(plate_parts_v=PLATE_PARTS_V))
    session.commit()


def record_sync(session: SyncSession, file_id: int, links: Sequence[PartLink]) -> None:
    """Store ``links`` for the print ``file_id`` unless it already has some, and mark
    its plates read; never raises (a failure only loses the links)."""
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
                    plate=link.plate,
                    part_key=link.part_key,
                )
                for i, link in enumerate(links)
            )
        mark_read_sync(session, file_id)
    except Exception:  # noqa: BLE001
        log.warning("could not record the parts of file %s", file_id, exc_info=True)
        session.rollback()
