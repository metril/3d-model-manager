"""Admin hand-over: give one person's (or ownerless) items to another."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.collections import FollowedCollection
from app.models.enums import ProfileSource
from app.models.inventory import Spool, SpoolSupplier
from app.models.kprofiles import SpoolKProfile
from app.models.library import File, Model, Note, Print, PrintBatch, PrintQueueEntry, Revision
from app.models.printing import PrintArchive, PrintJob
from app.models.projects import Project, ProjectAttachment
from app.models.slicing import PrintRecipe, SliceJob, SlicerPipeline, SlicerProfile
from app.models.system import Import

# Every personal item with an owner column; shared lists are admin-only anyway.
TYPES: dict[str, Any] = {
    "spools": Spool,
    "models": Model,
    "notes": Note,
    "projects": Project,
    "collections": FollowedCollection,
    "imports": Import,
    "prints": Print,
    "print_history": PrintJob,
    "queue": PrintQueueEntry,
    "batches": PrintBatch,
    "profiles": SlicerProfile,
    "recipes": PrintRecipe,
    "pipelines": SlicerPipeline,
    "slice_jobs": SliceJob,
}

# Rows that follow their parent when they had the same owner: (child, joins).
_LINKED: dict[str, list[tuple[Any, tuple[ColumnElement[bool], ...]]]] = {
    "spools": [
        (SpoolKProfile, (SpoolKProfile.spool_id == Spool.id,)),
        (SpoolSupplier, (SpoolSupplier.spool_id == Spool.id,)),
    ],
    "models": [
        (File, (File.revision_id == Revision.id, Revision.model_id == Model.id)),
        (Revision, (Revision.model_id == Model.id,)),
    ],
    "projects": [(ProjectAttachment, (ProjectAttachment.project_id == Project.id,))],
    "print_history": [
        (PrintArchive, (PrintArchive.print_job_id == PrintJob.id,)),
        (Print, (Print.print_job_id == PrintJob.id,)),
    ],
    "batches": [(PrintQueueEntry, (PrintQueueEntry.batch_id == PrintBatch.id,))],
}


async def assign(
    db: AsyncSession,
    kind: str,
    to_user: int,
    *,
    ids: list[int] | None = None,
    from_user: int | None = None,
    dry_run: bool = False,
) -> int:
    """Hand items of ``kind`` to ``to_user``: the listed ``ids``, else all of
    ``from_user``'s (``None`` = those without an owner). Returns how many change
    hands. The caller commits."""
    model = TYPES[kind]
    owner = model.created_by_user_id
    where: list[ColumnElement[bool]] = [or_(owner.is_(None), owner != to_user)]
    if ids is not None:
        where.append(model.id.in_(ids))
    else:
        where.append(owner == from_user if from_user is not None else owner.is_(None))
    if model is Print:
        where.append(Print.print_job_id.is_(None))  # the rest follow "print_history"
    if model is SlicerProfile:
        where.append(SlicerProfile.source != ProfileSource.SYNCED)  # shared, nobody's
    if dry_run:
        return await db.scalar(select(func.count()).select_from(model).where(*where)) or 0
    # Linked rows first: they are matched against the parent's old owner.
    for child, joins in _LINKED.get(kind, []):
        # A job's archive and log rows follow it, whoever they name.
        if model is not PrintJob:
            joins = (*joins, child.created_by_user_id.is_not_distinct_from(owner))
        await db.execute(
            update(child)
            .where(*joins, *where)
            .values(created_by_user_id=to_user)
            .execution_options(synchronize_session=False)
        )
    result = await db.execute(
        update(model)
        .where(*where)
        .values(created_by_user_id=to_user)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount
