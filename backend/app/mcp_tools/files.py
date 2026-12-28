"""The ``files`` scope: rename, move and copy files of one's own models, choose
a cover and add categories. Nothing is replaced or deleted."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools.common import body_param, write
from app.models import Category
from app.schemas.categories import CategoryCreate
from app.schemas.ext_library import NamedOut
from app.services import assemblies, categories, file_ops
from app.services.library_ops import Actor, OpError, require_write

SCOPE = "files"
MAX_NEW_PER_HOUR = 30


class Move(BaseModel):
    file_id: int = Field(gt=0, lt=2**63, description="File id, from get_version")
    path: str = Field(description="New path in the version, such as parts/lid.stl")


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        "Rename or move up to 50 files within the current version of one of your own models. "
        "The old paths are replaced; move back to undo. No content changes. Nothing moves if "
        "any of these is asked: a path any file already has in any letter case, a changed "
        "extension, a file still being stored or one a queued print uses. Then it runs in the "
        "background, where a file that can no longer be moved is skipped and the others still "
        "move, so check every path with get_version. Assemblies, guides and design sources "
        "follow the new paths. Returns job_id.",
        title="Move files",
        destructive=True,
        idempotent=False,
    )
    async def move_files(
        ctx: Context,
        moves: Annotated[list[Move], Field(description="1 to 50 files of one model")],
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            job = await file_ops.move_files(db, actor, [(m.file_id, m.path) for m in moves])
            return {"job_id": str(job.id), "state": job.state}

        return await write(app, ctx, "move_files", op)

    @tool(
        "Copy a file of one of your own models to a new path in that model's current version. "
        "The path must be free in any letter case and keep the extension. Sliced files and "
        "G-code are not copied. At most 50 an hour. Runs in the background: check with "
        "get_version.",
        title="Copy a file",
        idempotent=False,
    )
    async def copy_file(
        ctx: Context,
        file_id: Annotated[int, Field(description="File to copy, from get_version")],
        path: Annotated[str, Field(description="Path of the copy, such as parts/lid-2.stl")],
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            job, model = await file_ops.copy_file(db, settings, actor, file_id, path)
            return {"job_id": str(job.id), "model_id": model.id, "path": path}

        return await write(app, ctx, "copy_file", op)

    @tool(
        "Choose which image of your own model is shown as its cover. The image must already "
        "be one of the model's files; to add one, upload it first. It replaces the choice of "
        "cover: no file is changed. To undo, set the cover_file_id that get_model showed before; "
        "if it showed none, it can't be undone here. "
        "Refused if the present cover is not a file of any model, as it would be lost.",
        title="Set a cover picture",
        destructive=True,
        idempotent=True,
    )
    async def set_cover(
        ctx: Context,
        model_id: Annotated[int, Field(description="Model id, from search_models")],
        file_id: Annotated[
            int, Field(description="Id of an image file of that model, from get_version")
        ],
    ) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            await file_ops.set_cover(db, settings, actor, model_id, file_id)
            return {"model_id": model_id, "cover_file_id": file_id}

        return await write(app, ctx, "set_cover", op)

    @tool(
        "Add a category to the list everyone shares; assign it with update_model. Check "
        "list_categories first: an existing name is refused. At most 30 an hour. Returns id "
        "and name.",
        title="Create a category",
        idempotent=False,
    )
    async def create_category(
        ctx: Context, category: body_param(CategoryCreate, "The new category")
    ) -> NamedOut:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> NamedOut:
            require_write(actor)
            body = assemblies.parse_body(CategoryCreate, category)
            taken = await db.scalar(
                select(Category.name).where(func.lower(Category.name) == body.name.lower()).limit(1)
            )
            if taken is not None:
                raise OpError(409, "exists", f"category {taken!r} already exists: use it")
            await file_ops.count_hourly(
                settings,
                "category",
                actor.user_id,
                MAX_NEW_PER_HOUR,
                f"at most {MAX_NEW_PER_HOUR} new categories an hour: try again later",
            )
            out = await categories.create_category(db, name=body.name, color=body.color)
            return NamedOut(id=out.id, name=out.name)

        return await write(app, ctx, "create_category", op)
