"""`GET /storage/tree` (R13b): a real drillable file browser over the
canonical storage layout, derived from `File.storage_path` prefixes (no
filesystem walk) -- so the tree's depth is exactly what the layout is:

- at the root, immediate children are model slug directories;
- inside a model dir, immediate children are revision directories;
- inside a revision dir (or deeper), immediate children are `rel_path`
  subdirectories (e.g. `images/`).

For a given `path`, `dirs` lists those immediate child directories (each
with `file_count`/`model_count` aggregated over everything nested beneath
it), `files` lists (paginated by `limit`/`offset`, `total_files` is the full count)
the files whose parent directory is `path` exactly, and
`model` is the `ModelSummary` for the model when `path`'s first segment is
a model slug (so the UI can offer an "Open model" action), else `None`.

Internal snapshot files (`_snapshots/...`) are excluded everywhere, same as
every other user-facing file listing (`app.services.layout.is_snapshot_path`).
A path is normalized by stripping leading/trailing slashes; a path-traversal
or unknown path simply matches nothing and comes back empty -- no special
casing needed, since no real `storage_path` ever contains a `..` segment.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models.library import Blob, File, Model, Revision
from app.schemas.storage_tree import StorageTreeDirOut, StorageTreeFileOut, StorageTreeOut
from app.services.library import _escape_like, build_model_summaries, user_file

DEFAULT_FILE_LIMIT = 500


async def get_storage_tree(
    db: AsyncSession,
    settings: Settings,
    path: str,
    *,
    limit: int = DEFAULT_FILE_LIMIT,
    offset: int = 0,
) -> StorageTreeOut:
    path = path.strip("/")
    prefix = "" if not path else path + "/"

    # Files of trashed models are not part of the library.
    live = File.revision_id.in_(
        select(Revision.id)
        .join(Model, Model.id == Revision.model_id)
        .where(Model.deleted_at.is_(None), Revision.deleted_at.is_(None))
    )
    conditions = [
        live,
        user_file(),
        func.length(File.storage_path) > len(prefix),
    ]
    if prefix:
        conditions.append(File.storage_path.like(f"{_escape_like(prefix)}%", escape="\\"))
    rest = func.substr(File.storage_path, len(prefix) + 1)
    has_child = func.strpos(rest, "/") > 0

    # Child directories: aggregate in SQL by the first segment of the rest.
    child = func.split_part(rest, "/", 1)
    dir_rows = (
        await db.execute(
            select(
                child.label("name"),
                func.count().label("file_count"),
                func.count(func.distinct(Revision.model_id)).label("model_count"),
            )
            .select_from(File)
            .join(Revision, Revision.id == File.revision_id)
            .where(*conditions, has_child)
            .group_by(child)
            .order_by(child)
        )
    ).all()
    dirs = [
        StorageTreeDirOut(
            name=r.name,
            path=f"{prefix}{r.name}",
            file_count=r.file_count,
            model_count=r.model_count,
        )
        for r in dir_rows
    ]

    # Files directly under `path`: paginated, ordered by name.
    direct = (*conditions, ~has_child)
    total_files = (await db.scalar(select(func.count()).select_from(File).where(*direct))) or 0
    file_rows = (
        await db.execute(
            select(
                File.id,
                File.storage_path,
                File.rel_path,
                File.blob_hash,
                File.revision_id,
                Blob.size,
                Blob.kind,
                Blob.format,
                rest.label("name"),
                Model.slug.label("model_slug"),
            )
            .join(Blob, Blob.hash == File.blob_hash)
            .join(Revision, Revision.id == File.revision_id)
            .join(Model, Model.id == Revision.model_id)
            .where(*direct)
            .order_by(rest, File.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    files = [
        StorageTreeFileOut(
            id=row.id,
            name=row.name,
            rel_path=row.rel_path,
            size=row.size,
            kind=row.kind,
            format=row.format,
            model_slug=row.model_slug,
            blob_hash=row.blob_hash,
            revision_id=row.revision_id,
        )
        for row in file_rows
    ]

    model = None
    first_segment = path.split("/", 1)[0] if path else ""
    if first_segment:
        # The model whose files sit in this folder (an adopted folder's name
        # need not be its slug); an empty folder falls back to the slug.
        under = File.storage_path.like(f"{_escape_like(first_segment)}/%", escape="\\")
        owners = (
            await db.scalars(
                select(Revision.model_id)
                .join(File, File.revision_id == Revision.id)
                .where(under, live)
                .distinct()
                .limit(2)
            )
        ).all()
        match = Model.id == owners[0] if len(owners) == 1 else Model.slug == first_segment
        model_row = (
            await db.execute(
                select(Model)
                .where(match, Model.deleted_at.is_(None))
                .options(selectinload(Model.tags), selectinload(Model.category))
            )
        ).scalar_one_or_none()
        if model_row is not None:
            summaries = await build_model_summaries(db, settings, [model_row])
            model = summaries[0] if summaries else None

    return StorageTreeOut(path=path, dirs=dirs, files=files, total_files=total_files, model=model)


class FolderMoveError(Exception):
    """A folder move that can never run; ``status`` is the HTTP code to use."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def rewrite_folder_path(path: str, src: str, new_prefix: str) -> str:
    """``path`` (a file key under ``src/``) re-rooted under ``new_prefix``."""
    assert path.startswith(src + "/")
    return f"{new_prefix}/{path[len(src) + 1 :]}"


async def plan_folder_move(db: AsyncSession, src: str, dest_parent: str) -> str:
    """Validate moving folder ``src`` into ``dest_parent`` and return the new
    folder prefix. Only folders *inside a revision* (``slug/rev/sub...``) may
    move, and only within that same revision: ``rel_path`` is derived from the
    key, so crossing a revision or model boundary would change what the file
    *is*, not just where it sits."""
    src, dest_parent = src.strip("/"), dest_parent.strip("/")
    s_parts, d_parts = src.split("/"), dest_parent.split("/") if dest_parent else []
    if len(s_parts) < 3 or any(p in ("", ".", "..") for p in s_parts + d_parts):
        raise FolderMoveError(422, "only folders inside a revision can be moved")
    if len(d_parts) < 2 or d_parts[:2] != s_parts[:2]:
        raise FolderMoveError(422, "a folder can only move within its own revision")
    if dest_parent == src or dest_parent.startswith(src + "/"):
        raise FolderMoveError(422, "cannot move a folder into itself")
    if dest_parent == "/".join(s_parts[:-1]):
        raise FolderMoveError(422, "folder is already there")
    new_prefix = f"{dest_parent}/{s_parts[-1]}"
    if not await db.scalar(
        select(func.count())
        .select_from(File)
        .where(File.storage_path.like(f"{_escape_like(src)}/%", escape="\\"), user_file())
    ):
        raise FolderMoveError(404, "folder not found")
    if await db.scalar(
        select(func.count())
        .select_from(File)
        .where(File.storage_path.like(f"{_escape_like(new_prefix)}/%", escape="\\"))
    ):
        raise FolderMoveError(409, "destination already has a folder with that name")
    return new_prefix
