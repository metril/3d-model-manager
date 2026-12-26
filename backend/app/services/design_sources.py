"""Design source details of a file: the CAD design it came from.

The file is opaque: never opened or parsed, any type. ``url`` is stored and
shown, never fetched.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import DesignSource, File
from app.schemas.assemblies import DesignSourceIn, DesignSourceOut
from app.services.assemblies import (
    check_new_refs,
    check_version,
    live_file,
    parse_body,
    version_targets,
)
from app.services.assembly_files import NEXT_SOURCE_VERSION
from app.services.library import OpError
from app.services.library_ops import Actor, writable_version

# Extension -> tool, for files whose record names none. One line adds a tool.
SOURCE_LABELS = {
    ".3dm": "Rhino",
    ".blend": "Blender",
    ".f3d": "Fusion",
    ".f3z": "Fusion",
    ".fcstd": "FreeCAD",
    ".iam": "Inventor",
    ".ipt": "Inventor",
    ".sc": "SolidCraft",
    ".scad": "OpenSCAD",
    ".skp": "SketchUp",
    ".sldasm": "SolidWorks",
    ".sldprt": "SolidWorks",
}


def source_label(rel_path: str, tool: str | None) -> str:
    if tool:
        return f"{tool} source"
    suffix = PurePosixPath(rel_path).suffix
    if name := SOURCE_LABELS.get(suffix.lower()):
        return f"{name} source"
    return f"{suffix.upper()} source" if suffix else "Design source"


def _out(file: File, row: DesignSource) -> DesignSourceOut:
    return DesignSourceOut(
        marked=True,
        file_id=file.id,
        path=file.rel_path,
        label=source_label(file.rel_path, row.tool),
        **{
            name: getattr(row, name)
            for name in DesignSourceOut.model_fields
            if name not in ("marked", "file_id", "path", "label")
        },
    )


async def labels_for(db: AsyncSession, revision_id: int) -> dict[str, str]:
    """``{rel_path: label}`` of a version's design sources, in one query."""
    rows = await db.execute(
        select(DesignSource.rel_path, DesignSource.tool).where(
            DesignSource.revision_id == revision_id
        )
    )
    return {path: source_label(path, tool) for path, tool in rows}


async def for_files(
    db: AsyncSession, revision_id: int, files: Sequence[File]
) -> dict[int, DesignSourceOut]:
    """The records of a version's files, by file id."""
    rows = await db.scalars(
        select(DesignSource)
        .where(DesignSource.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )
    by_path = {r.rel_path: r for r in rows}
    return {f.id: _out(f, by_path[f.rel_path]) for f in files if f.rel_path in by_path}


async def _row(db: AsyncSession, revision_id: int, rel_path: str) -> DesignSource | None:
    return await db.scalar(
        select(DesignSource)
        .where(DesignSource.revision_id == revision_id, DesignSource.rel_path == rel_path)
        .execution_options(populate_existing=True)
    )


def _no_source(file_id: int) -> OpError:
    return OpError(
        status.HTTP_404_NOT_FOUND, "no_design_source", f"file {file_id} is not a design source"
    )


async def get_design_source(
    db: AsyncSession, settings: Settings, actor: Actor, file_id: int
) -> DesignSourceOut:
    file, revision = await live_file(db, actor, file_id)
    row = await _row(db, revision.id, file.rel_path)
    if row is None:
        raise _no_source(file_id)
    return _out(file, row)


async def put_design_source(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    file_id: int,
    body: bytes | dict,
    expected_version: int,
) -> DesignSourceOut:
    """Mark or update (the whole record), or unmark with ``{"marked": false}``.
    The file itself is never touched."""
    data = parse_body(DesignSourceIn, body)
    if not data.marked and data.model_fields_set != {"marked"}:
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid", "send only marked to unmark"
        )
    _, revision = await live_file(db, actor, file_id)
    if actor.revalidate is not None:
        await actor.revalidate(db)
    await writable_version(db, actor, revision.id)
    # Again under the lock: the file may have been renamed or deleted.
    file, revision = await live_file(db, actor, file_id)
    row = await _row(db, revision.id, file.rel_path)
    check_version(row.version if row else None, expected_version)

    if not data.marked:
        if row is None:
            raise _no_source(file_id)
        await db.delete(row)
        await db.commit()
        return DesignSourceOut(marked=False, file_id=file.id, path=file.rel_path)

    stored = {(x["path"], x["part"]) for x in row.links} if row else set()
    await check_new_refs(
        await version_targets(db, revision.id),
        [
            (("links", i), x.path, x.part)
            for i, x in enumerate(data.links)
            if (x.path, x.part) not in stored
        ],
    )
    values = data.model_dump(mode="json", exclude={"marked"})
    for name in ("tool", "tool_version", "design_name", "url"):
        values[name] = values[name] or None
    values["notes"] = values["notes"] or ""
    if row is None:
        row = DesignSource(revision_id=revision.id, rel_path=file.rel_path)
        db.add(row)
    row.version = NEXT_SOURCE_VERSION
    for name, value in values.items():
        setattr(row, name, value)
    row.updated_at = func.now()
    row.updated_by_user_id = actor.user_id
    await db.flush()
    await db.refresh(row)
    out = _out(file, row)
    await db.commit()
    return out
