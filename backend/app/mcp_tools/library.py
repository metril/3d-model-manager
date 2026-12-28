"""The ``library`` scope: models, versions, assemblies, guides and design sources, as
under ``/api/ext/v2/library``. No file bytes pass through MCP."""

from __future__ import annotations

import contextlib
import io
import time
from collections.abc import Callable
from urllib.parse import quote

import anyio
from fastapi import FastAPI
from mcp.server.mcpserver import Context, Image
from PIL import Image as PILImage
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools.common import (
    Transfer,
    UploadTransfer,
    body_param,
    read,
    request_state,
    write,
)
from app.schemas.assemblies import (
    AssemblyIn,
    AssemblyOut,
    DesignSourceIn,
    DesignSourceOut,
    FilePartsOut,
)
from app.schemas.ext_library import (
    LibraryModelCreate,
    LibraryModelDetail,
    LibraryModelPage,
    LibraryModelPatch,
    NamedOut,
    VersionCreate,
    VersionCreated,
    VersionDetail,
    VersionOut,
)
from app.schemas.guides import GuideIn, GuideOut
from app.schemas.hardware import Category, HardwarePage
from app.services import (
    assemblies,
    assembly_views,
    design_sources,
    guides,
    hardware,
    library_ops,
    step_views,
    transfer_tickets,
)
from app.services.key_auth import KeyAuth
from app.services.library_ops import Actor
from app.services.transfer_tickets import download_target, upload_target

SCOPE = "library"
# How long a picture tool waits for a picture that is being drawn.
_IMAGE_WAIT_S = 20.0
# A larger PNG is scaled down, so that base64 keeps the answer under MAX_BODY.
_MAX_IMAGE = 1_400_000
_API = "/api/ext/v2/library"
_KEY_PLACEHOLDER = "Bearer <your key>"


def _fit(png: bytes) -> bytes:
    while len(png) > _MAX_IMAGE:
        picture = PILImage.open(io.BytesIO(png))
        picture.thumbnail((picture.width * 3 // 4, picture.height * 3 // 4))
        out = io.BytesIO()
        picture.save(out, format="PNG")
        png = out.getvalue()
    return png


def _authorization(auth: KeyAuth, settings: Settings, target: list) -> str:
    """A signed-in connection gets a ticket; a key's owner fills in the key."""
    if auth.kind == "key":
        return _KEY_PLACEHOLDER
    return f"Bearer {transfer_tickets.mint(settings, auth.key.id, target)}"


async def _picture(app: FastAPI, ctx: Context, lookup: Callable, caption: str) -> list:
    deadline = time.monotonic() + _IMAGE_WAIT_S
    while True:
        # A session per look: none is held while waiting.
        image = await read(app, ctx, lookup)
        left_out = ""
        if image.missing:
            left_out = f" Left out (missing): {', '.join(image.missing)}."
        retry = assembly_views.Pending.retry_after
        if not isinstance(image.result, assembly_views.Pending):
            # Pruned just now? Then look again, which redraws it.
            with contextlib.suppress(FileNotFoundError):
                data = await anyio.Path(image.result).read_bytes()
                data = await anyio.to_thread.run_sync(_fit, data)
                return [Image(data=data, format="png"), f"{caption}{left_out}"]
        if time.monotonic() + retry > deadline:
            return [f"The picture is being drawn: ask again in {retry} s.{left_out}"]
        await anyio.sleep(retry)


def register(tool: Callable, app: FastAPI) -> None:
    @tool("Find models, newest change first. page_size is at most 100.", read_only=True)
    async def search_models(
        ctx: Context,
        q: str | None = None,
        tag: str | None = None,
        category_id: int | None = None,
        mine: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> LibraryModelPage:
        return await read(
            app,
            ctx,
            lambda db, s, a: library_ops.list_models(
                db,
                s,
                a,
                q=q,
                tag=tag,
                category_id=category_id,
                mine=mine,
                page=page,
                page_size=page_size,
            ),
        )

    @tool(
        "One model, with current_version_id. You can change it only if editable is true.",
        read_only=True,
    )
    async def get_model(ctx: Context, model_id: int) -> LibraryModelDetail:
        return await read(app, ctx, lambda db, s, a: library_ops.get_model(db, s, a, model_id))

    @tool("A model's versions; is_current marks the only writable one.", read_only=True)
    async def list_versions(ctx: Context, model_id: int) -> list[VersionOut]:
        return await read(app, ctx, lambda db, s, a: library_ops.list_versions(db, s, a, model_id))

    @tool(
        "A version's files (id, path, size, hash, design_source) and their conversion state. "
        "Poll this after uploading.",
        read_only=True,
    )
    async def get_version(ctx: Context, version_id: int) -> VersionDetail:
        return await read(app, ctx, lambda db, s, a: library_ops.get_version(db, s, a, version_id))

    @tool("Category ids and names.", read_only=True)
    async def list_categories(ctx: Context) -> list[NamedOut]:
        return await read(app, ctx, library_ops.list_categories)

    @tool("Existing tags.", read_only=True)
    async def list_tags(ctx: Context) -> list[NamedOut]:
        return await read(app, ctx, library_ops.list_tags)

    @tool(
        "The parts inside a file. Use a part's key as ref.part in an assembly. "
        "If status is pending, try again shortly.",
        read_only=True,
    )
    async def get_parts(ctx: Context, file_id: int) -> FilePartsOut:
        return await read(app, ctx, lambda db, s, a: assemblies.get_file_parts(db, s, a, file_id))

    @tool(
        "A version's assembly: components, placements, saved exploded views, and its version "
        "number for set_assembly. Error code no_assembly means there is none yet.",
        read_only=True,
    )
    async def get_assembly(ctx: Context, version_id: int) -> AssemblyOut:
        return await read(app, ctx, lambda db, s, a: assemblies.get_assembly(db, s, a, version_id))

    @tool(
        "A picture of a version's assembly, seen from the front right and above: assembled, "
        "or with view (a view id from get_assembly) fully exploded. Use it to check an "
        "assembly. Components it had to leave out are named. If it is still being drawn, "
        "call again after the time given.",
        read_only=True,
        structured=False,
    )
    async def get_assembly_image(ctx: Context, version_id: int, view: str | None = None) -> list:
        state = f"view {view}, exploded" if view else "assembled"
        return await _picture(
            app,
            ctx,
            lambda db, s, a: assembly_views.lookup(db, s, a, version_id, view),
            f"Assembly {state}.",
        )

    @tool(
        "The picture of one action of an assembly guide (an action id from get_assembly_guide): "
        "what it adds or moves is highlighted where it starts, with arrows to where it goes; "
        "with end, the state after it. Use it to check a guide. Components it had to leave "
        "out are named. If it is still being drawn, call again after the time given.",
        read_only=True,
        structured=False,
    )
    async def get_guide_step_image(
        ctx: Context, version_id: int, action_id: str, end: bool = False
    ) -> list:
        return await _picture(
            app,
            ctx,
            lambda db, s, a: step_views.lookup(db, s, a, version_id, action_id, end),
            f"Action {action_id}, {'after' if end else 'at the start'}.",
        )

    @tool(
        "A version's assembly guide: notes, printed and bought parts, tools, steps, warnings, "
        "and its version number for set_assembly_guide. Error code no_guide means there is "
        "none yet.",
        read_only=True,
    )
    async def get_assembly_guide(ctx: Context, version_id: int) -> GuideOut:
        return await read(app, ctx, lambda db, s, a: guides.get_guide(db, s, a, version_id))

    @tool(
        "Search the shared hardware catalogue (screws, nuts, washers, inserts, standoffs, "
        "magnets, bearings), such as q='m3 8' or q='608'. Use an entry's id as hardware_id in "
        "a guide.",
        read_only=True,
    )
    async def find_hardware(
        ctx: Context, q: str | None = None, category: Category | None = None, page: int = 1
    ) -> HardwarePage:
        return await read(
            app, ctx, lambda db, s, a: hardware.search(db, q=q, category=category, page=page)
        )

    @tool(
        "The CAD design details of a file, with the version number for set_design_source.",
        read_only=True,
    )
    async def get_design_source(ctx: Context, file_id: int) -> DesignSourceOut:
        return await read(
            app, ctx, lambda db, s, a: design_sources.get_design_source(db, s, a, file_id)
        )

    @tool(
        "Create an empty model that you own. Search first to avoid a duplicate. Returns "
        "current_version_id to upload to.",
        idempotent=False,
    )
    async def create_model(
        ctx: Context, model: body_param(LibraryModelCreate)
    ) -> LibraryModelDetail:
        return await write(
            app,
            ctx,
            "create_model",
            lambda db, s, a: library_ops.create_model(
                db, s, a, assemblies.parse_body(LibraryModelCreate, model)
            ),
        )

    @tool(
        "Make a new version before uploading changed files: list them in replace_paths (they "
        "are left out of the new version; upload them to it). base_version_id is the current "
        "version. The old version stays as it is.",
        idempotent=False,
    )
    async def create_version(
        ctx: Context, model_id: int, new_version: body_param(VersionCreate)
    ) -> VersionCreated:
        return await write(
            app,
            ctx,
            "create_version",
            lambda db, s, a: library_ops.create_version(
                db, s, a, model_id, assemblies.parse_body(VersionCreate, new_version)
            ),
        )

    @tool(
        "Change a model's name, description, category, tags or metadata. Only the fields sent "
        "change; tags replaces the whole set. Call get_model first.",
        idempotent=True,
    )
    async def update_model(
        ctx: Context, model_id: int, changes: body_param(LibraryModelPatch)
    ) -> LibraryModelDetail:
        return await write(
            app,
            ctx,
            "update_model",
            lambda db, s, a: library_ops.update_model(
                db, s, a, model_id, assemblies.parse_body(LibraryModelPatch, changes)
            ),
        )

    @tool(
        "Replace the current version's whole assembly. Call get_assembly first and send "
        "everything you want to keep. expected_version is the version you read, 0 to create. "
        "Millimetres, Z up. accept_changed clears 'changed' warnings; use it only after "
        "checking those parts.",
        idempotent=True,
    )
    async def set_assembly(
        ctx: Context, version_id: int, assembly: body_param(AssemblyIn), expected_version: int
    ) -> AssemblyOut:
        return await write(
            app,
            ctx,
            "set_assembly",
            lambda db, s, a: assemblies.put_assembly(
                db, s, a, version_id, assembly, expected_version
            ),
        )

    @tool(
        "Save an assembly guide with its parts list, replacing the whole guide of the current "
        "version: call get_assembly_guide first. expected_version is the version you read, 0 "
        "to create. Parts point at files; actions name components of the assembly. Fix the "
        "returned warnings.",
        idempotent=True,
    )
    async def set_assembly_guide(
        ctx: Context, version_id: int, guide: body_param(GuideIn), expected_version: int
    ) -> GuideOut:
        return await write(
            app,
            ctx,
            "set_assembly_guide",
            lambda db, s, a: guides.put_guide(db, s, a, version_id, guide, expected_version),
        )

    @tool(
        "Mark a file as the CAD source of a design, replacing the whole record: call "
        "get_design_source first. expected_version is the version you read, 0 to create. "
        '{"marked": false} unmarks. The file is never touched and url is never fetched.',
        idempotent=True,
    )
    async def set_design_source(
        ctx: Context, file_id: int, design_source: body_param(DesignSourceIn), expected_version: int
    ) -> DesignSourceOut:
        return await write(
            app,
            ctx,
            "set_design_source",
            lambda db, s, a: design_sources.put_design_source(
                db, s, a, file_id, design_source, expected_version
            ),
        )

    @tool(
        "How to upload one NEW path to the current version: send the returned request with the "
        "file as the raw body. Where Authorization says <your key>, put your API key there. "
        "An existing path is refused: call "
        "create_version with replace_paths first. If the upload answers 409 'duplicate' "
        "(another model has the same bytes) and that is intended, add &allow_duplicate=true.",
        read_only=True,
    )
    async def get_upload_instructions(ctx: Context, version_id: int, path: str) -> UploadTransfer:
        state = request_state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> UploadTransfer:
            await library_ops.check_upload(db, actor, version_id, path)
            url = f"{state['mcp_origin']}{_API}/versions/{version_id}/files?path={quote(path)}"
            return UploadTransfer(
                method="PUT",
                url=url,
                headers={
                    "Authorization": _authorization(
                        state["mcp_auth"], settings, upload_target(version_id, path)
                    ),
                    "Content-Type": "application/octet-stream",
                },
                max_bytes=state["mcp_max_upload"],
            )

        return await write(app, ctx, "get_upload_instructions", build, audit=False)

    @tool(
        "How to download a file: send the returned request. Where Authorization says "
        "<your key>, put your API key there.",
        read_only=True,
    )
    async def get_download_url(ctx: Context, file_id: int) -> Transfer:
        state = request_state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> Transfer:
            await assemblies.live_file(db, actor, file_id)
            return Transfer(
                method="GET",
                url=f"{state['mcp_origin']}{_API}/files/{file_id}/content",
                headers={
                    "Authorization": _authorization(
                        state["mcp_auth"], settings, download_target(file_id)
                    )
                },
            )

        return await read(app, ctx, build)
