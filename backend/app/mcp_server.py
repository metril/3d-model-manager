"""MCP server for the library API, served statelessly at ``/mcp``.

A thin layer: every tool calls the same service as its REST route under
``/api/ext/v2/library`` and holds no rules of its own. Each HTTP request is
authenticated afresh, so a revoked or downgraded key stops working at once.
Nothing here prints, queues, controls printers or deletes, and no file bytes
pass through MCP.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

import anyio
from fastapi import FastAPI, HTTPException, status
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from PIL import Image as PILImage
from pydantic import BaseModel, WithJsonSchema
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app.api.deps import extract_credential
from app.api.ext_library import _CODES
from app.config import Settings, get_settings
from app.db import get_db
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
from app.services import assemblies, assembly_views, design_sources, key_auth, library_ops
from app.services.library_ops import Actor, OpError
from app.services.server_config import ServerConfig, get_server_config, public_origin

logger = logging.getLogger(__name__)

PATH = "/mcp"
MAX_BODY = 2 * 1024 * 1024
# How long get_assembly_image waits for a picture that is being drawn.
_IMAGE_WAIT_S = 20.0
# A larger PNG is scaled down, so that base64 keeps the answer under MAX_BODY.
_MAX_IMAGE = 1_400_000
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_PORTS = {"http": 80, "https": 443}
_API = "/api/ext/v2/library"
_KEY_PLACEHOLDER = "Bearer <your key>"

_INSTRUCTIONS = """\
A library of 3D-print models. Nothing here prints, deletes or overwrites.
Order: create_model, then upload each file (get_upload_instructions, then send the HTTP \
request yourself), then poll get_version until conversion.state is ready and conversion.parts \
is not pending, then set_assembly, then check it with get_assembly_image.
Frame and units: millimetres, Z up, as the files have them. Placements and moves are in that \
frame; rotation is a quaternion [x,y,z,w]; identity means "where the file has it".
To change a file: create_version with replace_paths and base_version_id BEFORE uploading, then \
upload those paths to the new version. Upload only the changed files.
Read before writing: set_assembly and set_design_source replace the whole record. Pass \
expected_version = the version you read, or 0 to create."""


class Transfer(BaseModel):
    """An HTTP request for the client to send itself."""

    method: str
    url: str
    headers: dict[str, str]


class UploadTransfer(Transfer):
    max_bytes: int


# -- plumbing -------------------------------------------------------------


def _inlined(schema: type[BaseModel]) -> dict:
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
        return {k: expand(v) for k, v in node.items()}

    return expand(root)


def _body(schema: type[BaseModel]) -> Any:
    """A request body: the client sees the REST schema, and the value reaches
    the service unchecked so that both APIs validate and refuse alike."""
    return Annotated[Any, WithJsonSchema(_inlined(schema))]


def _tool_error(exc: HTTPException) -> ToolError:
    error = {
        "status": exc.status_code,
        "code": getattr(exc, "code", None) or _CODES.get(exc.status_code, "error"),
        "detail": str(exc.detail),
    }
    if retry := (exc.headers or {}).get("Retry-After"):
        error["retry_after"] = int(retry)
    return ToolError(json.dumps(error))


@contextlib.asynccontextmanager
async def _session(app: FastAPI) -> AsyncIterator[tuple[AsyncSession, Settings]]:
    """The same providers as the REST routes, including test overrides."""
    settings = app.dependency_overrides.get(get_settings, get_settings)()
    provider = app.dependency_overrides.get(get_db, get_db)
    async with contextlib.asynccontextmanager(provider)() as db:
        yield db, settings


def _state(ctx: Context) -> dict[str, Any]:
    return ctx.request_context.request.scope["state"]


async def _audit(db: AsyncSession, auth: key_auth.KeyAuth, user_id: int, action: str, **extra):
    await key_auth.record_audit(
        db,
        user_id=user_id,
        key_id=auth.key.id,
        key_label=auth.key.label,
        action=action,
        path=PATH,
        **extra,
    )


type Op[T] = Callable[[AsyncSession, Settings, Actor], Awaitable[T]]


async def _read[T](app: FastAPI, ctx: Context, op: Op[T]) -> T:
    try:
        async with _session(app) as (db, settings):
            return await op(db, settings, library_ops.key_actor(_state(ctx)["mcp_auth"]))
    except HTTPException as exc:
        raise _tool_error(exc) from None


async def _write[T](app: FastAPI, ctx: Context, tool: str, op: Op[T], *, audit: bool = True) -> T:
    """``op`` with the write checks and audit rows of the REST routes."""
    auth: key_auth.KeyAuth = _state(ctx)["mcp_auth"]
    # A rollback expires the ORM rows the audit reads from.
    user_id = auth.ctx.user.id
    actor = None
    async with _session(app) as (db, settings):
        try:
            actor = library_ops.key_actor(auth)
            library_ops.require_write(actor)
            out = await op(db, settings, actor)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_403_FORBIDDEN:
                await db.rollback()
                await _audit(
                    db,
                    auth,
                    user_id,
                    "api_key:denied",
                    tool=tool,
                    reason=str(exc.detail),
                    model_id=actor.model_id if actor else None,
                )
            raise _tool_error(exc) from None
        if audit:
            await _audit(db, auth, user_id, "api_key:mcp", tool=tool, model_id=actor.model_id)
        return out


def _fit(png: bytes) -> bytes:
    while len(png) > _MAX_IMAGE:
        picture = PILImage.open(io.BytesIO(png))
        picture.thumbnail((picture.width * 3 // 4, picture.height * 3 // 4))
        out = io.BytesIO()
        picture.save(out, format="PNG")
        png = out.getvalue()
    return png


# -- tools ----------------------------------------------------------------


def build_server(app: FastAPI) -> MCPServer:
    mcp = MCPServer(
        "3d-model-manager",
        instructions=_INSTRUCTIONS,
        version=app.version,
        log_level=None,  # logging is already configured by the app
        subscriptions=False,  # no long-lived streams
    )

    def tool(
        description: str,
        *,
        read_only: bool = False,
        idempotent: bool | None = None,
        structured: bool | None = None,
    ):
        return mcp.tool(
            description=description,
            structured_output=structured,
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=False,
                idempotent_hint=True if read_only else idempotent,
                open_world_hint=False,
            ),
        )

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
        return await _read(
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
        return await _read(app, ctx, lambda db, s, a: library_ops.get_model(db, s, a, model_id))

    @tool("A model's versions; is_current marks the only writable one.", read_only=True)
    async def list_versions(ctx: Context, model_id: int) -> list[VersionOut]:
        return await _read(app, ctx, lambda db, s, a: library_ops.list_versions(db, s, a, model_id))

    @tool(
        "A version's files (id, path, size, hash, design_source) and their conversion state. "
        "Poll this after uploading.",
        read_only=True,
    )
    async def get_version(ctx: Context, version_id: int) -> VersionDetail:
        return await _read(app, ctx, lambda db, s, a: library_ops.get_version(db, s, a, version_id))

    @tool("Category ids and names.", read_only=True)
    async def list_categories(ctx: Context) -> list[NamedOut]:
        return await _read(app, ctx, library_ops.list_categories)

    @tool("Existing tags.", read_only=True)
    async def list_tags(ctx: Context) -> list[NamedOut]:
        return await _read(app, ctx, library_ops.list_tags)

    @tool(
        "The parts inside a file. Use a part's key as ref.part in an assembly. "
        "If status is pending, try again shortly.",
        read_only=True,
    )
    async def get_parts(ctx: Context, file_id: int) -> FilePartsOut:
        return await _read(app, ctx, lambda db, s, a: assemblies.get_file_parts(db, s, a, file_id))

    @tool(
        "A version's assembly: components, placements, saved exploded views, and its version "
        "number for set_assembly. Error code no_assembly means there is none yet.",
        read_only=True,
    )
    async def get_assembly(ctx: Context, version_id: int) -> AssemblyOut:
        return await _read(app, ctx, lambda db, s, a: assemblies.get_assembly(db, s, a, version_id))

    @tool(
        "A picture of a version's assembly, seen from the front right and above: assembled, "
        "or with view (a view id from get_assembly) fully exploded. Use it to check an "
        "assembly. Components it had to leave out are named. If it is still being drawn, "
        "call again after the time given.",
        read_only=True,
        structured=False,
    )
    async def get_assembly_image(ctx: Context, version_id: int, view: str | None = None) -> list:
        deadline = time.monotonic() + _IMAGE_WAIT_S
        while True:
            # A session per look: none is held while waiting.
            image = await _read(
                app,
                ctx,
                lambda db, s, a: assembly_views.lookup(db, s, a, version_id, view),
            )
            left_out = ""
            if image.missing:
                left_out = f" Left out (missing): {', '.join(image.missing)}."
            retry = assembly_views.Pending.retry_after
            if not isinstance(image.result, assembly_views.Pending):
                # Pruned just now? Then look again, which redraws it.
                with contextlib.suppress(FileNotFoundError):
                    data = await anyio.Path(image.result).read_bytes()
                    data = await anyio.to_thread.run_sync(_fit, data)
                    state = f"view {view}, exploded" if view else "assembled"
                    return [Image(data=data, format="png"), f"Assembly {state}.{left_out}"]
            if time.monotonic() + retry > deadline:
                return [f"The picture is being drawn: ask again in {retry} s.{left_out}"]
            await anyio.sleep(retry)

    @tool(
        "The CAD design details of a file, with the version number for set_design_source.",
        read_only=True,
    )
    async def get_design_source(ctx: Context, file_id: int) -> DesignSourceOut:
        return await _read(
            app, ctx, lambda db, s, a: design_sources.get_design_source(db, s, a, file_id)
        )

    @tool(
        "Create an empty model that you own. Search first to avoid a duplicate. Returns "
        "current_version_id to upload to.",
        idempotent=False,
    )
    async def create_model(ctx: Context, model: _body(LibraryModelCreate)) -> LibraryModelDetail:
        return await _write(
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
        ctx: Context, model_id: int, new_version: _body(VersionCreate)
    ) -> VersionCreated:
        return await _write(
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
        ctx: Context, model_id: int, changes: _body(LibraryModelPatch)
    ) -> LibraryModelDetail:
        return await _write(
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
        ctx: Context, version_id: int, assembly: _body(AssemblyIn), expected_version: int
    ) -> AssemblyOut:
        return await _write(
            app,
            ctx,
            "set_assembly",
            lambda db, s, a: assemblies.put_assembly(
                db, s, a, version_id, assembly, expected_version
            ),
        )

    @tool(
        "Mark a file as the CAD source of a design, replacing the whole record: call "
        "get_design_source first. expected_version is the version you read, 0 to create. "
        '{"marked": false} unmarks. The file is never touched and url is never fetched.',
        idempotent=True,
    )
    async def set_design_source(
        ctx: Context, file_id: int, design_source: _body(DesignSourceIn), expected_version: int
    ) -> DesignSourceOut:
        return await _write(
            app,
            ctx,
            "set_design_source",
            lambda db, s, a: design_sources.put_design_source(
                db, s, a, file_id, design_source, expected_version
            ),
        )

    @tool(
        "How to upload one NEW path to the current version: send the returned request with the "
        "file as the raw body and your own key. An existing path is refused: call "
        "create_version with replace_paths first. If the upload answers 409 'duplicate' "
        "(another model has the same bytes) and that is intended, add &allow_duplicate=true.",
        read_only=True,
    )
    async def get_upload_instructions(ctx: Context, version_id: int, path: str) -> UploadTransfer:
        state = _state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> UploadTransfer:
            await library_ops.check_upload(db, actor, version_id, path)
            url = f"{state['mcp_origin']}{_API}/versions/{version_id}/files?path={quote(path)}"
            return UploadTransfer(
                method="PUT",
                url=url,
                headers={
                    "Authorization": _KEY_PLACEHOLDER,
                    "Content-Type": "application/octet-stream",
                },
                max_bytes=state["mcp_max_upload"],
            )

        return await _write(app, ctx, "get_upload_instructions", build, audit=False)

    @tool(
        "How to download a file: send the returned request with your own key.",
        read_only=True,
    )
    async def get_download_url(ctx: Context, file_id: int) -> Transfer:
        state = _state(ctx)

        async def build(db: AsyncSession, settings: Settings, actor: Actor) -> Transfer:
            await assemblies.live_file(db, actor, file_id)
            return Transfer(
                method="GET",
                url=f"{state['mcp_origin']}{_API}/files/{file_id}/content",
                headers={"Authorization": _KEY_PLACEHOLDER},
            )

        return await _read(app, ctx, build)

    return mcp


# -- the endpoint ----------------------------------------------------------


def _netloc(url: str) -> tuple[str, str | None, int | None]:
    """``(scheme, host, port)`` with default ports filled in."""
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or _PORTS.get(parts.scheme)


def _refusal(headers: Headers, cfg: ServerConfig) -> tuple[int, str] | None:
    """Host, Origin and body size, in that order."""
    public = _netloc(cfg.public_url) if cfg.public_url else None
    if public:
        hosts = headers.getlist("host")
        try:
            host = urlsplit(f"//{hosts[0]}").hostname if len(hosts) == 1 else None
        except ValueError:
            host = None
        if host is None or (host != public[1] and host not in _LOOPBACK):
            return 421, "unexpected Host"
    for origin in headers.getlist("origin"):
        try:
            allowed = public is not None and _netloc(origin) == public
        except ValueError:
            allowed = False
        if not allowed:
            return 403, "Origin not allowed"
    # A body with no length is cut off by the SDK at the same size.
    length = headers.get("content-length", "")
    if length.isdecimal() and int(length) > MAX_BODY:
        return 413, "request body too large"
    return None


class McpEndpoint:
    """The ASGI app behind ``/mcp``: checks each request, then hands it to the
    SDK. ``run`` must be active (the app's lifespan)."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.server = build_server(app)
        self._handle: Callable[[Scope, Receive, Send], Awaitable[None]] | None = None

    @contextlib.asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        # A session manager runs only once, so each run gets a new one.
        self.server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            max_request_body_size=MAX_BODY,
            # Its host list is static; ``_refusal`` checks the live setting.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        manager = self.server.session_manager
        async with manager.run():
            self._handle = manager.handle_request
            try:
                yield
            finally:
                self._handle = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            state = await self._admit(Request(scope))
        except HTTPException as exc:
            code = getattr(exc, "code", None) or _CODES.get(exc.status_code, "error")
            body = {"detail": str(exc.detail), "code": code}
            await JSONResponse(body, exc.status_code, exc.headers)(scope, receive, send)
            return
        if self._handle is None:
            await JSONResponse({"detail": "not running"}, 503)(scope, receive, send)
            return
        scope.setdefault("state", {}).update(state)
        await self._handle(scope, receive, send)

    async def _admit(self, request: Request) -> dict[str, Any]:
        """Authenticate one request; no cookies, nothing kept between requests."""
        async with _session(self.app) as (db, settings):
            cfg = await get_server_config(db, settings)
            if refused := _refusal(request.headers, cfg):
                raise HTTPException(*refused)
            token = extract_credential(
                request.headers.get("authorization"), request.headers.get("x-api-key")
            )
            auth = await key_auth.authenticate(db, settings, token)
            try:
                library_ops.key_actor(auth)
            except OpError as exc:
                if request.method != "GET":
                    await _audit(db, auth, auth.ctx.user.id, "api_key:denied", reason=exc.detail)
                raise
            return {
                "mcp_auth": auth,
                "mcp_origin": public_origin(cfg, request),
                "mcp_max_upload": cfg.max_upload_bytes,
            }
