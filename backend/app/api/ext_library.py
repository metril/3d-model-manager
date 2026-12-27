"""``/api/ext/v2/library`` -- models, versions and files for keys with the
``library`` scope. Routes only translate HTTP; the rules are in
``app.services.library_ops``. Errors are ``{"detail": str, "code": str}``.

Nothing here prints, queues, slices, controls, deletes, purges, archives,
replaces a file or merges tags.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.ext_library import (
    LibraryModelCreate,
    LibraryModelDetail,
    LibraryModelPage,
    LibraryModelPatch,
    LibraryUploadOut,
    NamedOut,
    VersionCreate,
    VersionCreated,
    VersionDetail,
    VersionOut,
)
from app.schemas.uploads import DuplicateUploadOut
from app.services import library_ops, transfer_tickets
from app.services.key_auth import KeyAuth, audit, record_audit, require_key
from app.services.library_ops import Actor, OpError

_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    408: "timeout",
    409: "conflict",
    413: "too_large",
    422: "invalid",
    429: "rate_limited",
    503: "unavailable",
}


class LibraryRoute(APIRoute):
    """Gives every error of a library route the ``{detail, code}`` shape.

    The error is answered here, inside FastAPI's dependency stack, so yield
    dependencies never see it raised: it is left in ``request.state.error``."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def shaped(request: Request) -> Response:
            try:
                return await handle(request)
            except HTTPException as exc:
                request.state.error = exc
                code = getattr(exc, "code", None) or _CODES.get(exc.status_code, "error")
                body = {"detail": str(exc.detail), "code": code}
                if errors := getattr(exc, "errors", None):
                    body["errors"] = errors
                return JSONResponse(body, exc.status_code, exc.headers)
            except RequestValidationError as exc:
                request.state.error = exc
                errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
                detail = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors)
                return JSONResponse(
                    {"detail": detail, "code": "invalid", "errors": errors},
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                )

        return shaped


@contextlib.asynccontextmanager
async def _acting(request: Request, auth: KeyAuth, db: AsyncSession) -> AsyncIterator[Actor]:
    """``auth`` as an ``Actor``; audits the outcome of every non-read call."""
    try:
        actor = library_ops.key_actor(auth)
        if request.method not in ("GET", "HEAD"):
            library_ops.require_write(actor)
    except OpError as exc:
        await audit(db, request, auth, "api_key:denied", reason=exc.detail)
        raise
    # A rollback expires the ORM rows the audit reads from.
    key_id, label, user_id, kind = auth.key.id, auth.key.label, actor.user_id, auth.kind
    yield actor
    error = getattr(request.state, "error", None)
    if error is None:
        await audit(db, request, auth, f"api_key:{request.method.lower()}", model_id=actor.model_id)
    elif getattr(
        error, "status_code", None
    ) == status.HTTP_403_FORBIDDEN and request.method not in ("GET", "HEAD"):
        await db.rollback()
        await record_audit(
            db,
            user_id=user_id,
            key_id=key_id,
            key_label=label,
            action="api_key:denied",
            path=request.url.path,
            kind=kind,
            reason=str(error.detail),
            model_id=actor.model_id,
        )


async def library_actor(
    request: Request,
    auth: KeyAuth = Depends(require_key),
    db: AsyncSession = Depends(get_db),
) -> AsyncIterator[Actor]:
    async with _acting(request, auth, db) as actor:
        yield actor


async def transfer_actor(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AsyncIterator[Actor]:
    """``library_actor`` that also takes a connection's transfer ticket: for
    the upload and download routes only."""
    scheme, _, token = (authorization or "").partition(" ")
    if not x_api_key and scheme.lower() == "bearer" and token.startswith(transfer_tickets.PREFIX):
        auth = await transfer_tickets.authenticate(db, settings, request, token)
    else:
        auth = await require_key(request, response, authorization, x_api_key, db, settings)
    async with _acting(request, auth, db) as actor:
        yield actor


router = APIRouter(prefix="/ext/v2/library", tags=["library"], route_class=LibraryRoute)

DB = Annotated[AsyncSession, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]
Key = Annotated[Actor, Depends(library_actor)]
TransferKey = Annotated[Actor, Depends(transfer_actor)]


@router.get("/models", response_model=LibraryModelPage)
async def list_models(
    db: DB,
    settings: Config,
    actor: Key,
    q: str | None = None,
    tag: str | None = None,
    category_id: int | None = None,
    mine: bool = False,
    page: int = 1,
    page_size: int = 50,
):
    return await library_ops.list_models(
        db,
        settings,
        actor,
        q=q,
        tag=tag,
        category_id=category_id,
        mine=mine,
        page=page,
        page_size=page_size,
    )


@router.post("/models", status_code=status.HTTP_201_CREATED, response_model=LibraryModelDetail)
async def create_model(payload: LibraryModelCreate, db: DB, settings: Config, actor: Key):
    return await library_ops.create_model(db, settings, actor, payload)


@router.get("/models/{model_id}", response_model=LibraryModelDetail)
async def get_model(model_id: int, db: DB, settings: Config, actor: Key):
    return await library_ops.get_model(db, settings, actor, model_id)


@router.patch("/models/{model_id}", response_model=LibraryModelDetail)
async def update_model(
    model_id: int, payload: LibraryModelPatch, db: DB, settings: Config, actor: Key
):
    return await library_ops.update_model(db, settings, actor, model_id, payload)


@router.get("/models/{model_id}/versions", response_model=list[VersionOut])
async def list_versions(model_id: int, db: DB, settings: Config, actor: Key):
    return await library_ops.list_versions(db, settings, actor, model_id)


@router.post(
    "/models/{model_id}/versions",
    status_code=status.HTTP_201_CREATED,
    response_model=VersionCreated,
)
async def create_version(
    model_id: int, payload: VersionCreate, db: DB, settings: Config, actor: Key
):
    return await library_ops.create_version(db, settings, actor, model_id, payload)


@router.get("/versions/{version_id}", response_model=VersionDetail)
async def get_version(version_id: int, db: DB, settings: Config, actor: Key):
    return await library_ops.get_version(db, settings, actor, version_id)


@router.put(
    "/versions/{version_id}/files",
    status_code=status.HTTP_201_CREATED,
    response_model=LibraryUploadOut,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"format": "binary"}}},
        }
    },
)
async def upload_file(
    version_id: int,
    path: str,
    request: Request,
    db: DB,
    settings: Config,
    actor: TransferKey,
    allow_duplicate: bool = False,
):
    if "replace" in request.query_params:
        raise OpError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid",
            "replace is not supported: create a new version with replace_paths",
        )
    result = await library_ops.upload_file(
        db, settings, actor, version_id, path, request, allow_duplicate=allow_duplicate
    )
    if isinstance(result, DuplicateUploadOut):
        # Not an accepted call, for the audit log.
        request.state.error = OpError(status.HTTP_409_CONFLICT, "duplicate", result.detail)
        return JSONResponse({**result.model_dump(), "code": "duplicate"}, status.HTTP_409_CONFLICT)
    return result


@router.get("/files/{file_id}/content", response_class=StreamingResponse)
async def download_file(file_id: int, db: DB, settings: Config, actor: TransferKey):
    return await library_ops.download_file(db, settings, actor, file_id)


@router.get("/categories", response_model=list[NamedOut])
async def list_categories(db: DB, settings: Config, actor: Key):
    return await library_ops.list_categories(db, settings, actor)


@router.get("/tags", response_model=list[NamedOut])
async def list_tags(db: DB, settings: Config, actor: Key):
    return await library_ops.list_tags(db, settings, actor)
