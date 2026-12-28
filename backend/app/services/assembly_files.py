"""What file operations do to assemblies, guides and design sources.

Plain SQL statements, usable from sync and async sessions, so that
``services.library`` and the workers can run them in their own transaction.
The caller holds the model row lock.
"""

from __future__ import annotations

from sqlalchemy import Executable, delete, func, insert, literal, select, update
from sqlalchemy.orm import Session

from app.models import (
    DesignSource,
    GuideComment,
    GuideStep,
    GuideUse,
    RevisionAssembly,
    RevisionGuide,
)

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
    """Copy the tables to a new version; ``version`` starts again at 1."""
    out = []
    versioned = (
        (RevisionAssembly, ("doc", "layout_hash", "updated_by_user_id")),
        (RevisionGuide, ("doc", "size", "places_layout", "updated_by_user_id")),
        (DesignSource, _SOURCE_COPY),
        (GuideStep, ("step_id", "section_id", "position", "content", "summary", "motion", "size")),
    )
    for table, columns in versioned:
        values = [getattr(table, c) for c in columns]
        if table is RevisionGuide:  # deleted steps of the old version are not this one's
            values[0] = RevisionGuide.doc.op("-")("removed")
        rows = select(literal(new_revision_id), literal(1), *values).where(
            table.revision_id == old_revision_id
        )
        out.append(insert(table).from_select(["revision_id", "version", *columns], rows))
    columns = ("step_id", "kind", "ref", "quantity", "action_id", "seq")
    rows = select(literal(new_revision_id), *(getattr(GuideUse, c) for c in columns)).where(
        GuideUse.revision_id == old_revision_id
    )
    out.append(insert(GuideUse).from_select(["revision_id", *columns], rows))
    columns = ("step_id", "body", "created_by_user_id", "created_at")
    rows = (
        select(literal(new_revision_id), *(getattr(GuideComment, c) for c in columns))
        .where(GuideComment.revision_id == old_revision_id, GuideComment.resolved_at.is_(None))
        .order_by(GuideComment.id)  # newest stays newest
    )
    out.append(insert(GuideComment).from_select(["revision_id", *columns], rows))
    return out


def forget_file(revision_id: int, rel_path: str) -> Executable:
    """A file deleted in the app loses its design source. Assembly components
    and guides keep the reference and report it
    ``missing``."""
    return delete(DesignSource).where(
        DesignSource.revision_id == revision_id, DesignSource.rel_path == rel_path
    )


def _rename_in_guide(s: Session, revision_id: int, old: str, new: str) -> None:
    """Part refs in the head, and photo paths in the steps that show them."""
    guide = s.scalar(
        select(RevisionGuide)
        .where(RevisionGuide.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )
    if guide is None:
        return

    def move(ref: dict) -> dict:
        return {**ref, "path": new} if ref["path"] == old else ref

    parts = [{**p, "ref": move(p["ref"])} for p in guide.doc["parts"]]
    shown = select(GuideUse.step_id).where(
        GuideUse.revision_id == revision_id, GuideUse.kind == "photo", GuideUse.ref == old
    )
    steps = s.execute(
        select(GuideStep.step_id, GuideStep.content, GuideStep.summary).where(
            GuideStep.revision_id == revision_id, GuideStep.step_id.in_(shown)
        )
    ).all()
    if parts == guide.doc["parts"] and not steps:
        return
    for step_id, content, summary in steps:
        content = {**content, "photos": [move(p) for p in content["photos"]]}
        summary = {**summary, "photos": [p["path"] for p in content["photos"]]}
        s.execute(
            update(GuideStep)
            .where(GuideStep.revision_id == revision_id, GuideStep.step_id == step_id)
            .values(content=content, summary=summary, version=guide.version + 1)
        )
    s.execute(
        update(GuideUse)
        .where(GuideUse.revision_id == revision_id, GuideUse.kind == "photo", GuideUse.ref == old)
        .values(ref=new)
    )
    guide.doc = {**guide.doc, "parts": parts}
    guide.version += 1
    guide.updated_at = func.now()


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

    _rename_in_guide(s, revision_id, old, new)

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
