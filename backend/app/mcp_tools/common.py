"""What the MCP tool modules share. A module in this package registers the
tools of one key scope and holds no rules of its own: each tool calls the same
service as the REST API."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextvars import ContextVar
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, status
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, WithJsonSchema
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ext_library import _CODES
from app.config import Settings, get_settings
from app.db import get_db
from app.services import key_auth, library_ops
from app.services.library_ops import Actor, OpError

PATH = "/mcp"
# The scope of the tool being run, set by the server.
tool_scope: ContextVar[str] = ContextVar("mcp_tool_scope")


class Transfer(BaseModel):
    """An HTTP request for the client to send itself."""

    method: str
    url: str
    headers: dict[str, str]


class UploadTransfer(Transfer):
    max_bytes: int


# -- plumbing -------------------------------------------------------------


def inlined(schema: type[BaseModel]) -> dict:
    """``schema`` as JSON Schema without ``$ref``, so it can be nested in a
    tool's input schema. None of these models is recursive."""
    root = schema.model_json_schema()
    defs = root.pop("$defs", {})

    def expand(node: Any) -> Any:
        if isinstance(node, list):
            return [expand(v) for v in node]
        if not isinstance(node, dict):
            return node
        if ref := node.get("$ref"):
            node = {**defs[ref.rsplit("/", 1)[1]], **{k: v for k, v in node.items() if k != "$ref"}}
        # A union's mapping would point into the dropped $defs.
        return {k: expand(v) for k, v in node.items() if k != "discriminator"}

    return expand(root)


def body_param(schema: type[BaseModel], description: str | None = None) -> Any:
    """A request body: the client sees the REST schema, and the value reaches
    the service unchecked so that both APIs validate and refuse alike."""
    extra = {"description": description} if description else {}
    return Annotated[Any, WithJsonSchema(inlined(schema) | extra)]


def tool_error(exc: HTTPException) -> ToolError:
    error = {
        "status": exc.status_code,
        "code": getattr(exc, "code", None) or _CODES.get(exc.status_code, "error"),
        "detail": str(exc.detail),
    } | getattr(exc, "extra", {})
    # A long list of changed steps is cut: an answer stays readable.
    if len(ids := error.get("changed_steps", [])) > 200:
        error |= {"changed_steps": ids[:200], "changed_steps_total": len(ids)}
    if retry := (exc.headers or {}).get("Retry-After"):
        error["retry_after"] = int(retry)
    return ToolError(json.dumps(error))


@contextlib.asynccontextmanager
async def session(app: FastAPI) -> AsyncIterator[tuple[AsyncSession, Settings]]:
    """The same providers as the REST routes, including test overrides."""
    settings = app.dependency_overrides.get(get_settings, get_settings)()
    provider = app.dependency_overrides.get(get_db, get_db)
    async with contextlib.asynccontextmanager(provider)() as db:
        yield db, settings


def request_state(ctx: Context) -> dict[str, Any]:
    return ctx.request_context.request.scope["state"]


async def audit_call(db: AsyncSession, auth: key_auth.KeyAuth, user_id: int, action: str, **extra):
    await key_auth.record_audit(
        db,
        user_id=user_id,
        key_id=auth.key.id,
        key_label=auth.key.label,
        action=action,
        path=PATH,
        kind=auth.kind,
        **extra,
    )


type Op[T] = Callable[[AsyncSession, Settings, Actor], Awaitable[T]]


async def read[T](app: FastAPI, ctx: Context, op: Op[T]) -> T:
    try:
        async with session(app) as (db, settings):
            return await op(db, settings, library_ops.key_actor(request_state(ctx)["mcp_auth"]))
    except HTTPException as exc:
        raise tool_error(exc) from None


async def write[T](app: FastAPI, ctx: Context, tool: str, op: Op[T], *, audit: bool = True) -> T:
    """``op`` with the write checks and audit rows of the REST routes."""
    auth: key_auth.KeyAuth = request_state(ctx)["mcp_auth"]
    # A rollback expires the ORM rows the audit reads from.
    user_id = auth.ctx.user.id
    actor = None
    async with session(app) as (db, settings):
        try:
            actor = library_ops.key_actor(auth)
            if not auth.may_write(tool_scope.get()):
                raise OpError(403, "no_permission", "key owner lacks the permission")
            out = await op(db, settings, actor)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_403_FORBIDDEN:
                await db.rollback()
                await audit_call(
                    db,
                    auth,
                    user_id,
                    "api_key:denied",
                    tool=tool,
                    reason=str(exc.detail),
                    model_id=actor.model_id if actor else None,
                )
            raise tool_error(exc) from None
        if audit:
            await audit_call(db, auth, user_id, "api_key:mcp", tool=tool, model_id=actor.model_id)
        return out
