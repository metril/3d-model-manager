"""The ``inventory`` scope: importing hardware packs, previewed before applied."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated
from urllib.parse import quote

from fastapi import FastAPI
from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools import answers
from app.mcp_tools.common import UploadTransfer, body_param, read, request_state, write
from app.schemas.hardware_import import ImportSelectIn, MappingIn, RowStatus
from app.services import hardware_imports as imports
from app.services import transfer_tickets
from app.services.assemblies import parse_body
from app.services.library import OpError
from app.services.library_ops import Actor, require_write

SCOPE = "inventory"
_ROWS = 40
_COLUMNS = 60


def _short(value: object, most: int = 80) -> object:
    """A long text is cut: an answer holds many rows."""
    if isinstance(value, str):
        return value if len(value) <= most else f"{value[:most]}..."
    if isinstance(value, list):
        return [_short(v, most) for v in value[:20]]
    if isinstance(value, dict):
        return {_short(k, 40): _short(v, most) for k, v in list(value.items())[:20]}
    return value


def _summary(found) -> dict:
    out = found.model_dump(
        mode="json",
        exclude_none=True,
        include={
            *("id", "state", "counts", "picked", "changes", "stock_only", "done", "total"),
            *("error", "columns", "guessed", "kinds", "phase"),
        },
    )
    for name in ("columns", "guessed", "kinds"):
        if said := out.get(name):
            out[name] = {_short(k, 40): v for k, v in list(said.items())[:_COLUMNS]}
            if len(said) > _COLUMNS:
                out[f"{name}_not_shown"] = len(said) - _COLUMNS
    if found.pack:
        keys = ("name", "title", "version", "licenses", "homepage")
        out["pack"] = _short({k: found.pack[k] for k in keys if k in found.pack}, 200)
    if found.notes:
        out["notes"] = [n[:200] for n in found.notes[:20]]
    return out


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        "Hardware packs of the library an admin set (name for preview_hardware_import).",
        title="List hardware packs",
        read_only=True,
    )
    async def list_hardware_packs(ctx: Context) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            found = await imports.library(db, settings)
            return answers.text(found.model_dump(mode="json", exclude_none=True))

        return await read(app, ctx, op)

    @tool(
        "Read a hardware pack or list and show what importing it would add; nothing is "
        "written to the catalogue. Give pack (from list_hardware_packs) or text (CSV, one "
        "part per line such as 'M3x8 socket head, 100', or Data Package JSON). A file: "
        "get_hardware_import_upload. Then get_hardware_import.",
        title="Preview a hardware import",
    )
    async def preview_hardware_import(
        ctx: Context,
        pack: Annotated[str | None, Field(description="name of a library pack")] = None,
        text: Annotated[str | None, Field(description="The list itself")] = None,
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            require_write(actor)
            viewer = (actor.user_id, False)
            if (pack is None) == (text is None):
                raise OpError(422, "invalid", "give pack or text")
            if pack is not None:
                found = await imports.create_from_library(
                    db, settings, viewer, {"pack": pack}, by_ai=True
                )
            else:
                found = await imports.create_from_text(db, settings, viewer, text)
            return answers.text(_summary(found))

        return await write(app, ctx, "preview_hardware_import", op)

    @tool(
        "How to send a pack or list file (zip, CSV, XLSX, JSON) to preview: send the returned "
        "request with the file as the raw body; its answer is the import. Where Authorization "
        "says <your key>, put your API key there.",
        title="Get hardware import upload",
        read_only=True,
    )
    async def get_hardware_import_upload(
        ctx: Context,
        filename: Annotated[str, Field(description="The file's name, with its extension")],
    ) -> UploadTransfer:
        state = request_state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> UploadTransfer:
            require_write(actor)
            auth = state["mcp_auth"]
            authorization = "Bearer <your key>"
            if auth.kind != "key":
                target = transfer_tickets.hardware_import_target(filename)
                authorization = f"Bearer {transfer_tickets.mint(settings, auth.key.id, target)}"
            url = f"{state['mcp_origin']}/api/ext/v2/library/hardware/imports"
            return UploadTransfer(
                method="POST",
                url=f"{url}?filename={quote(filename)}",
                headers={
                    "Authorization": authorization,
                    "Content-Type": "application/octet-stream",
                },
                max_bytes=state["mcp_max_upload"],
            )

        return await write(app, ctx, "get_hardware_import_upload", build, audit=False)

    @tool(
        "A hardware import: state, counts (new, adds, differs, same, refused), how columns were "
        "read, and rows with what each adds, why it is refused, differences (kept unless "
        "taken) and why some cannot be taken. Poll while state is reading or applying. "
        "next_cursor: pass it as "
        "cursor.",
        title="Get hardware import",
        read_only=True,
    )
    async def get_hardware_import(
        ctx: Context,
        import_id: Annotated[int, Field(description="id of the import")],
        status: Annotated[RowStatus | None, Field(description="Only these rows")] = None,
        cursor: Annotated[int, Field(description="next_cursor of the last answer")] = 0,
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            viewer = (actor.user_id, False)
            out = _summary(await imports.get(db, viewer, import_id))
            page = await imports.rows(
                db, viewer, import_id, status_=status, cursor=cursor, limit=_ROWS
            )
            keys = {"n", "status", "reason", "kind", "name", "adds", "differences", "blocked"}
            keys |= {"taken", "quantity"}
            out["rows"] = [
                {
                    k: _short(v, 200 if k in ("name", "reason") else 80)
                    for k, v in r.model_dump(include=keys).items()
                    if v not in (None, [], {})
                }
                for r in page.items
            ]
            if page.next_cursor:
                out["next_cursor"] = page.next_cursor
            return answers.text(out)

        return await read(app, ctx, op)

    @tool(
        "Write a previewed import to the catalogue: all rows, or those selected. Fills empty "
        "fields; a difference is taken only for rows named in take, when the user asks. "
        "stock=true only if the user says these are "
        "parts they have. confirm_guesses only if the user agrees with guessed columns. "
        "mapping instead re-reads the file with your say on its columns.",
        title="Apply hardware import",
        idempotent=True,
    )
    async def apply_hardware_import(
        ctx: Context,
        import_id: Annotated[int, Field(description="id of the import")],
        selection: body_param(ImportSelectIn, "Which rows; {} is all") = None,
        mapping: body_param(MappingIn, "Re-read with these columns, apply nothing") = None,
    ) -> str:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> str:
            require_write(actor)
            viewer = (actor.user_id, False)
            if mapping is not None:
                found = await imports.set_mapping(db, viewer, import_id, mapping)
            else:
                sent = parse_body(ImportSelectIn, selection or {})
                if sent.take_all:
                    raise OpError(422, "invalid", "name each row in take")
                found = await imports.apply(db, viewer, import_id, sent.model_dump())
            return answers.text(_summary(found))

        return await write(app, ctx, "apply_hardware_import", op)
