"""Job listing + retry (SPEC "API surface", Task 6 interface decisions)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.config import Settings, get_settings
from app.db import get_db
from app.models import File, Job, Model, Revision
from app.schemas.jobs import JobOut
from app.services import jobs as jobs_service
from app.services import ownership

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=list[JobOut])
async def list_jobs(
    state: Annotated[list[str] | None, Query()] = None,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[JobOut]:
    rows = await jobs_service.list_jobs(db, state=state, limit=limit)
    return [JobOut.from_model(job) for job in rows]


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobOut:
    job = await db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return JobOut.from_model(job)


async def _subject_owner(db: AsyncSession, job: Job) -> int | None:
    """Who owns the model a job works on; ``None`` (admin only) for site-wide
    jobs and subjects that are gone."""
    model_id = job.subject_id if job.subject_type == "model" else None
    revision_id = job.subject_id if job.subject_type == "revision" else None
    if job.subject_type == "file" and job.subject_id is not None:
        file = await db.get(File, job.subject_id)
        revision_id = file.revision_id if file is not None else None
    if revision_id is not None:
        revision = await db.get(Revision, revision_id)
        model_id = revision.model_id if revision is not None else None
    model = await db.get(Model, model_id) if model_id is not None else None
    return model.created_by_user_id if model is not None else None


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
        ownership.require_edit(ctx, await _subject_owner(db, found), "model", "retry jobs on")
    job = await jobs_service.retry_job(db, settings, job_id)
    return JobOut.from_model(job)
