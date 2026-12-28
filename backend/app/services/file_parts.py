"""Links from a sliced print to the part files on its plate (``file_parts``)."""

from __future__ import annotations

import logging
import posixpath
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import and_, delete, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.models.library import File, FilePart
from app.models.processing import BlobParts
from app.schemas.library import FilePartOut
from app.services import blob_parts, layout
from app.services.slicer_naming import strip_known_ext
from app.virtual_printer import print_name

log = logging.getLogger(__name__)

PLATE_PARTS_V = 2  # what ``File.plate_parts_v`` says has been read
MAX_TRIES = 3  # readings that did not end, before a file is given up on

_PLATE_SUFFIX = re.compile(r"_plate_\d+$", re.I)  # OrcaSlicer's, on a multi-plate project


# Before a file's content goes, the rows naming it keep what was printed.
_KEEP = text(
    """
    UPDATE file_parts AS p SET part_hash = f.blob_hash, part_print = (
        SELECT e->>'fingerprint'
        FROM blob_parts AS b, jsonb_array_elements(b.parts) AS e
        WHERE b.blob_hash = f.blob_hash AND e->>'key' = p.part_key LIMIT 1)
    FROM files AS f
    WHERE f.id = p.part_file_id AND p.part_file_id = :file AND p.part_hash IS NULL
    """
)


def keep_content_sync(session: SyncSession, part_file_id: int) -> None:
    session.execute(_KEEP, {"file": part_file_id})


def link_ids_sync(session: SyncSession, part_file_id: int) -> list[int]:
    """Ids of the links pointing at ``part_file_id`` (taken before that row is replaced)."""
    keep_content_sync(session, part_file_id)
    return list(session.scalars(select(FilePart.id).where(FilePart.part_file_id == part_file_id)))


async def link_ids(db: AsyncSession, part_file_id: int) -> list[int]:
    await db.execute(_KEEP, {"file": part_file_id})
    return list(
        (await db.scalars(select(FilePart.id).where(FilePart.part_file_id == part_file_id))).all()
    )


def repoint_stmt(ids: Sequence[int], new_file_id: int):
    return update(FilePart).where(FilePart.id.in_(list(ids))).values(part_file_id=new_file_id)


async def repoint_part_async(db: AsyncSession, old_id: int, new_id: int) -> None:
    await db.execute(_KEEP, {"file": old_id})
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
            part_hash=r.part_hash,
            part_print=r.part_print,
            object_ids=r.object_ids,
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
    part_print: str | None = None
    object_ids: list[int] | None = None


def with_ids(links: Iterable[PartLink], plate: int, ids: dict[str, list[int]]) -> list[PartLink]:
    """``links`` as those of ``plate``, each with its objects' ids."""
    return [replace(link, plate=plate, object_ids=ids.get(link.name)) for link in links]


def _folder(rel_paths: Iterable[str]) -> str | None:
    """The one directory all ``rel_paths`` share (``""`` = top), else None."""
    dirs = {posixpath.dirname(p) for p in rel_paths}
    if len(dirs) != 1:
        return None
    return dirs.pop()


@dataclass
class _Names:
    """A revision's files by the names a print may use."""

    paths: dict[int, str]
    by_session: dict[str, int]
    by_base: dict[str, list[int]]

    def links(self, parts: Sequence[tuple[str, int]]) -> list[PartLink]:
        out = []
        for name, count in parts:
            fid = self.by_session.get(name)
            if fid is None:
                cands = self.by_base.get(name.casefold(), [])
                fid = cands[0] if len(cands) == 1 else None
            out.append(PartLink(name, count, fid))
        return out


def names_sync(session: SyncSession, revision_id: int, opened: Sequence[tuple[int, str]]) -> _Names:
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
    return _Names(paths, by_session, by_base)


def plan_sync(
    session: SyncSession,
    revision_id: int,
    parts: Sequence[tuple[str, int]],
    opened: Sequence[tuple[int, str]],
    filename: str = "",
    names: _Names | None = None,
) -> tuple[list[PartLink], str]:
    """Match a print's ``parts`` (name, copies) to the revision's files and pick the folder
    to store it in. ``opened`` is the slicer session's ``(file id, name)``. A part matches
    its session name first (while that file is still in the revision), else a unique
    case-insensitive basename. The folder is that of the opened ``.3mf`` project the print
    (``filename``) is named after, else the one the matched parts share, else (nothing
    matched) the one the opened files share, else the top. Current rel_paths only."""
    names = names or names_sync(session, revision_id, opened)
    paths, by_session = names.paths, names.by_session
    links = names.links(parts)
    stem = _PLATE_SUFFIX.sub("", strip_known_ext(filename)).casefold()
    for name, fid in by_session.items():
        if name.lower().endswith(".3mf") and strip_known_ext(name).casefold() == stem:
            return links, posixpath.dirname(paths[fid])
    matched = [paths[link.file_id] for link in links if link.file_id is not None]
    folder = _folder(matched) if matched else _folder(paths[i] for i in by_session.values())
    return links, folder or ""


def _source_links(
    session: SyncSession, source: File
) -> Callable[[Sequence[tuple[str, int]]], list[PartLink]] | None:
    """Links of counts to the file they were sliced from; None while its parts
    are still being found."""

    def whole(counts: Sequence[tuple[str, int]]) -> list[PartLink]:
        return [PartLink(name, count, source.id) for name, count in counts]

    if not blob_parts.is_multi_part_format(source.blob.format):
        return whole
    row = session.get(BlobParts, source.blob_hash)
    if row is None or row.status.value == "pending":
        return None
    found = row.parts or []
    if row.status.value == "single" or len(found) == 1:
        return whole
    keys: dict[str, list[dict]] = {}
    for part in found:
        keys.setdefault(part["name"].casefold(), []).append(part)

    def each(counts: Sequence[tuple[str, int]]) -> list[PartLink]:
        out = []
        for name, count in counts:
            named = keys.get(name.casefold(), [])
            if len(named) != 1:
                out.append(PartLink(name, count))
                continue
            key, fingerprint = named[0]["key"], named[0].get("fingerprint")
            out.append(PartLink(name, count, source.id, part_key=key, part_print=fingerprint))
        return out

    return each


def plate_links_sync(
    session: SyncSession, sliced: File, path: Path, source: File | None
) -> list[PartLink] | None:
    """What is on every plate of the sliced file at ``path``. Matched to the
    file it was sliced from, else by name to the revision's files. None when
    that cannot be told yet; raises when the file cannot be read."""
    plates, _ = print_name.read_plates(path)
    counted = [
        (plate, print_name.part_counts(print_name.names(live)), print_name.object_ids(live))
        for plate, live in sorted(plates, key=lambda p: p[0])
    ]
    counted = [found for found in counted if found[1]]
    if not counted:
        return []
    if source is None:
        match = names_sync(session, sliced.revision_id, []).links
    elif (match := _source_links(session, source)) is None:
        return None
    return [x for plate, counts, ids in counted for x in with_ids(match(counts), plate, ids)]


def unread():
    """A file whose plates this reader has not tried, or not often enough."""
    again = func.coalesce(File.plate_parts_tries, 0) < MAX_TRIES
    return or_(and_(File.plate_parts_v.is_(None), again), File.plate_parts_v < PLATE_PARTS_V)


def retry(file: File) -> None:
    """``file`` is printed or scanned again: readings that never ended start over."""
    if file.plate_parts_v is None and file.plate_parts_tries:
        file.plate_parts_tries = None


def mark_read_sync(session: SyncSession, file_id: int, error: str | None = None) -> None:
    """``error``: it could not be read, and is not tried again for this reader."""
    session.execute(
        update(File)
        .where(File.id == file_id)
        .values(plate_parts_v=PLATE_PARTS_V, plate_parts_error=error, plate_parts_tries=None)
    )
    session.commit()


def forget_sync(session: SyncSession, file: File) -> None:
    """Before ``file``'s content is replaced in place."""
    keep_content_sync(session, file.id)
    session.execute(delete(FilePart).where(FilePart.file_id == file.id))
    file.plate_parts_v = file.plate_parts_error = file.plate_parts_tries = None


def store_sync(session: SyncSession, file_id: int, links: Sequence[PartLink]) -> None:
    """Store ``links`` for the print ``file_id`` unless it already has some (those
    only get their objects' ids), and mark its plates read."""
    if session.scalar(select(FilePart.id).where(FilePart.file_id == file_id).limit(1)):
        for link in links:
            if link.object_ids:
                session.execute(
                    update(FilePart)
                    .where(
                        FilePart.file_id == file_id,
                        FilePart.plate == link.plate,
                        FilePart.name == link.name,
                    )
                    .values(object_ids=link.object_ids)
                )
        mark_read_sync(session, file_id)
        return
    named = list({link.file_id for link in links if link.file_id is not None})
    hashes = dict(session.execute(select(File.id, File.blob_hash).where(File.id.in_(named))).all())
    if links:
        session.execute(
            insert(FilePart),
            [
                {
                    "file_id": file_id,
                    "part_file_id": link.file_id,
                    "name": link.name,
                    "count": link.count,
                    "position": i,
                    "plate": link.plate,
                    "part_key": link.part_key,
                    "part_hash": hashes.get(link.file_id),
                    "part_print": link.part_print,
                    "object_ids": link.object_ids,
                }
                for i, link in enumerate(links)
            ],
        )
    mark_read_sync(session, file_id)


def record_sync(session: SyncSession, file_id: int, links: Sequence[PartLink]) -> None:
    """``store_sync`` for a print being taken in: never raises (a failure only
    loses the links)."""
    if not links:
        return
    try:
        store_sync(session, file_id, links)
    except Exception:  # noqa: BLE001
        log.warning("could not record the parts of file %s", file_id, exc_info=True)
        session.rollback()
