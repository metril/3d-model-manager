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

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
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
from app.services.ext_openapi import errors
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
                body |= getattr(exc, "extra", {})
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
    request.state.key_auth = auth  # for routes that check a second scope
    async with _acting(request, auth, db) as actor:
        yield actor


library_actor.x_scope = transfer_actor.x_scope = "library"  # read by services.ext_openapi

router = APIRouter(prefix="/ext/v2/library", tags=["Library"], route_class=LibraryRoute)

DB = Annotated[AsyncSession, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]
Key = Annotated[Actor, Depends(library_actor)]
TransferKey = Annotated[Actor, Depends(transfer_actor)]

ModelId = Annotated[int, Path(description="Model id.")]
VersionId = Annotated[int, Path(description="Version id.")]
FileId = Annotated[int, Path(description="File id.")]

_NO_MODEL = "No such model."
_NOT_OWNER = "Only the model's creator can change it."


def _example(value: dict) -> dict:
    return {"requestBody": {"content": {"application/json": {"example": value}}}}


@router.get(
    "/models",
    response_model=LibraryModelPage,
    summary="Search models",
    description="Lists models, newest changes first, with optional filters.",
    response_description="One page of models and the total count.",
)
async def list_models(
    db: DB,
    settings: Config,
    actor: Key,
    q: Annotated[str | None, Query(description="Search text.")] = None,
    tag: Annotated[str | None, Query(description="Only models with this tag.")] = None,
    category_id: Annotated[int | None, Query(description="Only this category.")] = None,
    mine: Annotated[bool, Query(description="Only models you created.")] = False,
    page: Annotated[int, Query(description="Page number, from 1.")] = 1,
    page_size: Annotated[int, Query(description="Models per page, up to 100.")] = 50,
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


@router.post(
    "/models",
    status_code=status.HTTP_201_CREATED,
    response_model=LibraryModelDetail,
    summary="Create a model",
    description="Creates a model you own, with optional category, tags and metadata.",
    response_description="The new model.",
    openapi_extra=_example(
        {"name": "Desk hook", "description": "For headphones", "tags": ["desk"]}
    ),
)
async def create_model(payload: LibraryModelCreate, db: DB, settings: Config, actor: Key):
    return await library_ops.create_model(db, settings, actor, payload)


@router.get(
    "/models/{model_id}",
    response_model=LibraryModelDetail,
    summary="Get a model",
    description="One model with its category, tags and metadata.",
    response_description="The model.",
    responses=errors({404: _NO_MODEL}),
)
async def get_model(model_id: ModelId, db: DB, settings: Config, actor: Key):
    return await library_ops.get_model(db, settings, actor, model_id)


@router.patch(
    "/models/{model_id}",
    response_model=LibraryModelDetail,
    summary="Change a model",
    description="Changes only the fields sent. `tags` replaces the model's tags.",
    response_description="The changed model.",
    responses=errors({403: _NOT_OWNER, 404: _NO_MODEL}),
    openapi_extra=_example({"description": "Fits a 25 mm desk", "tags": ["desk", "audio"]}),
)
async def update_model(
    model_id: ModelId, payload: LibraryModelPatch, db: DB, settings: Config, actor: Key
):
    return await library_ops.update_model(db, settings, actor, model_id, payload)


@router.get(
    "/models/{model_id}/versions",
    response_model=list[VersionOut],
    summary="List versions",
    description="The versions of a model. Only the current one can be written to.",
    response_description="The versions.",
    responses=errors({404: _NO_MODEL}),
)
async def list_versions(model_id: ModelId, db: DB, settings: Config, actor: Key):
    return await library_ops.list_versions(db, settings, actor, model_id)


@router.post(
    "/models/{model_id}/versions",
    status_code=status.HTTP_201_CREATED,
    response_model=VersionCreated,
    summary="Create a version",
    description="Creates the next version from the current one. To change a file, name its path "
    "in `replace_paths` and then upload it to the new version.",
    response_description="The new version and the paths waiting for an upload.",
    responses=errors(
        {
            403: _NOT_OWNER,
            404: _NO_MODEL,
            409: "The base is not the current version, a file is in use, or files are still "
            "being stored (see Retry-After).",
        }
    ),
    openapi_extra=_example({"base_version_id": 12, "replace_paths": ["lid.stl"]}),
)
async def create_version(
    model_id: ModelId, payload: VersionCreate, db: DB, settings: Config, actor: Key
):
    return await library_ops.create_version(db, settings, actor, model_id, payload)


@router.get(
    "/versions/{version_id}",
    response_model=VersionDetail,
    summary="Get a version",
    description="The files of a version and their conversion state.",
    response_description="The version.",
    responses=errors({404: "No such version."}),
)
async def get_version(version_id: VersionId, db: DB, settings: Config, actor: Key):
    return await library_ops.get_version(db, settings, actor, version_id)


@router.put(
    "/versions/{version_id}/files",
    status_code=status.HTTP_201_CREATED,
    response_model=LibraryUploadOut,
    summary="Upload a new file",
    description="Send the file as the raw body. It adds a new path to the current version and "
    "never overwrites.",
    response_description="The stored file.",
    responses=errors(
        {
            400: "The body is empty.",
            403: _NOT_OWNER,
            404: "No such version.",
            409: "The path exists, the version is not current, or the same content is already "
            "in the library (send allow_duplicate=true).",
            413: "The file is too large.",
            503: "The upload could not be stored or queued. Retry.",
        }
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"format": "binary"}}},
        }
    },
)
async def upload_file(
    version_id: VersionId,
    path: Annotated[str, Query(description="Path of the file inside the version.")],
    request: Request,
    db: DB,
    settings: Config,
    actor: TransferKey,
    allow_duplicate: Annotated[
        bool, Query(description="Store it even if the library already has this content.")
    ] = False,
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


@router.get(
    "/files/{file_id}/content",
    response_class=StreamingResponse,
    summary="Download a file",
    description="The file as it was uploaded.",
    responses={
        200: {"description": "The file.", "content": {"application/octet-stream": {}}},
        **errors({404: "No such file.", 409: "Still being processed. See Retry-After."}),
    },
)
async def download_file(file_id: FileId, db: DB, settings: Config, actor: TransferKey):
    return await library_ops.download_file(db, settings, actor, file_id)


@router.get(
    "/categories",
    response_model=list[NamedOut],
    summary="List categories",
    description="The categories a model can be put in.",
    response_description="The categories.",
)
async def list_categories(db: DB, settings: Config, actor: Key):
    return await library_ops.list_categories(db, settings, actor)


@router.get(
    "/tags",
    response_model=list[NamedOut],
    summary="List tags",
    description="The tags in use.",
    response_description="The tags.",
)
async def list_tags(db: DB, settings: Config, actor: Key):
    return await library_ops.list_tags(db, settings, actor)
