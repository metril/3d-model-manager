"""Renaming, moving and copying files and choosing a cover, for API keys. Only
a person's own models; nothing is replaced or deleted. The storage itself is
touched by the workers only, which never overwrite a file they did not put
there."""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Sequence

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models import File, Job, Model, Revision
from app.models.enums import BlobKind
from app.services import jobs as jobs_service
from app.services import layout, library, library_ops
from app.services.library_ops import Actor, OpError
from app.services.storage_backends import resolve_default_backend

MAX_MOVES = 50
COPY_JOB = "copy_file"


def _nfc(path: str) -> str:
    return unicodedata.normalize("NFC", path)


def _processing(file: File) -> None:
    if file.verified_at is None:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "processing",
            f"{file.rel_path!r} is waiting to be stored: try again once get_version shows it ready",
        )


def _refuse_path(path: str) -> None:
    if error := library.new_path_error(path):
        raise OpError(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_path", error)


async def move_files(db: AsyncSession, actor: Actor, moves: Sequence[tuple[int, str]]) -> Job:
    library_ops.require_write(actor)
    if not 1 <= len(moves) <= MAX_MOVES:
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid", f"give 1 to {MAX_MOVES} moves"
        )

    def authorize(model: Model) -> None:
        if model.deleted_at is not None:
            raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "the model is in the trash")
        actor.model_id = model.id
        if not actor.can_edit(model):
            raise OpError(
                status.HTTP_403_FORBIDDEN, "not_owner", "you can only move your own models' files"
            )

    model, planned = await library.plan_file_moves(db, list(moves), authorize=authorize)
    rows = (
        await db.execute(select(File).where(File.revision_id == model.current_revision_id))
    ).scalars()
    files = {f.id: f for f in rows}
    # Stricter than the web: not even onto the file's own name in another case.
    others = [_nfc(f.rel_path) for f in files.values()]
    for file_id, path in planned:
        _refuse_path(path)
        _processing(files[file_id])
        if (clash := library.move_target_clash(_nfc(path), others)) is not None:
            raise OpError(
                status.HTTP_409_CONFLICT,
                "path_exists",
                f"{path!r} collides with {clash!r}: choose a name no file has, in any case",
            )
        others.append(_nfc(path))
    return await library.dispatch_file_moves(db, model.id, planned)


async def copy_file(db: AsyncSession, actor: Actor, file_id: int, path: str) -> tuple[Job, Model]:
    """Queue a copy of a file of one of the person's models to a free path of
    that model's current version."""
    library_ops.require_write(actor)
    file = await library.get_live_file(db, file_id) if 0 < file_id < 2**63 else None
    if file is None or layout.is_snapshot_path(file.rel_path):
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", f"file {file_id} not found")
    revision = await library.get_revision_or_404(db, file.revision_id)
    model = await library_ops._owned_model(db, actor, revision.model_id, lock=False)
    _processing(file)
    if model.current_revision_id is None:
        raise OpError(status.HTTP_409_CONFLICT, "not_current", "the model has no current version")
    await library.check_new_path(db, model.current_revision_id, path)

    from app.tasks.relocate import copy_model_file

    job = await jobs_service.create_job(
        db, id=uuid.uuid4(), type=COPY_JOB, subject_type="model", subject_id=model.id
    )
    try:
        copy_model_file.apply_async(
            args=[str(job.id), file.id, model.current_revision_id, path, actor.user_id],
            task_id=str(job.id),
        )
    except Exception as exc:
        job.state = jobs_service.STATE_FAILED
        job.error = "failed to enqueue the copy"
        await db.commit()
        raise OpError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable", "could not queue the copy; retry"
        ) from exc
    return job, model


async def set_cover(
    db: AsyncSession, settings: Settings, actor: Actor, model_id: int, file_id: int
) -> None:
    """Point the model's cover at an image it already holds."""
    backend, _ = await resolve_default_backend(db, settings)
    model = await library_ops._owned_model(db, actor, model_id, lock=True)
    file = (
        (
            await db.execute(
                select(File)
                .join(Revision, File.revision_id == Revision.id)
                .where(File.id == file_id, Revision.model_id == model.id)
                .options(selectinload(File.blob))
            )
        ).scalar_one_or_none()
        if 0 < file_id < 2**63
        else None
    )
    if file is None:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "not_found", f"model {model_id} has no file {file_id}"
        )
    if file.blob.kind != BlobKind.IMAGE:
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "not_an_image", "choose an image of this model"
        )
    _processing(file)
    old = model.cover_blob_hash
    if old is not None and old != file.blob_hash:
        kept = await db.scalar(select(File.id).where(File.blob_hash == old).limit(1))
        if kept is None:
            # Unreferenced, the old picture would be swept away.
            raise OpError(
                status.HTTP_409_CONFLICT,
                "cover_not_a_file",
                "the current cover exists only as the cover and would be lost: "
                "change it in the app",
            )
    await library.patch_model(db, backend, model, {"cover_blob_hash": file.blob_hash})
