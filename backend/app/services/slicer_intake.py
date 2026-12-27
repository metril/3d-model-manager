"""Resolve a Bambu Studio slicer upload (``POST /api/slicer/intake``, Round 8
Task 4) to a model + file, creating or attaching as needed.

Async/sync twins, house convention (mirrors ``app.services.library``'s
``create_model``/``create_imported_model_sync`` and
``finalize_upload``/``store_imported_file_sync`` pairs): ``resolve_and_attach``
runs in the API's async world, off the raw-body spool-tee ``app.api.slicer``
does exactly like ``app.api.uploads``; ``resolve_and_attach_sync`` is the T5
watcher's sync twin, given an already-staged ``StagedFile`` (mirrors
``app.tasks.importing``'s usage of ``store_imported_file_sync``). Both are
thin wrappers over the SAME pure naming logic
(``app.services.slicer_naming``) and reuse the existing finalize/store seams
rather than duplicating them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as SyncSession

from app.config import Settings
from app.models.enums import BlobFormat, BlobKind
from app.models.library import File, Model, Revision
from app.services import file_parts, library
from app.services.layout import infer_blob_kind_format
from app.services.mcp_guard import deny_over_mcp
from app.services.slicer_naming import _safe_basename, model_name_from_filename
from app.storage.base import StorageBackend

if TYPE_CHECKING:
    # Avoids a runtime import cycle, same reasoning as
    # `app.services.library`'s own TYPE_CHECKING-only import of StagedFile.
    from app.importers.download import StagedFile

# A filename that strips down to nothing at all (entirely slicing metadata,
# however unlikely) falls back to this generic name rather than creating a
# model with an empty/blank one.
FALLBACK_MODEL_NAME = "Imported model"

Action = Literal["created", "attached", "replaced", "reused"]


class UnsupportedIntake(Exception):
    """The uploaded filename's extension doesn't map to a recognized blob
    kind/format (``infer_blob_kind_format`` -> ``(OTHER, OTHER)``) -- e.g. a
    stray ``notes.txt`` handed to the intake endpoint. ``str(exc)`` is the
    (sanitized, basename-only) filename, safe to surface in a 422 detail.
    """


@dataclass(frozen=True, slots=True)
class IntakeResult:
    model_id: int
    model_name: str
    file_id: int
    blob_hash: str
    size: int
    job_id: uuid.UUID
    action: Action


async def _find_model_by_name_ci(
    db: AsyncSession, name: str, *, user_id: int | None, is_admin: bool
) -> Model | None:
    """Case-insensitive EXACT match on ``Model.name`` among the models the
    caller may edit. Their own come first, then the OLDEST matching row
    (lowest id), so a slicer re-export keeps landing on the same model.
    """
    stmt = select(Model).where(func.lower(Model.name) == name.lower(), Model.deleted_at.is_(None))
    if not is_admin:
        stmt = stmt.where(
            Model.created_by_user_id == user_id, Model.created_by_user_id.is_not(None)
        )
    own = case((Model.created_by_user_id == user_id, 0), else_=1)
    stmt = stmt.order_by(own, Model.id.asc()).limit(1)
    return (await db.execute(stmt)).scalar_one_or_none()


def _find_model_by_name_ci_sync(session: SyncSession, name: str) -> Model | None:
    stmt = (
        select(Model)
        .where(func.lower(Model.name) == name.lower(), Model.deleted_at.is_(None))
        .order_by(Model.id.asc())
        .limit(1)
    )
    return session.execute(stmt).scalar_one_or_none()


def _same_path(rel_path: str, taken: Iterable[str]) -> str | None:
    """The existing path ``rel_path`` names: itself, else a case-only twin."""
    paths = sorted(taken)
    if rel_path in paths:
        return rel_path
    return next((p for p in paths if p.casefold() == rel_path.casefold()), None)


def _resolve_names(filename: str) -> tuple[str, BlobKind, BlobFormat]:
    """Shared prep for both twins: the sanitized ORIGINAL basename (kept as
    the file's ``rel_path`` -- this is what keeps ``_plate_1``/``_plate_2``
    multi-plate exports of the SAME model distinct on disk), its inferred
    ``(kind, format)``, and the stripped model name to resolve/create
    against. Raises ``UnsupportedIntake`` up front, before anything touches
    the DB or storage, for a filename ``infer_blob_kind_format`` can't
    classify at all.
    """
    rel_path = _safe_basename(filename)
    if len(rel_path.encode()) > library.MAX_SEGMENT_BYTES or "\x00" in rel_path:
        raise UnsupportedIntake("file name is too long or has a NUL character")
    kind, format_ = infer_blob_kind_format(rel_path)
    if (kind is BlobKind.OTHER and format_ is BlobFormat.OTHER) or kind is BlobKind.DOC:
        raise UnsupportedIntake(rel_path)
    return rel_path, kind, format_


async def resolve_and_attach(
    db: AsyncSession,
    backend: StorageBackend,
    settings: Settings,
    *,
    filename: str,
    spool_token: uuid.UUID,
    spool_path: Path,
    blob_hash: str,
    size: int,
    created_by_user_id: int | None = None,
    is_admin: bool = False,
) -> IntakeResult:
    """Resolve ``filename`` to a model (matched by stripped name, or newly
    created) and finalize the ALREADY-SPOOLED upload onto its current
    revision, dispatching the same ``store_to_backend`` job
    ``PUT /api/uploads`` does. The bytes themselves are not read here --
    the caller (``app.api.slicer``) has already streamed+hashed them to
    ``spool_path``.
    """
    rel_path, kind, format_ = _resolve_names(filename)
    stripped_name = model_name_from_filename(filename) or FALLBACK_MODEL_NAME

    model = await _find_model_by_name_ci(
        db, stripped_name, user_id=created_by_user_id, is_admin=is_admin
    )
    created = model is None
    if model is None:
        # `commit=False` (M2 fix-review): defers the Model+Revision insert
        # into the SAME transaction `finalize_upload` below commits -- a
        # failure there rolls the just-created model back too, rather than
        # leaving an empty, file-less model durably orphaned.
        model = await library.create_model(
            db,
            backend,
            name=stripped_name,
            description=None,
            initial_revision_name="slicer",
            commit=False,
            created_by_user_id=created_by_user_id,
        )

    revision = await db.get(Revision, model.current_revision_id)
    assert revision is not None  # every model created above/matched here has a current revision

    existing_path = _same_path(
        rel_path,
        await db.scalars(select(File.rel_path).where(File.revision_id == revision.id)),
    )
    replace_existing = existing_path is not None
    rel_path = existing_path or rel_path
    action: Action = "created" if created else ("replaced" if replace_existing else "attached")

    file = await library.finalize_upload(
        db,
        model=model,
        revision=revision,
        rel_path=rel_path,
        blob_hash=blob_hash,
        size=size,
        kind=kind,
        format_=format_,
        replace=replace_existing,
        created_by_user_id=created_by_user_id,
    )

    from app.services import jobs as jobs_service
    from app.tasks.ingest import store_to_backend

    job = await jobs_service.create_job(
        db, id=spool_token, type="store_to_backend", subject_type="file", subject_id=file.id
    )
    try:
        store_to_backend.apply_async(
            args=[str(job.id), file.id, str(spool_path)], task_id=str(job.id)
        )
    except Exception as exc:
        await db.refresh(job)
        if job.state == jobs_service.STATE_QUEUED:
            job.state = jobs_service.STATE_FAILED
            job.error = f"dispatch failed: {exc}"
            await db.commit()
        spool_path.unlink(missing_ok=True)
        raise

    return IntakeResult(
        model_id=model.id,
        model_name=model.name,
        file_id=file.id,
        blob_hash=blob_hash,
        size=size,
        job_id=job.id,
        action=action,
    )


def resolve_and_attach_sync(
    session: SyncSession,
    backend: StorageBackend,
    settings: Settings,
    *,
    filename: str,
    staged: StagedFile,
    keep_existing: bool = False,
    target: tuple[Model, Revision] | None = None,
    folder: str = "",
) -> IntakeResult:
    """SYNC twin of ``resolve_and_attach`` for the T5 watcher, given an
    already-staged file (mirrors ``app.tasks.importing``'s use of
    ``create_imported_model_sync``/``store_imported_file_sync``).

    There is no user here, so the name match covers every model: the watch
    folder and the virtual printer are both set up by an admin.

    ``target`` (a live model and one of its revisions) skips the name match;
    ``keep_existing`` also stores a second print beside the first and reuses a file
    that already holds the same bytes. ``folder`` (a revision-relative directory the caller
    took from its own files, never from the upload) stores the file there.

    ``staged.rel_path`` is overridden with the sanitized ORIGINAL basename
    (matching the async path's ``rel_path`` choice) -- the watcher stages
    files under their on-disk name, which is exactly the export filename
    this resolves against.
    """
    rel_path, _kind, _format_ = _resolve_names(filename)
    if folder:
        rel_path = f"{folder.strip('/')}/{rel_path}"
    staged = replace(staged, rel_path=rel_path)
    stripped_name = model_name_from_filename(filename) or FALLBACK_MODEL_NAME

    model = target[0] if target else _find_model_by_name_ci_sync(session, stripped_name)
    created = model is None
    if model is None:
        # `commit=False` (M2 fix-review): defers the Model+Revision insert
        # into the SAME transaction `store_imported_file_sync` below
        # commits -- a failure there rolls the just-created model back too,
        # rather than leaving an empty, file-less model durably orphaned.
        model = library.create_imported_model_sync(
            session,
            backend,
            name=stripped_name,
            description=None,
            source_url=None,
            source_site=None,
            source_author=None,
            source_license=None,
            imported_at=None,
            tags=[],
            initial_revision_name="slicer",
            commit=False,
        )

    revision = target[1] if target else session.get(Revision, model.current_revision_id)
    assert revision is not None  # every model created above/matched here has a current revision

    if keep_existing:
        same = session.scalar(
            select(File.id).where(
                File.revision_id == revision.id, File.blob_hash == staged.blob_hash
            )
        )
        if same is not None:
            # A person sent these bytes from their slicer: no longer only AI's.
            for f in session.scalars(
                select(File).where(
                    File.revision_id == revision.id,
                    File.blob_hash == staged.blob_hash,
                    ~library.may_pick_automatically(),
                )
            ):
                f.source_meta = {k: v for k, v in f.source_meta.items() if k != library.AI_MADE}
            session.commit()
            staged.spool_path.unlink(missing_ok=True)
            return IntakeResult(
                model_id=model.id,
                model_name=model.name,
                file_id=same,
                blob_hash=staged.blob_hash,
                size=staged.size,
                job_id=staged.token,
                action="reused",
            )

    rel_path = (
        _same_path(
            rel_path,
            session.scalars(select(File.rel_path).where(File.revision_id == revision.id)),
        )
        or rel_path
    )
    staged = replace(staged, rel_path=rel_path)
    existing = session.execute(
        select(File).where(File.revision_id == revision.id, File.rel_path == rel_path)
    ).scalar_one_or_none()
    if existing is not None and keep_existing:
        # A second print of the same plate must not replace (and so delete, with its queue
        # entry) the first: store this one beside it as ``name (2).gcode.3mf``.
        taken = set(
            session.execute(select(File.rel_path).where(File.revision_id == revision.id)).scalars()
        )
        base = rel_path.rsplit("/", 1)[-1]
        head = rel_path[: len(rel_path) - len(base)]
        stem, ext = (
            (base[:-10], base[-10:])
            if base.lower().endswith(".gcode.3mf")
            else (base.rsplit(".", 1)[0], "." + base.rsplit(".", 1)[1])
            if "." in base
            else (base, "")
        )
        stem = head + stem
        n = 2
        while f"{stem} ({n}){ext}" in taken:
            n += 1
        rel_path = f"{stem} ({n}){ext}"
        staged = replace(staged, rel_path=rel_path)
        existing = None
    action: Action = "created" if created else ("replaced" if existing is not None else "attached")

    inherited: list[int] = []
    replaces_hash: str | None = None
    if existing is not None:
        deny_over_mcp()
        replaces_hash = library.replaced_hash(existing)
        inherited = file_parts.link_ids_sync(session, existing.id)
        # Pre-delete-respecting-store-guard, mirroring
        # `app.tasks.importing._store_redownload_in_place`'s pending-job
        # check: reject rather than race an in-flight `store_to_backend` job
        # for the file being replaced.
        if library.file_store_pending_sync(session, existing):
            raise RuntimeError(f"rel_path {rel_path!r} is still processing; retry once stored")
        # M3 fix-review: mirror the async twin's (`finalize_upload`) same-key
        # overwrite ordering -- delete only the ROW here (flushed, not
        # committed, so it folds into `store_imported_file_sync`'s commit
        # below), and NEVER pre-delete the old bytes. `staged.rel_path` is
        # this same `rel_path`, so the new File's `storage_path` is
        # identical to the old one; the store job dispatched below
        # naturally overwrites it in place. Pre-deleting the bytes (as
        # before) opened a data-loss window: if the store step below failed
        # after that delete committed, the old file was gone with no
        # replacement.
        session.delete(existing)
        session.flush()

    file = library.store_imported_file_sync(
        session,
        model=model,
        revision=revision,
        staged=staged,
        inherit_part_links=inherited,
        replaces_hash=replaces_hash,
    )

    return IntakeResult(
        model_id=model.id,
        model_name=model.name,
        file_id=file.id,
        blob_hash=staged.blob_hash,
        size=staged.size,
        job_id=staged.token,
        action=action,
    )
