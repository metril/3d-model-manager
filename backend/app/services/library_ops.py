"""Models, versions, uploads and reads for API keys (REST now, MCP later).

Every rule lives here: each function takes an ``Actor``, does its own
ownership check and raises ``OpError``. Callers hold no rules.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import anyio
from fastapi import HTTPException, Request, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models import (
    ApiToken,
    Blob,
    BlobParts,
    Category,
    File,
    Job,
    Model,
    OAuthGrant,
    PrintBatch,
    PrintQueueEntry,
    Revision,
    Setting,
    SliceJob,
    Tag,
    User,
)
from app.models.enums import BlobFormat, DerivativeKind, DerivativeStatus, QueueState
from app.models.library import model_tags
from app.schemas.ext_library import (
    ConversionOut,
    LibraryFileOut,
    LibraryModelCreate,
    LibraryModelDetail,
    LibraryModelPage,
    LibraryModelPatch,
    LibraryModelSummary,
    LibraryUploadOut,
    NamedOut,
    VersionCreate,
    VersionCreated,
    VersionDetail,
    VersionOut,
)
from app.schemas.library import ModelCategoryOut
from app.schemas.uploads import DuplicateUploadOut
from app.services import blob_parts, layout, library
from app.services import jobs as jobs_service
from app.services import tags as tags_svc
from app.services.library import OpError
from app.services.oauth import resource_current
from app.services.permissions import load_grants
from app.services.server_config import SETTINGS_KEY, config_from_row
from app.services.storage_backends import resolve_default_backend
from app.storage.errors import StorageNotConnected

if TYPE_CHECKING:
    from fastapi.responses import StreamingResponse

    from app.api.deps import AuthContext
    from app.services.key_auth import KeyAuth

_DIRS = re.compile(r"/(?:[^'\"\n:]*/)+")

__all__ = ["Actor", "OpError", "key_actor", "readable_version", "session_actor", "writable_version"]


@dataclass
class Actor:
    user_id: int
    can_edit: Callable[[Model], bool]
    # False when the user no longer holds ``library:write``.
    can_write: bool = True
    # The model last acted on, for the audit log.
    model_id: int | None = None
    # Re-checks the caller's right to write after a long wait.
    revalidate: Callable[[AsyncSession], Awaitable[None]] | None = None
    # What the person may see of printers and jobs.
    view: AuthContext | None = None


def key_actor(auth: KeyAuth) -> Actor:
    """A key needs the ``library`` scope, and edits only its owner's own
    models: no admin bypass, and a model without a creator is nobody's."""
    if "library" not in (auth.key.scopes or []):
        raise OpError(status.HTTP_403_FORBIDDEN, "missing_scope", "missing scope: library")
    user_id, kind, key_id = auth.ctx.user.id, auth.kind, auth.key.id
    # What must be unchanged: a key's secret, a connection's audience.
    stamp = auth.key.token_hash if kind == "key" else auth.key.resource
    cached = (auth.key, auth.ctx.user, *auth.ctx.groups)

    async def revalidate(db: AsyncSession) -> None:
        for row in cached:  # so that the reads below see the database
            if row in db:
                db.expunge(row)
        if kind == "key":
            key = await db.get(ApiToken, key_id)
            valid = (
                key is not None
                and key.token_hash == stamp
                and (key.expires_at is None or key.expires_at > datetime.now(UTC))
            )
        else:
            key = await db.get(OAuthGrant, key_id)
            # Read afresh: the switch or the Public URL may have changed.
            row = await db.get(Setting, SETTINGS_KEY, populate_existing=True)
            cfg = config_from_row(row.value if row else None)
            valid = (
                key is not None
                and key.expires_at > datetime.now(UTC)
                and resource_current(cfg, stamp)
            )
        owner = await db.get(User, user_id)
        if not valid or "library" not in (key.scopes or []) or owner is None or not owner.is_active:
            raise OpError(status.HTTP_401_UNAUTHORIZED, "unauthorized", "Not authenticated")
        _, perms, _ = await load_grants(db, owner)
        if "library:write" not in perms:
            raise OpError(
                status.HTTP_403_FORBIDDEN, "no_permission", "key owner lacks the permission"
            )

    return Actor(
        revalidate=revalidate,
        user_id=user_id,
        can_edit=lambda m: m.created_by_user_id is not None and m.created_by_user_id == user_id,
        can_write="library:write" in auth.ctx.perms,
        view=auth.ctx,
    )


def session_actor(ctx: AuthContext) -> Actor:
    """A logged-in user: the model's creator or an admin may edit."""
    user_id, admin = ctx.user.id, ctx.is_admin
    return Actor(
        user_id=user_id,
        can_edit=lambda m: (
            admin or (m.created_by_user_id is not None and m.created_by_user_id == user_id)
        ),
        can_write=ctx.can("library:write"),
        view=ctx,
    )


# -- input --------------------------------------------------------------


def _is_id(value: int) -> bool:
    """Whether ``value`` fits a database id; anything else would be a 500."""
    return 0 < value < 2**63


def _invalid(detail: str) -> OpError:
    return OpError(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid", detail)


# -- access -------------------------------------------------------------


def require_write(actor: Actor) -> None:
    if not actor.can_write:
        raise OpError(status.HTTP_403_FORBIDDEN, "no_permission", "key owner lacks the permission")


async def _load_model(
    db: AsyncSession, actor: Actor, model_id: int, *, lock: bool = False
) -> Model:
    stmt = (
        select(Model)
        .where(Model.id == model_id)
        .options(selectinload(Model.tags), selectinload(Model.category))
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(of=Model)
    model = (await db.execute(stmt)).scalar_one_or_none() if _is_id(model_id) else None
    if model is None or model.deleted_at is not None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", f"model {model_id} not found")
    actor.model_id = model.id
    return model


async def _owned_model(db: AsyncSession, actor: Actor, model_id: int, *, lock: bool) -> Model:
    """``lock``: take the model row lock, held until commit, and check
    ownership on the locked row."""
    require_write(actor)
    model = await _load_model(db, actor, model_id, lock=lock)
    if not actor.can_edit(model):
        raise OpError(
            status.HTTP_403_FORBIDDEN, "not_owner", "only the model's creator can change it"
        )
    return model


async def _revision(db: AsyncSession, version_id: int) -> Revision:
    stmt = (
        select(Revision)
        .where(Revision.id == version_id, Revision.deleted_at.is_(None))
        .options(selectinload(Revision.files).selectinload(File.blob))
        .execution_options(populate_existing=True)
    )
    revision = (await db.execute(stmt)).scalar_one_or_none() if _is_id(version_id) else None
    if revision is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", f"version {version_id} not found")
    return revision


async def readable_version(
    db: AsyncSession, actor: Actor, version_id: int
) -> tuple[Model, Revision]:
    revision = await _revision(db, version_id)
    return await _load_model(db, actor, revision.model_id), revision


async def _checked_version(
    db: AsyncSession, actor: Actor, version_id: int, *, lock: bool
) -> tuple[Model, Revision]:
    revision = await _revision(db, version_id)
    model = await _owned_model(db, actor, revision.model_id, lock=lock)
    _require_current(model, revision.id)
    return model, revision


async def writable_version(
    db: AsyncSession, actor: Actor, version_id: int
) -> tuple[Model, Revision]:
    """Locks the model row; 403, 404, 409 ``not_current``."""
    return await _checked_version(db, actor, version_id, lock=True)


def _require_current(model: Model, version_id: int) -> None:
    if model.current_revision_id != version_id:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "not_current",
            f"version {version_id} is not the current version",
        )


# -- models -------------------------------------------------------------


def _summary(model: Model, actor: Actor) -> dict:
    return {
        "id": model.id,
        "slug": model.slug,
        "name": model.name,
        "description": model.description,
        "category_id": model.category_id,
        "tags": sorted((t.name for t in model.tags), key=str.lower),
        "created_at": model.created_at,
        "updated_at": model.updated_at,
        "current_version_id": model.current_revision_id,
        "editable": actor.can_write and actor.can_edit(model),
    }


def _detail(model: Model, actor: Actor) -> LibraryModelDetail:
    category = model.category
    return LibraryModelDetail(
        **_summary(model, actor),
        category=(
            ModelCategoryOut(id=category.id, name=category.name, color=category.color)
            if category is not None
            else None
        ),
        metadata=model.metadata_json,
    )


async def list_models(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    *,
    q: str | None = None,
    tag: str | None = None,
    category_id: int | None = None,
    mine: bool = False,
    page: int = 1,
    page_size: int = 50,
) -> LibraryModelPage:
    """Live, unarchived models, newest change first."""
    if not (1 <= page <= 1_000_000 and 1 <= page_size <= 100):
        raise _invalid("page must be 1-1000000 and page_size 1-100")
    if any("\x00" in v for v in (q, tag) if v is not None):
        raise _invalid("NUL is not allowed")
    if category_id is not None and not _is_id(category_id):
        raise _invalid("invalid category_id")
    where = [Model.deleted_at.is_(None), Model.is_archived.is_(False)]
    if q:
        like = f"%{library._escape_like(q)}%"
        where.append(
            or_(Model.name.ilike(like, escape="\\"), Model.description.ilike(like, escape="\\"))
        )
    if tag:
        where.append(
            Model.id.in_(
                select(model_tags.c.model_id)
                .join(Tag, Tag.id == model_tags.c.tag_id)
                .where(func.lower(Tag.name) == tag.lower())
            )
        )
    if category_id is not None:
        where.append(Model.category_id == category_id)
    if mine:
        where.append(Model.created_by_user_id == actor.user_id)
    total = await db.scalar(select(func.count(Model.id)).where(*where))
    rows = (
        await db.execute(
            select(Model)
            .where(*where)
            .options(selectinload(Model.tags))
            .order_by(Model.updated_at.desc(), Model.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    return LibraryModelPage(
        items=[LibraryModelSummary(**_summary(m, actor)) for m in rows], total=total or 0
    )


async def get_model(
    db: AsyncSession, settings: Settings, actor: Actor, model_id: int
) -> LibraryModelDetail:
    return _detail(await _load_model(db, actor, model_id), actor)


async def cover_file_id(db: AsyncSession, model_id: int) -> int | None:
    """The file of the model that is its cover, of the current version if there
    is one. ``None``: no cover, or one that is no file of this model."""
    return await db.scalar(
        select(File.id)
        .join(Revision, File.revision_id == Revision.id)
        .join(Model, Model.id == Revision.model_id)
        .where(
            Model.id == model_id,
            File.blob_hash == Model.cover_blob_hash,
            Revision.deleted_at.is_(None),
        )
        .order_by((Revision.id == Model.current_revision_id).desc(), File.id.desc())
        .limit(1)
    )


async def _require_category(db: AsyncSession, category_id: int | None) -> None:
    if category_id is not None and (
        not _is_id(category_id) or await db.get(Category, category_id) is None
    ):
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_category", "unknown category_id"
        )


async def _tags(db: AsyncSession, names: Sequence[str]) -> list[Tag]:
    """Get-or-create by name. Existing tags are only linked, never changed."""
    found: dict[int, Tag] = {}
    # Sorted so two writers creating the same new names cannot deadlock.
    for name in sorted(names, key=str.lower):
        tag = await tags_svc.get_or_create_tag(db, name)
        found[tag.id] = tag
    return list(found.values())


async def create_model(
    db: AsyncSession, settings: Settings, actor: Actor, body: LibraryModelCreate
) -> LibraryModelDetail:
    require_write(actor)
    await _require_category(db, body.category_id)
    backend, _ = await resolve_default_backend(db, settings)
    model = await library.create_model(
        db,
        backend,
        name=body.name,
        description=body.description,
        created_by_user_id=actor.user_id,
        commit=False,
    )
    model.category_id = body.category_id
    model.metadata_json = body.metadata
    if body.tags:
        model.tags = await _tags(db, body.tags)
    await db.commit()
    library.queue_sidecar(model.id)
    return _detail(await _load_model(db, actor, model.id), actor)


async def update_model(
    db: AsyncSession, settings: Settings, actor: Actor, model_id: int, body: LibraryModelPatch
) -> LibraryModelDetail:
    model = await _owned_model(db, actor, model_id, lock=True)
    changes = body.model_dump(exclude_unset=True)
    names = changes.pop("tags", None)
    await _require_category(db, changes.get("category_id"))
    if names is not None:
        model.tags = await _tags(db, names)
        model.updated_at = func.now()
    backend, _ = await resolve_default_backend(db, settings)
    # Commits, releasing the lock.
    await library.patch_model(db, backend, model, changes)
    return _detail(await _load_model(db, actor, model_id), actor)


# -- versions -----------------------------------------------------------


def _version(revision: Revision, current_id: int | None) -> dict:
    return {
        "id": revision.id,
        "number": revision.number,
        "name": revision.name,
        "note": revision.note,
        "created_at": revision.created_at,
        "is_current": revision.id == current_id,
    }


async def list_versions(
    db: AsyncSession, settings: Settings, actor: Actor, model_id: int
) -> list[VersionOut]:
    model = await _load_model(db, actor, model_id)
    rows = (
        await db.execute(
            select(Revision)
            .where(Revision.model_id == model.id, Revision.deleted_at.is_(None))
            .order_by(Revision.number)
        )
    ).scalars()
    return [VersionOut(**_version(r, model.current_revision_id)) for r in rows]


async def refuse_in_use(db: AsyncSession, model: Model, file_ids: Sequence[int]) -> None:
    """409 while an unfinished queue entry, batch or slice uses one of these
    files of ``model``'s current version: by name, or because it names the whole
    model and would take that file."""
    from app.services.slice_jobs import ACTIVE_STATES

    newest = await db.scalar(
        select(File.id)
        .join(Blob, Blob.hash == File.blob_hash)
        .where(
            File.revision_id == model.current_revision_id,
            Blob.format == BlobFormat.GCODE_3MF,
            library.may_pick_automatically(),
        )
        .order_by(File.id.desc())
        .limit(1)
    )
    takes_newest = newest is not None and newest in file_ids
    queued = [
        PrintQueueEntry.file_id.in_(file_ids),
        PrintQueueEntry.sliced_file_id.in_(file_ids),
    ]
    batched = [PrintBatch.file_id.in_(file_ids)]
    if takes_newest:
        queued.append(and_(PrintQueueEntry.model_id == model.id, PrintQueueEntry.file_id.is_(None)))
        batched.append(and_(PrintBatch.model_id == model.id, PrintBatch.file_id.is_(None)))
    for stmt in (
        # Failed and skipped prints count: a person can retry or resume them.
        select(PrintQueueEntry.id).where(or_(*queued), PrintQueueEntry.state != QueueState.DONE),
        # An active batch's prints are queue entries; only an undispatched one still picks.
        select(PrintBatch.id).where(or_(*batched), PrintBatch.status.in_(("draft", "dispatching"))),
        select(SliceJob.id).where(
            SliceJob.file_id.in_(file_ids), SliceJob.state.in_(ACTIVE_STATES)
        ),
    ):
        if await db.scalar(stmt.limit(1)) is not None:
            raise OpError(
                status.HTTP_409_CONFLICT,
                "queued",
                "a queued print uses this file: change it after the print, or ask the person "
                "to take it off the queue",
            )


async def create_version(
    db: AsyncSession, settings: Settings, actor: Actor, model_id: int, body: VersionCreate
) -> VersionCreated:
    model = await _owned_model(db, actor, model_id, lock=True)
    _require_current(model, body.base_version_id)
    omit = list(dict.fromkeys(body.replace_paths))
    if any(layout.is_snapshot_path(p) for p in omit):
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_path", "_snapshots/ is reserved"
        )
    if omit:
        dropped = await db.scalars(
            select(File.id).where(
                File.revision_id == model.current_revision_id, File.rel_path.in_(omit)
            )
        )
        await refuse_in_use(db, model, list(dropped))
    backend, _ = await resolve_default_backend(db, settings)
    try:
        revision = await library.create_revision(
            db,
            backend,
            model,
            settings,
            name=body.name,
            note=body.note,
            created_by_user_id=actor.user_id,
            omit_paths=omit,
        )
    except OpError:
        raise
    except HTTPException as exc:
        if exc.status_code != status.HTTP_409_CONFLICT:
            raise
        raise OpError(exc.status_code, "store_pending", exc.detail, {"Retry-After": "2"}) from exc
    return VersionCreated(**_version(revision, revision.id), awaiting_paths=omit)


async def _conversions(db: AsyncSession, files: Sequence[File]) -> dict[int, ConversionOut]:
    hashes = {f.blob_hash for f in files}
    blobs = {
        b.hash: b
        for b in (
            await db.execute(
                select(Blob)
                .where(Blob.hash.in_(hashes))
                .options(selectinload(Blob.derivatives))
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    # A failed store job leaves the file unverified and never converted.
    unverified = [f.id for f in files if f.verified_at is None]
    job_states = {}
    if unverified:
        rows = await db.execute(
            select(Job.subject_id, Job.state)
            .where(Job.subject_type == "file", Job.subject_id.in_(unverified))
            .distinct(Job.subject_id)
            .order_by(Job.subject_id, Job.created_at.desc())
        )
        job_states = dict(rows.tuples().all())

    rows = await db.scalars(
        select(BlobParts)
        .where(BlobParts.blob_hash.in_(hashes))
        .execution_options(populate_existing=True)
    )
    parts = {p.blob_hash: p.status.value for p in rows if p.version >= blob_parts.PARTS_VERSION}

    out = {}
    for f in files:
        blob = blobs[f.blob_hash]
        if blob.format not in library._GLB_FORMATS:
            out[f.id] = ConversionOut(state="none")
            continue
        glb = next((d for d in blob.derivatives if d.kind == DerivativeKind.GLB), None)
        if glb is not None and glb.status == DerivativeStatus.OK:
            out[f.id] = ConversionOut(state="ready")
        elif job_states.get(f.id) == jobs_service.STATE_FAILED:
            out[f.id] = ConversionOut(state="failed", error="the upload could not be stored")
        elif glb is None or glb.status == DerivativeStatus.PENDING:
            out[f.id] = ConversionOut(state="pending")
        else:
            # Tool errors name server paths: keep only the file names.
            error = _DIRS.sub("", glb.error or "")
            out[f.id] = ConversionOut(state="failed", error=error[:300] or None)
        out[f.id].parts = (
            parts.get(f.blob_hash, "pending")
            if blob_parts.is_multi_part_format(blob.format)
            else "single"
        )
    return out


async def get_version(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int
) -> VersionDetail:
    model, revision = await readable_version(db, actor, version_id)
    files = sorted(
        (f for f in revision.files if not layout.is_snapshot_path(f.rel_path)),
        key=lambda f: f.rel_path,
    )
    conversions = await _conversions(db, files)
    # Local import: design_sources builds on this module.
    from app.services import design_sources

    sources = await design_sources.for_files(db, revision.id, files)
    return VersionDetail(
        **_version(revision, model.current_revision_id),
        model_id=model.id,
        editable=actor.can_write and actor.can_edit(model),
        files=[
            LibraryFileOut(
                id=f.id,
                path=f.rel_path,
                size=f.blob.size,
                hash=f.blob_hash,
                format=f.blob.format,
                conversion=conversions[f.id],
                design_source=(sources[f.id].model_dump(mode="json") if f.id in sources else None),
            )
            for f in files
        ],
    )


# -- files --------------------------------------------------------------


async def check_upload(
    db: AsyncSession, actor: Actor, version_id: int, path: str
) -> tuple[Model, Revision]:
    """Whether ``path`` may be added to this version now; takes no lock."""
    model, revision = await _checked_version(db, actor, version_id, lock=False)
    await library.check_new_path(db, revision.id, path)
    return model, revision


async def upload_file(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    path: str,
    request: Request,
    *,
    allow_duplicate: bool = False,
) -> LibraryUploadOut | DuplicateUploadOut:
    """Add a NEW path to the current version. Nothing is ever overwritten."""
    from app.api.uploads import receive_upload

    # Fail before reading the body; no lock is held while it streams.
    model, revision = await check_upload(db, actor, version_id, path)

    async def recheck() -> None:
        if actor.revalidate is not None:
            await actor.revalidate(db)
        locked, current = await writable_version(db, actor, version_id)
        await library.check_new_path(db, current.id, path)
        # Bytes without a row (dropped in by hand, or a move still tidying up).
        backend, _ = await resolve_default_backend(db, settings)
        key = layout.file_key(locked.slug, current.dir_name, path)
        try:
            taken = await anyio.to_thread.run_sync(backend.exists, key)
        except StorageNotConnected:  # taken in now, stored once the drive is back
            taken = False
        if taken:
            raise OpError(status.HTTP_409_CONFLICT, "path_exists", f"{path!r} already exists")

    result = await receive_upload(
        db,
        settings,
        request,
        model=model,
        revision=revision,
        rel_path=path,
        replace=False,
        allow_duplicate=allow_duplicate,
        user_id=actor.user_id,
        new_path_only=True,
        by_tool=True,  # the key API is what tools upload through
        before_finalize=recheck,
    )
    if isinstance(result, DuplicateUploadOut):
        return result
    return LibraryUploadOut(**result.model_dump())


async def download_file(
    db: AsyncSession, settings: Settings, actor: Actor, file_id: int
) -> StreamingResponse:
    from app.api.files import serve_file

    file = await library.get_live_file(db, file_id) if _is_id(file_id) else None
    if file is None or layout.is_snapshot_path(file.rel_path):
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", f"file {file_id} not found")
    revision = await db.get(Revision, file.revision_id)
    assert revision is not None  # FK guarantees this
    actor.model_id = revision.model_id
    try:
        return await serve_file(db, settings, file)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_409_CONFLICT:
            raise
        raise OpError(exc.status_code, "processing", exc.detail, {"Retry-After": "2"}) from exc


# -- lookups ------------------------------------------------------------


async def _named(db: AsyncSession, table: type[Category] | type[Tag]) -> list[NamedOut]:
    rows = await db.execute(select(table.id, table.name).order_by(func.lower(table.name)))
    return [NamedOut(id=i, name=n) for i, n in rows.tuples()]


async def list_categories(db: AsyncSession, settings: Settings, actor: Actor) -> list[NamedOut]:
    return await _named(db, Category)


async def list_tags(db: AsyncSession, settings: Settings, actor: Actor) -> list[NamedOut]:
    return await _named(db, Tag)
