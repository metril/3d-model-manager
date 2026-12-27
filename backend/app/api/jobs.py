"""Job listing + retry (SPEC "API surface", Task 6 interface decisions)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.config import Settings, get_settings
from app.db import get_db
from app.models import File, Job, Model, Revision
from app.schemas.jobs import JobOut
from app.services import jobs as jobs_service
from app.services import ownership

router = APIRouter(prefix="/jobs", tags=["jobs"])


async def _subject_owners(db: AsyncSession, jobs: Sequence[Job]) -> dict[uuid.UUID, int | None]:
    """Who owns the model each job works on, one query per kind of subject.
    Missing or ``None`` (admin only) for site-wide jobs and subjects that are gone."""
    queries = {
        "model": select(Model.id, Model.created_by_user_id),
        "revision": select(Revision.id, Model.created_by_user_id).join(
            Model, Model.id == Revision.model_id
        ),
        "file": select(File.id, Model.created_by_user_id)
        .join(Revision, Revision.id == File.revision_id)
        .join(Model, Model.id == Revision.model_id),
    }
    owners: dict[tuple[str, int], int | None] = {}
    for kind, query in queries.items():
        ids = {j.subject_id for j in jobs if j.subject_type == kind and j.subject_id is not None}
        if ids:
            rows = await db.execute(query.where(query.selected_columns[0].in_(ids)))
            owners.update({(kind, sid): owner for sid, owner in rows.all()})
    return {j.id: owners.get((j.subject_type or "", j.subject_id or 0)) for j in jobs}


async def _jobs_out(db: AsyncSession, ctx: AuthContext, jobs: Sequence[Job]) -> list[JobOut]:
    owners = await _subject_owners(db, jobs)
    out = [JobOut.from_model(job) for job in jobs]
    for item in out:
        item.can_edit = ownership.can_edit(ctx, owners[item.id], "library:write")
    return out


@router.get("", response_model=list[JobOut])
async def list_jobs(
    state: Annotated[list[str] | None, Query()] = None,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[JobOut]:
    rows = await jobs_service.list_jobs(db, state=state, limit=limit)
    return await _jobs_out(db, ctx, rows)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> JobOut:
    job = await db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return (await _jobs_out(db, ctx, [job]))[0]


@router.post(
    "/{job_id}/retry", response_model=JobOut, dependencies=[Depends(require_perm("library:write"))]
)
async def retry_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> JobOut:
    found = await db.get(Job, job_id)
    if found is not None:  # unknown id falls through to the service's 404
        owner = (await _subject_owners(db, [found]))[found.id]
        ownership.require_edit(ctx, owner, "model", "retry jobs on")
    job = await jobs_service.retry_job(db, settings, job_id)
    return (await _jobs_out(db, ctx, [job]))[0]
