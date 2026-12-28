"""What file operations do to assemblies, guides and design sources.

Plain SQL statements, usable from sync and async sessions, so that
``services.library`` and the workers can run them in their own transaction.
The caller holds the model row lock.
"""

from __future__ import annotations

from sqlalchemy import Executable, delete, func, insert, literal, select
from sqlalchemy.orm import Session

from app.models import DesignSource, RevisionAssembly, RevisionGuide

_SOURCE_COPY = (
    "rel_path",
    "tool",
    "tool_version",
    "design_name",
    "units",
    "url",
    "notes",
    "parameters",
    "extra",
    "links",
    "updated_at",
    "updated_by_user_id",
)

# A design source's version is drawn from the id sequence on every change, so
# unmarking and marking again never brings an old ETag back to life.
NEXT_SOURCE_VERSION = func.nextval(func.pg_get_serial_sequence("design_sources", "id"))


def copy_statements(old_revision_id: int, new_revision_id: int) -> list[Executable]:
    """Copy all three tables to a new version; ``version`` starts again at 1."""
    out = []
    for table, columns in (
        (RevisionAssembly, ("doc", "updated_by_user_id")),
        (RevisionGuide, ("doc", "updated_by_user_id")),
        (DesignSource, _SOURCE_COPY),
    ):
        rows = select(
            literal(new_revision_id), literal(1), *(getattr(table, c) for c in columns)
        ).where(table.revision_id == old_revision_id)
        out.append(insert(table).from_select(["revision_id", "version", *columns], rows))
    return out


def forget_file(revision_id: int, rel_path: str) -> Executable:
    """A file deleted in the app loses its design source. Assembly components
    and guides keep the reference and report it
    ``missing``."""
    return delete(DesignSource).where(
        DesignSource.revision_id == revision_id, DesignSource.rel_path == rel_path
    )


def _moved_in_guide(doc: dict, old: str, new: str) -> dict:
    """Part refs and photo paths."""

    def move(ref: dict) -> dict:
        return {**ref, "path": new} if ref["path"] == old else ref

    return {
        **doc,
        "parts": [{**p, "ref": move(p["ref"])} for p in doc["parts"]],
        "sections": [
            {
                **section,
                "steps": [
                    {**step, "photos": [move(x) for x in step["photos"]]}
                    for step in section["steps"]
                ],
            }
            for section in doc["sections"]
        ],
    }


def rename_file(s: Session, revision_id: int, old: str, new: str) -> None:
    """Carry every reference from ``old`` to ``new`` within one version."""
    if old == new:
        return
    assembly = s.scalar(
        select(RevisionAssembly)
        .where(RevisionAssembly.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )
    if assembly is not None:
        components = [
            {**c, "ref": {**c["ref"], "path": new}} if c["ref"]["path"] == old else c
            for c in assembly.doc["components"]
        ]
        if components != assembly.doc["components"]:
            assembly.doc = {**assembly.doc, "components": components}
            assembly.version += 1
            assembly.updated_at = func.now()

    guide = s.scalar(
        select(RevisionGuide)
        .where(RevisionGuide.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )
    if guide is not None:
        doc = _moved_in_guide(guide.doc, old, new)
        if doc != guide.doc:
            guide.doc = doc
            guide.version += 1
            guide.updated_at = func.now()

    sources = list(
        s.scalars(
            select(DesignSource)
            .where(DesignSource.revision_id == revision_id)
            .execution_options(populate_existing=True)
        )
    )
    if any(row.rel_path == old for row in sources):
        # A record left behind by a file that vanished from ``new``.
        for row in [r for r in sources if r.rel_path == new]:
            sources.remove(row)
            s.delete(row)
        s.flush()
    for row in sources:
        links = [{**x, "path": new} if x["path"] == old else x for x in row.links]
        if links == row.links and row.rel_path != old:
            continue
        row.links = links
        if row.rel_path == old:
            row.rel_path = new
        row.version = NEXT_SOURCE_VERSION
        row.updated_at = func.now()
