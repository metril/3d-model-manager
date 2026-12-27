"""``/api/ext/v2`` -- the scoped API-key surface (remote control / automation).

Auth: ``X-API-Key: <key>`` or ``Authorization: Bearer <key>`` carrying a scoped
key minted via ``POST /settings/api-keys``. Legacy browser-extension tokens
(no scopes) are refused here, and scoped keys are refused on ``/ext`` v1.

A key acts as its creator with permissions capped to ``owner perms & scope
perms`` (never ``admin``/``settings:write``), optionally restricted to a
printer allowlist, and is rate-limited per key. Every mutating call is
audit-logged. Handlers are the session API's own, called with the key's
capped ``AuthContext``, so validation, capability gating and refuse-while-
printing behave exactly as in the UI.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import blobs as blobs_api
from app.api import models as models_api
from app.api import printer_control
from app.api import printers as printers_api
from app.api import queue as queue_api
from app.api import revisions as revisions_api
from app.api import slice_jobs as slice_api
from app.api import uploads as uploads_api
from app.api.deps import get_storage_backend
from app.config import Settings, get_settings
from app.db import get_db
from app.models import Printer, PrintJob
from app.models.enums import BlobFormat
from app.models.library import Blob, File, Model, PrintQueueEntry
from app.printers.bambu import ECHO_HOLD_S
from app.schemas.imports import ImportCreate, ImportOut
from app.schemas.library import ModelCreate, RevisionCreate
from app.schemas.printers import (
    CameraUrlsOut,
    PrinterOut,
    PrinterStatusOut,
    PrintJobOut,
    PrintRequest,
)
from app.schemas.queue import QueueEnqueueIn, QueueReorderIn
from app.schemas.slicing import SliceJobIn
from app.services import api_tokens, camera_http, derivatives, ext_openapi, library
from app.services import queue as queue_service
from app.services import slice_jobs as slice_service
from app.services.app_config import get_app_config
from app.services.ext_openapi import errors
from app.services.key_auth import KeyAuth, require_key
from app.services.key_auth import audit as _audit
from app.services.printer_status import active_job_rows

router = APIRouter(prefix="/ext/v2")

# Control commands a key may issue through the command bus (generic
# ``gcode``/``jog``/``extrude``/AMS/k-profile/firmware stay session-only).
CONTROL_COMMANDS: dict[str, str] = {
    "temperature": "set_temperature",
    "fan": "set_fan",
    "light": "set_light",
    "speed": "set_speed",
    "home": "home",
    "airduct": "set_airduct",
    "clear-hms": "clear_hms",
}


def need(scope: Literal["read", "control", "queue", "upload"]):
    """Dependency: the key must carry ``scope`` AND its owner must still hold
    the permissions that scope exercises."""
    required = api_tokens.SCOPE_PERMS[scope]

    async def dep(
        request: Request,
        auth: KeyAuth = Depends(require_key),
        db: AsyncSession = Depends(get_db),
    ) -> AsyncIterator[KeyAuth]:
        if scope not in (auth.key.scopes or []):
            await _audit(db, request, auth, "api_key:denied", reason=f"missing scope: {scope}")
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing scope: {scope}")
        if not required <= auth.ctx.perms:
            await _audit(db, request, auth, "api_key:denied", reason="owner lacks permission")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "key owner lacks the permission")
        # Audit only after the handler succeeded (a rejected/failed call is
        # not recorded as an accepted one).
        yield auth
        await _audit(db, request, auth, f"api_key:{request.method.lower()}")

    dep.x_scope = scope  # read by services.ext_openapi
    return dep


_BODY = Body(default_factory=dict)
_READ = need("read")
_CONTROL = need("control")
_QUEUE = need("queue")
_UPLOAD = need("upload")

PrinterId = Annotated[int, Path(description="Printer id.")]
ModelId = Annotated[int, Path(description="Model id.")]
EntryId = Annotated[int, Path(description="Queue entry id.")]

_NO_PRINTER = "No such printer, or it is not in the key's printer list."
_NO_ENTRY = "No such queue entry."
_NOT_YOURS = "The key lacks the scope or permission, or the %s is someone else's."


def _example(value: dict) -> dict:
    return {"requestBody": {"content": {"application/json": {"example": value}}}}


class ControlBody(BaseModel):
    """Documents the body of ``control``; the command bus validates it."""

    target: Literal["nozzle", "bed", "chamber"] | None = Field(
        None, description="temperature: which heater."
    )
    value: int | None = Field(None, description="temperature: degrees C.")
    fan: Literal["part", "aux", "chamber"] | None = Field(None, description="fan: which fan.")
    pct: int | None = Field(None, ge=0, le=100, description="fan: speed in percent.")
    on: bool | None = Field(None, description="light: on or off.")
    level: int | None = Field(None, ge=1, le=4, description="speed: level 1 to 4.")
    mode: Literal["cooling", "heating"] | None = Field(None, description="airduct: the mode.")


def _visible(auth: KeyAuth, printer_id: int) -> None:
    """404 for a printer outside the key's reach (ids stay unenumerable)."""
    if printer_id not in auth.ctx.printer_acl:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")


def _own_or_admin(auth: KeyAuth, created_by: int | None) -> None:
    if auth.owner_admin or (created_by is not None and created_by == auth.ctx.user.id):
        return
    raise HTTPException(status.HTTP_403_FORBIDDEN, "only the creator or an admin can change this")


# -- meta ---------------------------------------------------------------------


@router.get("/openapi.json", include_in_schema=False)
async def openapi_document(request: Request) -> dict:
    """Public, like the app's own ``/openapi.json``."""
    return ext_openapi.cached(request.app)


@router.get(
    "/ping",
    tags=["Key"],
    summary="Check the key",
    description="Works with any key. Shows its scopes, printer list and expiry.",
    response_description="The key.",
)
async def ping(auth: KeyAuth = Depends(require_key)) -> dict:
    k = auth.key
    return {
        "ok": True,
        "echo_hold_s": ECHO_HOLD_S,
        "key": {
            "id": k.id,
            "label": k.label,
            "scopes": k.scopes,
            "printer_ids": k.printer_ids,
            "expires_at": k.expires_at,
        },
    }


# -- printers: status (read) + control ----------------------------------------


@router.get(
    "/printers",
    response_model=list[PrinterOut],
    tags=["Printers"],
    summary="List printers",
    description="The printers this key can reach.",
    response_description="The printers.",
)
async def list_printers(
    db: AsyncSession = Depends(get_db), auth: KeyAuth = Depends(_READ)
) -> list[PrinterOut]:
    ids = set(auth.ctx.printer_acl)
    rows = (
        (await db.execute(select(Printer).where(Printer.id.in_(ids)).order_by(Printer.id)))
        .scalars()
        .all()
        if ids
        else []
    )
    return [PrinterOut.from_model(p) for p in rows]


@router.get(
    "/printers/{printer_id}/status",
    response_model=PrinterStatusOut,
    tags=["Printers"],
    summary="Get live status",
    description="Temperatures, progress, AMS and the current job.",
    response_description="The status.",
    responses=errors({404: _NO_PRINTER}),
)
async def printer_status(
    printer_id: PrinterId,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
):
    _visible(auth, printer_id)
    return await printers_api.printer_status(printer_id, db, settings, auth.ctx)


# -- printers: camera + plate thumbnail (read) --------------------------------


def _camera_access(auth: KeyAuth, printer_id: int) -> None:
    """Allowlist 404, then the session camera routes' bar: the key owner
    needs per-printer print access (a read scope alone is not enough)."""
    _visible(auth, printer_id)
    if not auth.ctx.printer_acl[printer_id].can_print:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "printer access denied")


async def _camera_options(db: AsyncSession, settings: Settings, printer_id: int) -> dict:
    """Printer ``options`` (rotation etc.) for a camera route; 503 while the
    printer integration is off, 404 for an unknown printer."""
    if not (await get_app_config(db, settings)).printer_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "printer integration is disabled")
    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
    return dict(printer.options or {})


@router.get(
    "/printers/{printer_id}/camera/snapshot",
    response_class=Response,
    tags=["Printers"],
    summary="Get one camera picture",
    description="The current frame. Needs print access to the printer.",
    responses={
        200: {"description": "A JPEG picture.", "content": {"image/jpeg": {}}},
        **errors(
            {
                403: "The key's owner has no print access to this printer.",
                404: "No such printer, or it has no supported camera.",
                503: "The camera is warming up (see Retry-After), or printers are turned off.",
            }
        ),
    },
)
async def camera_snapshot(
    printer_id: PrinterId,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
) -> Response:
    _camera_access(auth, printer_id)
    options = await _camera_options(db, settings, printer_id)
    return await camera_http.snapshot_response(settings, printer_id, options)


@router.get(
    "/printers/{printer_id}/camera/stream",
    response_class=StreamingResponse,
    tags=["Printers"],
    summary="Watch the camera",
    description="A live MJPEG stream. Needs print access to the printer.",
    responses={
        200: {"description": "The stream.", "content": {"multipart/x-mixed-replace": {}}},
        **errors(
            {
                403: "The key's owner has no print access to this printer.",
                404: "No such printer, or it has no supported camera.",
                503: "Printers are turned off.",
            }
        ),
    },
)
async def camera_stream(
    printer_id: PrinterId,
    fps: int | None = Query(
        default=None, ge=1, le=camera_http.MAX_FPS, description="Frames per second."
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
) -> StreamingResponse:
    _camera_access(auth, printer_id)
    options = await _camera_options(db, settings, printer_id)
    # Release the pooled connection now: the stream outlives the request.
    await db.close()
    return await camera_http.stream_response(settings, printer_id, options, fps)


@router.post(
    "/printers/{printer_id}/camera/token",
    response_model=CameraUrlsOut,
    tags=["Printers"],
    summary="Get camera links",
    description="Short-lived stream and snapshot links that need no key, for an image tag.",
    response_description="The stream and snapshot links and when they stop working.",
    responses=errors(
        {403: "The key's owner has no print access to this printer.", 404: _NO_PRINTER}
    ),
)
async def camera_token(
    printer_id: PrinterId,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
) -> CameraUrlsOut:
    """Signed, short-lived stream/snapshot URLs for a cookie-less ``<img>``."""
    _camera_access(auth, printer_id)
    return await printers_api.mint_camera_token(printer_id, db, settings, auth.ctx)


@router.get(
    "/printers/{printer_id}/thumbnail",
    response_class=Response,
    tags=["Printers"],
    summary="Get the current plate picture",
    responses={
        200: {"description": "A PNG picture of the plate.", "content": {"image/png": {}}},
        **errors(
            {304: "Not modified.", 404: "No such printer, or no picture for the current job."}
        ),
    },
)
async def printer_thumbnail(
    printer_id: PrinterId,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
) -> Response:
    """Plate image of the printer's in-flight job; 404 when it has none."""
    _visible(auth, printer_id)
    row = (await active_job_rows(db, [printer_id])).get(printer_id)
    if row is None or row[2] is None or not row[2].rel_path.lower().endswith(".3mf"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no print thumbnail")
    job, _model, file = row
    plate = job.plate if job.plate and job.plate > 0 else 1
    return await blobs_api._conditional_file_response(
        request,
        derivatives.plate_thumb_path(settings, file.blob_hash, plate),
        f"{file.blob_hash}:plate{plate}",
        "image/png",
        cache_control="private, no-cache",
        missing_detail="plate thumbnail not found",
    )


# -- print jobs (read) + direct print (queue) ---------------------------------


@router.get(
    "/print-jobs",
    response_model=list[PrintJobOut],
    tags=["Printers"],
    summary="List print jobs",
    description="Print history of the printers this key can reach, newest first.",
    response_description="The jobs.",
    responses=errors({404: _NO_PRINTER}),
)
async def list_print_jobs(
    printer_id: int | None = Query(default=None, description="Only this printer."),
    limit: int = Query(50, ge=1, le=200, description="Jobs to return."),
    offset: int = Query(0, ge=0, description="Jobs to skip."),
    db: AsyncSession = Depends(get_db),
    auth: KeyAuth = Depends(_READ),
) -> list[PrintJobOut]:
    if printer_id is not None:
        _visible(auth, printer_id)
    ids = {printer_id} if printer_id is not None else set(auth.ctx.printer_acl)
    if not ids:
        return []
    stmt = (
        select(PrintJob)
        .where(PrintJob.printer_id.in_(ids), PrintJob.archive_dismissed_at.is_(None))
        .order_by(PrintJob.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [PrintJobOut.from_model(j) for j in (await db.scalars(stmt)).all()]


@router.post(
    "/printers/{printer_id}/print",
    status_code=status.HTTP_201_CREATED,
    response_model=PrintJobOut,
    tags=["Printers"],
    summary="Start a print",
    description="Sends a sliced file to a printer. When the queue must be used, this answers "
    "409 queue_required.",
    response_description="The new print job.",
    responses=errors(
        {
            404: "No such printer or file.",
            409: "The printer is not ready, is disabled, or the print is held.",
            503: "The print could not be queued. Retry.",
        }
    ),
    openapi_extra=_example({"file_id": 42, "plate": 1, "use_ams": False}),
)
async def start_print(
    printer_id: PrinterId,
    payload: PrintRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_QUEUE),
) -> PrintJobOut:
    _visible(auth, printer_id)
    auth.ctx.require_printer(printer_id, "print")
    try:
        return await printers_api.start_print(printer_id, payload, db, settings, auth.ctx)
    except HTTPException as exc:
        # This API's 409s carry a plain string (e.g. `queue_required`); keep the
        # hold's machine code as that string instead of the object detail.
        if isinstance(exc.detail, dict) and exc.detail.get("code"):
            raise HTTPException(exc.status_code, exc.detail["code"]) from exc
        raise


async def _command(
    db: AsyncSession,
    settings: Settings,
    auth: KeyAuth,
    printer_id: int,
    command: str,
    body: dict | None,
) -> JSONResponse:
    _visible(auth, printer_id)
    auth.ctx.require_printer(printer_id, "control")
    printer = await printers_api._get_enabled_or_404(db, printer_id)
    if not await printers_api._is_online(settings, printer_id):
        return JSONResponse({"code": "offline", "detail": "printer is offline"}, status_code=409)
    return await printer_control.run_command(
        db,
        settings,
        auth.ctx,
        printer,
        command,
        body,
        audit_extra={"api_key_id": auth.key.id},
    )


def _simple(command: str):
    async def endpoint(
        printer_id: PrinterId,
        db: AsyncSession = Depends(get_db),
        settings: Settings = Depends(get_settings),
        auth: KeyAuth = Depends(_CONTROL),
    ) -> JSONResponse:
        return await _command(db, settings, auth, printer_id, command, {})

    endpoint.__name__ = f"key_{command}"
    return endpoint


_PENDING = "Sent, but the printer has not answered yet."
_COMMAND_ERRORS = errors(
    {
        202: _PENDING,
        404: _NO_PRINTER,
        409: "The printer is offline or refuses in its state.",
        502: "The printer reported an error.",
        504: "The printer did not answer in time.",
    }
)

for _cmd in ("pause", "resume", "stop"):
    router.add_api_route(
        f"/printers/{{printer_id}}/{_cmd}",
        _simple(_cmd),
        methods=["POST"],
        tags=["Printers"],
        summary=f"{_cmd.title()} the print",
        description=f"{_cmd.title()}s the running print.",
        response_description="The printer accepted the command.",
        responses=_COMMAND_ERRORS,
    )


@router.post(
    "/printers/{printer_id}/control/{name}",
    tags=["Printers"],
    summary="Send a control",
    description="The body depends on the name:\n\n"
    '- `temperature`: `{"target": "nozzle" | "bed" | "chamber", "value": 60}`\n'
    '- `fan`: `{"fan": "part" | "aux" | "chamber", "pct": 50}`\n'
    '- `light`: `{"on": true}`\n'
    '- `speed`: `{"level": 2}` (1 to 4)\n'
    '- `airduct`: `{"mode": "cooling" | "heating"}`\n'
    "- `home`, `clear-hms`: no body",
    response_description="The printer accepted the command.",
    responses={
        **_COMMAND_ERRORS,
        **errors(
            {
                404: "No such printer or control name.",
                422: "A bad value, or something this printer model does not have.",
            }
        ),
    },
    openapi_extra=_example({"target": "bed", "value": 60}),
)
async def control(
    printer_id: PrinterId,
    name: Annotated[
        str,
        Path(
            description="temperature, fan, light, speed, airduct, home or clear-hms.",
            json_schema_extra={"enum": sorted(CONTROL_COMMANDS)},
        ),
    ],
    body: dict = _BODY,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_CONTROL),
) -> JSONResponse:
    command = CONTROL_COMMANDS.get(name)
    if command is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"unknown control {name!r}; one of {', '.join(sorted(CONTROL_COMMANDS))}",
        )
    return await _command(db, settings, auth, printer_id, command, body)


control.body_model = ControlBody  # read by services.ext_openapi


# -- queue --------------------------------------------------------------------


@router.get(
    "/queue",
    tags=["Queue and slicing"],
    summary="List the queue",
    description="Queue entries this key can see, in order.",
    response_description="The entries.",
)
async def list_queue(
    include_done: Annotated[bool, Query(description="Also show finished entries.")] = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_READ),
):

    out = await queue_service.list_queue(db, settings, auth.ctx, include_done=include_done)
    if auth.key.printer_ids:  # match _guard_entry: unassigned entries are not the key's
        uid = auth.ctx.user.id
        out = [
            e
            for e in out
            if e.printer_id is not None or (e.created_by is not None and e.created_by.id == uid)
        ]
    return out


@router.get(
    "/models/{model_id}/printables",
    tags=["Queue and slicing"],
    summary="List printable files",
    description="The sliced `.gcode.3mf` files of a model's current revision that can be queued "
    "without slicing, newest first. Files sliced by AI are left out.\n\n"
    "To queue one with `POST /api/ext/v2/queue`, send:\n\n"
    "- `file_id` from the element\n"
    "- `model_id`: this model\n"
    "- `plate` from the element (leave it out when null)\n"
    "- `printer_id`, if the key is limited to some printers",
    response_description="The sliced files.",
    responses=errors({404: "No such model."}),
)
async def model_printables(
    model_id: ModelId,
    db: AsyncSession = Depends(get_db),
    auth: KeyAuth = Depends(_READ),
) -> list[dict]:
    """Queue-eligible files of a model's current revision: already-sliced
    ``.gcode.3mf`` files (the only kind enqueueable without a slicer recipe).

    Each element maps straight into ``POST /ext/v2/queue``:
    ``{"file_id": el["file_id"], "model_id": <model_id>, "plate": el["plate"],
    "printer_id": <required when the key has a printer allowlist>}`` (the
    ``plate`` key may be omitted when null). ``kind`` is always ``"sliced"``.
    Files sliced by AI are left out: a person chooses those in the app.
    """
    model = await db.get(Model, model_id)
    if model is None or model.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"model {model_id} not found")
    if model.current_revision_id is None:
        return []
    rows = (
        await db.execute(
            select(File)
            .join(Blob, Blob.hash == File.blob_hash)
            .where(
                File.revision_id == model.current_revision_id,
                Blob.format == BlobFormat.GCODE_3MF,
                library.may_pick_automatically(),
            )
            .order_by(File.id.desc())  # newest first: a rename changes nothing
        )
    ).scalars()
    return [
        {"file_id": f.id, "name": f.rel_path.rsplit("/", 1)[-1], "kind": "sliced", "plate": None}
        for f in rows
    ]


@router.post(
    "/queue",
    status_code=status.HTTP_201_CREATED,
    tags=["Queue and slicing"],
    summary="Add to the queue",
    description="Queues a file, or a model.\n\n"
    "Without `file_id` only `model_id` is used: `printer_id`, `copies`, `plate` and the other "
    "print fields are ignored. A key limited to some printers must still send `printer_id`.",
    response_description="The new entry.",
    responses=errors(
        {
            200: "The model was already queued: the existing entry.",
            404: "No such model, file, printer or recipe.",
            409: "It cannot be queued in the current state.",
        }
    ),
    openapi_extra=_example({"model_id": 7, "file_id": 42, "plate": 1, "copies": 1}),
)
async def enqueue(
    payload: QueueEnqueueIn,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_QUEUE),
):
    if auth.key.printer_ids:
        if payload.printer_id is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "printer_id is required for a key with a printer allowlist",
            )
        _visible(auth, payload.printer_id)
    elif payload.printer_id is not None:
        _visible(auth, payload.printer_id)
    return await queue_api.enqueue(payload, response, db, settings, auth.ctx)


async def _guard_entry(db: AsyncSession, auth: KeyAuth, entry_id: int) -> None:
    entry = await db.get(PrintQueueEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"queue entry {entry_id} not found")
    for pid in (entry.printer_id, entry.assigned_printer_id):
        if pid is not None and pid not in auth.ctx.printer_acl:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"queue entry {entry_id} not found")
    if (
        auth.key.printer_ids
        and entry.printer_id is None
        and entry.created_by_user_id != auth.ctx.user.id  # same rule as list_queue
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"queue entry {entry_id} not found")
    _own_or_admin(auth, entry.created_by_user_id)


@router.patch(
    "/queue/{entry_id}",
    tags=["Queue and slicing"],
    summary="Change a queue entry",
    description="Moves, retargets or reschedules an entry you created (admins: any). Only the "
    "fields sent are applied.",
    response_description="The queue after the change.",
    responses=errors(
        {
            403: _NOT_YOURS % "entry",
            404: _NO_ENTRY,
            409: "The entry cannot be changed in its state.",
        }
    ),
    openapi_extra=_example({"position": 1}),
)
async def reorder(
    entry_id: EntryId,
    payload: QueueReorderIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_QUEUE),
):
    await _guard_entry(db, auth, entry_id)
    return await queue_service.update_entry(db, settings, entry_id, payload, auth.ctx)


@router.delete(
    "/queue/{entry_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Queue and slicing"],
    summary="Remove a queue entry",
    description="Removes an entry you created (admins: any).",
    response_description="Removed.",
    responses=errors(
        {
            403: _NOT_YOURS % "entry",
            404: _NO_ENTRY,
            409: "It is slicing or printing: cancel that first.",
        }
    ),
)
async def cancel(
    entry_id: EntryId,
    db: AsyncSession = Depends(get_db),
    auth: KeyAuth = Depends(_QUEUE),
) -> None:
    await _guard_entry(db, auth, entry_id)
    await queue_service.remove_entry(db, entry_id)


# -- slice-only jobs -----------------------------------------------------------


@router.post(
    "/files/{file_id}/slice",
    status_code=status.HTTP_201_CREATED,
    tags=["Queue and slicing"],
    summary="Slice a file",
    description="Starts a slice job on a file of your own model (admins: any model).",
    response_description="The slice job.",
    responses=errors(
        {
            403: _NOT_YOURS % "model",
            404: "No such file or recipe.",
            409: "The slicer is off, or the file does not fit.",
            503: "The slice job could not be queued. Retry.",
        }
    ),
    openapi_extra=_example({"recipe_id": 3, "plate": 1}),
)
async def start_slice(
    file_id: Annotated[int, Path(description="File id.")],
    payload: SliceJobIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_QUEUE),
):
    await slice_service.require_slice_access(
        db, file_id, user_id=auth.ctx.user.id, is_admin=auth.owner_admin
    )
    return await slice_service.create_job(db, settings, file_id, payload, auth.ctx.user.id)


@router.get(
    "/slice-jobs/{job_id}",
    tags=["Queue and slicing"],
    summary="Get a slice job",
    description="Progress and result of a slice job.",
    response_description="The slice job.",
    responses=errors({404: "No such slice job."}),
)
async def get_slice_job(
    job_id: Annotated[str, Path(description="Slice job id.")],
    db: AsyncSession = Depends(get_db),
    auth: KeyAuth = Depends(_READ),
):
    import uuid

    try:
        jid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "slice job not found") from None
    return await slice_api.get_slice_job(jid, db, auth.ctx)


# -- library: models, upload, import ---------------------------------------------


@router.post(
    "/models",
    status_code=status.HTTP_201_CREATED,
    tags=["Upload and import"],
    summary="Create a model",
    description="Creates an empty model you own.",
    response_description="The new model.",
    responses=errors({503: "Storage is not connected."}),
    openapi_extra=_example({"name": "Benchy"}),
)
async def create_model(
    payload: ModelCreate,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_UPLOAD),
):
    backend = await get_storage_backend(db, settings)
    return await models_api.create_model(payload, db, backend, settings, auth.ctx)


@router.post(
    "/models/{model_id}/revisions",
    status_code=status.HTTP_201_CREATED,
    tags=["Upload and import"],
    summary="Add a revision",
    description="Adds a revision to your own model (admins: any model).",
    response_description="The new revision.",
    responses=errors(
        {
            403: _NOT_YOURS % "model",
            404: "No such model.",
            503: "Storage is not connected.",
        }
    ),
    openapi_extra=_example({"name": "v2", "note": "Thicker walls"}),
)
async def create_revision(
    model_id: ModelId,
    payload: RevisionCreate,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_UPLOAD),
):
    backend = await get_storage_backend(db, settings)
    return await revisions_api.create_revision(model_id, payload, db, backend, settings, auth.ctx)


@router.put(
    "/uploads",
    status_code=status.HTTP_201_CREATED,
    tags=["Upload and import"],
    summary="Upload a file",
    description="Send the file as the raw body. replace=true overwrites the file at that path.",
    response_description="The stored file.",
    responses=errors(
        {
            400: "The body is empty.",
            403: _NOT_YOURS % "model",
            404: "No such model or revision.",
            409: "The path exists, or the library already has this content (send "
            "allow_duplicate=true).",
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
    request: Request,
    model_id: Annotated[int, Query(description="Model id.")],
    revision_id: Annotated[int, Query(description="Revision id of that model.")],
    rel_path: Annotated[str, Query(description="Path of the file inside the revision.")],
    replace: Annotated[bool, Query(description="Overwrite the file at that path.")] = False,
    allow_duplicate: Annotated[
        bool, Query(description="Store it even if the library already has this content.")
    ] = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    auth: KeyAuth = Depends(_UPLOAD),
):
    return await uploads_api.upload_file(
        request, model_id, revision_id, rel_path, replace, allow_duplicate, db, settings, auth.ctx
    )


@router.post(
    "/imports",
    status_code=status.HTTP_201_CREATED,
    response_model=ImportOut,
    tags=["Upload and import"],
    summary="Import from a URL",
    description="Imports a model from a gallery page.",
    response_description="The new import.",
    responses=errors({200: "This URL was already imported: the existing import."}),
    openapi_extra=_example({"url": "https://www.printables.com/model/3161-3d-benchy"}),
)
async def create_import(
    payload: ImportCreate,
    response: Response,
    db: AsyncSession = Depends(get_db),
    auth: KeyAuth = Depends(_UPLOAD),
) -> ImportOut:
    from app.services.imports import start_import_with_options

    imp, created = await start_import_with_options(db, payload, auth.ctx)
    if not created:
        response.status_code = status.HTTP_200_OK
    return ImportOut.from_model(imp)
