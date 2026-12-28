"""The ``files`` scope: rename, move and copy files of one's own models, choose
a cover and add categories. Nothing is replaced or deleted."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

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
    file_id: int = Field(gt=0, lt=2**63)
    path: str


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        "Rename or move files of the current version of one of your own models. path is the "
        "new path in the version ('folder/name.stl' puts it in a folder). Refused: a path any "
        "file already has in any letter case, a changed extension, files still being stored "
        "and files a queued print uses. Runs in the background: check with get_version.",
        title="Move files",
        idempotent=False,
    )
    async def move_files(ctx: Context, moves: list[Move]) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            job = await file_ops.move_files(db, actor, [(m.file_id, m.path) for m in moves])
            return {"job_id": str(job.id), "state": job.state}

        return await write(app, ctx, "move_files", op)

    @tool(
        "Copy a file of one of your own models to a new path in that model's current "
        "version. The path must be free in any letter case and keep the extension. Sliced "
        "files and G-code are not copied. At most 50 an hour. "
        "Runs in the background: check with get_version.",
        title="Copy a file",
        idempotent=False,
    )
    async def copy_file(ctx: Context, file_id: int, path: str) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            job, model = await file_ops.copy_file(db, settings, actor, file_id, path)
            return {"job_id": str(job.id), "model_id": model.id, "path": path}

        return await write(app, ctx, "copy_file", op)

    @tool(
        "Use an image that your model already holds (file_id from get_version) as its "
        "cover. No file is changed.",
        title="Set a cover picture",
        idempotent=True,
    )
    async def set_cover(ctx: Context, model_id: int, file_id: int) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            await file_ops.set_cover(db, settings, actor, model_id, file_id)
            return {"model_id": model_id, "cover_file_id": file_id}

        return await write(app, ctx, "set_cover", op)

    @tool(
        "Add a category to the shared list; assign it with update_model. Check "
        "list_categories first: an existing name is refused. At most 30 an hour.",
        title="Create a category",
        idempotent=False,
    )
    async def create_category(ctx: Context, category: body_param(CategoryCreate)) -> NamedOut:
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
