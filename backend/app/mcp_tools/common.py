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
# Its name, set by the server.
tool_name: ContextVar[str] = ContextVar("mcp_tool_name", default="")

# Their errors are worded for the hardware tools already.
_OWN_WORDS = {"find_hardware", "get_hardware", "add_hardware"}
_GUIDE_TOOLS = {"get_assembly_guide", "update_assembly_guide", "get_guide_step_image"}
# What differs for those.
_GUIDE_NEXT = {
    "no_guide": "write one with update_assembly_guide and expected_version 0",
    "version_mismatch": "nothing was saved: read what changed with get_assembly_guide "
    "(step_ids for changed_steps), then send its version as expected_version",
    "invalid": "nothing was saved: fix what detail points at and send again",
    "unknown_ref": "nothing was saved: component ids come from get_assembly, paths from "
    "get_version, part keys from get_parts, step and section ids from get_assembly_guide",
    "no_action": "action ids are in the steps that get_assembly_guide returns",
    "guide_changed": "call get_assembly_guide again without cursor",
    "render_failed": "call again later; the guide itself is unaffected",
}
# What to do about an error, by its code, where the detail does not say.
_NEXT = {
    "no_assembly": "write one with set_assembly and expected_version 0",
    "no_design_source": "to mark it, call set_design_source with expected_version 0",
    "version_mismatch": "read it again and send that version as expected_version",
    "not_current": "only the current version can be changed: get_model has current_version_id",
    "not_owner": "it can be read but not changed; make your own with create_model",
    "parts_pending": "call get_parts until its status is not pending, then retry",
    "unknown_ref": "paths come from get_version, part keys from get_parts",
    "unknown_category": "take an id from list_categories",
    "unknown_path": "replace_paths takes paths of the current version, as get_version lists them",
    "invalid_path": "use a relative path with / between folders, without .. or a leading /",
    "path_exists": "choose a path no file has; to replace a file, call create_version with its "
    "path in replace_paths, then upload",
    "store_pending": "retry in a few seconds",
    "missing_scope": "the person has to connect this tool again and allow that area",
    "no_permission": "their account may not do this: tell the person",
    "slicer_disabled": "slicing is switched off: an admin can turn it on in Settings",
}
# Where the ids of what was not found come from.
_FIND = {
    "model": "search_models",
    "version": "get_model (current_version_id) or list_versions",
    "file": "get_version",
    "spool": "list_spools",
    "material": "list_materials",
    "profile": "find_profiles",
    "recipe": "list_recipes",
}


def _next(code: str, detail: str) -> str | None:
    tool = tool_name.get()
    # A read's "invalid" is about its arguments, not about something to save.
    ours = code != "invalid" or tool == "update_assembly_guide"
    if tool in _GUIDE_TOOLS and code in _GUIDE_NEXT and ours:
        return _GUIDE_NEXT[code]
    if code == "conflict" and detail == "slicer_disabled":
        code = detail
    if code == "not_found":
        words = detail.split()
        if words[0] == "printer":
            return "leave printer_id out, or take an id from the printers of list_recipes"
        if detail == "version not found":  # of a profile's history
            return "take version from the history of get_profile or list_recipes"
        if words[1:3] == ["not", "found"] or words[2:] == ["not", "found"]:
            find = _FIND.get(words[0])
            return find and f"ids come from {find}"
    if code == "not_found" and detail == "no such view":
        return "view ids come from get_assembly"
    if code == "not_owner" and tool == "save_spool":
        return None  # its detail says what to do
    return _NEXT.get(code)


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
    for name, text in getattr(schema, "field_docs", {}).items():
        root["properties"][name].setdefault("description", text)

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
    if tool_name.get() not in _OWN_WORDS and (hint := _next(error["code"], error["detail"])):
        error["next"] = hint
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
