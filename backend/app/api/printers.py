"""Printers CRUD + Developer-Mode test probe (SPEC "API surface"; M4).
Encrypt-on-write (Fernet, app.crypto) + mask-on-read (M3's redaction UX):
PrinterOut never carries the code/ciphertext, only ``access_code_set``. The
test probe is the ONLY place the API builds an adapter (decrypts, in a
worker thread) -- and it returns only ok/detail/gcode_state.

Import-safety: only ``app.printers.registry``/``app.printers.connection``/
``app.printers.discovery`` (all lib-free -- ``discovery`` is stdlib +
``cryptography``, Round 8 T1) are imported here -- ``bambulabs_api``/
``paho`` are only ever touched lazily, inside the real adapter's own build
function, when a probe actually runs with the flag on (see
``tests/test_flag_off_imports.py``).
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import anyio
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    SESSION_COOKIE_NAME,
    AuthContext,
    require_perm,
    require_printer_access,
    require_printer_enabled,
    require_session,
    visible_printer_ids,
)
from app.config import Settings, get_settings
from app.crypto import encrypt_secret
from app.db import get_db, get_sessionmaker
from app.models import OverlayToken, Printer, PrintJob, Setting, SmartPlug, User
from app.models.enums import PrintJobState, QueueState
from app.models.inventory import Spool, SpoolSlot
from app.models.library import PrintBatch, PrintQueueEntry
from app.models.slicing import PrintRecipe
from app.printers import discovery, probe
from app.printers.base import command_channel
from app.printers.camera_rtsp import BETA as RTSP_BETA
from app.printers.camera_select import (
    DEFAULT_FPS,
    camera_kind,
    normalize_options,
    rotation_of,
)
from app.printers.connection import connection_from_printer
from app.printers.registry import build_adapter
from app.schemas.printer_ops import (
    DiagnosticIn,
    DiagnosticOut,
    DiscoveredOut,
    DiscoverIn,
    FirmwareInfoOut,
    HmsFaultOut,
    SlotConfigIn,
)
from app.schemas.printers import (
    AmsTrayOut,
    CameraStatusOut,
    CameraUrlsOut,
    DetectSerialIn,
    DetectSerialOut,
    OverlayOut,
    OverlayTokenCreatedOut,
    OverlayTokenIn,
    OverlayTokenOut,
    PrinterCreate,
    PrinterOut,
    PrintersOverviewOut,
    PrinterStatusOut,
    PrinterUpdate,
    PrintJobOut,
    PrintRequest,
    ProbeOut,
    seed_build_volume_mm,
)
from app.services import (
    camera_http,
    events,
    layer_timelapse,
    maintenance,
    orcaslicer_proxy,
    printer_events,
    signed_urls,
    spool_inventory,
    spoolman,
)
from app.services import camera_state as cs
from app.services import firmware as fw
from app.services import hms as hms_svc
from app.services.app_config import get_app_config
from app.services.mcp_guard import deny_over_mcp
from app.services.permissions import can_print_async
from app.services.print_plan import create_job
from app.services.printer_overview import build_overview
from app.services.printer_state import read_state_async
from app.services.printer_status import build_status, fill_tray_spools
from app.services.redis_pool import get_async_redis, get_sync_redis
from app.tasks import base

# AMS slot coordinates: unit 0-3 (a real AMS unit) or the 255/254
# "external spool" sentinel pair (app.services.spool_inventory).
_HT_UNITS = frozenset(range(128, 136))  # AMS-HT: single tray, slot 0 only
_VALID_UNITS = frozenset({0, 1, 2, 3, spool_inventory.EXTERNAL_UNIT}) | _HT_UNITS
_VALID_SLOTS = frozenset({0, 1, 2, 3})

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/printers", tags=["printers"], dependencies=[Depends(require_printer_enabled)]
)

# Redaction sentinel GET emits for a set secret (mirrors
# app.api.settings._REDACTED_SENTINEL) -- an incoming request carrying this
# literal value is read back verbatim from a form the client seeded off a
# masked PrinterOut, never a real access code.
_REDACTED_SENTINEL = "***"

# Queue ``hold_reason`` (and batch option) for work pinned to a deleted printer.
HOLD_PRINTER_DELETED = "printer_deleted"


async def _ensure_serial_free(db: AsyncSession, serial: str, own_id: int | None = None) -> None:
    stmt = select(Printer.name).where(func.upper(Printer.serial) == serial.upper())
    if own_id is not None:
        stmt = stmt.where(Printer.id != own_id)
    if (name := await db.scalar(stmt.limit(1))) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f'printer "{name}" already uses this serial number'
        )


async def _get_or_404(db: AsyncSession, printer_id: int) -> Printer:
    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
    return printer


def _require_visible(ctx: AuthContext, printer_id: int) -> None:
    """404 (not 403) for a printer the user has no ACL row for, so ids of
    hidden printers are not enumerable."""
    visible = visible_printer_ids(ctx)
    if visible is not None and printer_id not in visible:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=PrinterOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def create_printer(
    payload: PrinterCreate,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PrinterOut:
    deny_over_mcp()
    code = (payload.access_code or "").strip()
    if code in ("", _REDACTED_SENTINEL):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "access_code is required")
    build_volume_mm = (
        payload.build_volume_mm.model_dump()
        if payload.build_volume_mm is not None
        else seed_build_volume_mm(payload.model)
    )
    try:
        options = normalize_options(settings, payload.options, None)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await _ensure_serial_free(db, payload.serial)
    printer = Printer(
        name=payload.name,
        kind=payload.kind,
        host=payload.host,
        serial=payload.serial,
        access_code_enc=encrypt_secret(settings, code),
        model=payload.model,
        enabled=payload.enabled,
        options=options,
        build_volume_mm=build_volume_mm,
    )
    db.add(printer)
    await db.commit()
    await db.refresh(printer)
    await maintenance.seed_defaults(db, printer)
    await orcaslicer_proxy.resync(db, settings)
    await events.publish_event(settings.redis_url, {"type": "orcaslicer.printers_changed"})
    return PrinterOut.from_model(printer)


@router.post(
    "/detect-serial",
    response_model=DetectSerialOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def detect_serial(payload: DetectSerialIn) -> DetectSerialOut:
    """Reads the printer's serial straight off its TLS certificate (Round 8
    T1, ``app.printers.discovery.read_cert_cn``) -- no DB row and no access
    code involved (this endpoint doesn't even take one), so it can back the
    printer form's "Detect" button before a printer is even saved. Runs the
    blocking TLS handshake in a worker thread, same pattern as the test
    probe below.
    """
    try:
        cn = await anyio.to_thread.run_sync(discovery.read_cert_cn, payload.host, payload.port)
    except Exception:  # noqa: BLE001 -- any read/handshake/parse failure is "couldn't detect"
        return DetectSerialOut(
            serial=None,
            detail=(
                f"Couldn't read a serial from {payload.host}:{payload.port} — "
                "is LAN Mode + Developer Mode on?"
            ),
        )
    if not cn:
        return DetectSerialOut(
            serial=None, detail="Reached the printer but its certificate had no serial."
        )
    return DetectSerialOut(serial=cn, detail="Detected serial from the printer's certificate.")


@router.get("", response_model=list[PrinterOut])
async def list_printers(
    db: AsyncSession = Depends(get_db), ctx: AuthContext = Depends(require_session)
) -> list[PrinterOut]:
    stmt = select(Printer).order_by(Printer.id)
    visible = visible_printer_ids(ctx)
    if visible is not None:
        stmt = stmt.where(Printer.id.in_(visible))
    rows = (await db.execute(stmt)).scalars()
    return [PrinterOut.from_model(p) for p in rows]


@router.get("/overview", response_model=PrintersOverviewOut)
async def printers_overview(
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> PrintersOverviewOut:
    """One-call dashboard payload (P3 Task 1): every visible printer's
    live status + active job + recent history, plus the queue's head and
    cross-printer recent runs. Declared before ``/{printer_id}`` so
    ``overview`` isn't swallowed as a path param.
    """
    client = get_async_redis(settings.redis_url)
    try:
        return await build_overview(db, client, settings, ctx)
    finally:
        await client.aclose()


@router.get("/{printer_id}", response_model=PrinterOut)
async def get_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> PrinterOut:
    _require_visible(ctx, printer_id)
    return PrinterOut.from_model(await _get_or_404(db, printer_id))


@router.patch(
    "/{printer_id}",
    response_model=PrinterOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def update_printer(
    printer_id: int,
    payload: PrinterUpdate,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> PrinterOut:
    deny_over_mcp()
    printer = await _get_or_404(db, printer_id)
    data = payload.model_dump(exclude_unset=True)
    # A stored code is not sent to a new address on a non-admin's say-so
    # (admins may keep it: DHCP moves are common).
    new_code = (data.get("access_code") or "").strip() not in ("", _REDACTED_SENTINEL)
    moved = data.get("host") not in (None, printer.host)
    if moved and not new_code and printer.access_code_enc and not ctx.is_admin:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "the printer address changed: enter the access code again",
        )
    if "access_code" in data:
        code = (data.pop("access_code") or "").strip()
        if code not in ("", _REDACTED_SENTINEL):
            printer.access_code_enc = encrypt_secret(settings, code)
        elif code == _REDACTED_SENTINEL and not printer.access_code_enc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                'Cannot set access code to the placeholder "***"; enter the real code.',
            )
        # blank, or sentinel-with-a-stored-code -> keep the existing ciphertext
    if data.get("power_off_when_drained", True) is None:
        data.pop("power_off_when_drained")
    if data.get("options") is not None:
        try:
            data["options"] = normalize_options(settings, data["options"], printer.options)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    # Only on a change, so an existing duplicate pair stays editable.
    if "serial" in data and data["serial"].upper() != (printer.serial or "").upper():
        await _ensure_serial_free(db, data["serial"], printer_id)
    for key, value in data.items():
        setattr(printer, key, value)
    # R13c: a `model` change that leaves `build_volume_mm` NULL (and the
    # patch itself didn't set one) re-runs the create-time seed -- otherwise
    # an unset build volume would stay stuck at the OLD model's seed-or-null
    # forever, since PATCH never re-seeds on its own.
    if "model" in data and "build_volume_mm" not in data and printer.build_volume_mm is None:
        seeded = seed_build_volume_mm(printer.model)
        if seeded is not None:
            printer.build_volume_mm = seeded
    await db.commit()
    await db.refresh(printer)
    await printer_events.anotify_url(settings.redis_url, printer.id)
    await orcaslicer_proxy.resync(db, settings)
    await events.publish_event(settings.redis_url, {"type": "orcaslicer.printers_changed"})
    return PrinterOut.from_model(printer)


async def _hold_pinned_work(db: AsyncSession, printer: Printer) -> None:
    """Deleting a printer nulls the ``printer_id`` of what was pinned to it,
    which would read as "any printer": refuse while it is printing, else hold
    that work until a person chooses a printer again."""
    active = await db.scalar(
        select(PrintJob.id)
        .where(
            PrintJob.printer_id == printer.id,
            PrintJob.state.notin_(
                [PrintJobState.FINISHED, PrintJobState.FAILED, PrintJobState.CANCELED]
            ),
        )
        .limit(1)
    )
    dispatched = await db.scalar(
        select(PrintQueueEntry.id)
        .where(
            PrintQueueEntry.state == QueueState.DISPATCHED,
            or_(
                PrintQueueEntry.printer_id == printer.id,
                PrintQueueEntry.assigned_printer_id == printer.id,
            ),
        )
        .limit(1)
    )
    if active is not None or dispatched is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this printer has a print in progress; wait for it to finish or cancel it first",
        )
    recipes = select(PrintRecipe.id).where(PrintRecipe.target_printer_id == printer.id)
    reason = f'printer "{printer.name}" was deleted'
    pinned = (
        await db.scalars(
            select(PrintQueueEntry).where(
                PrintQueueEntry.state != QueueState.DONE,
                or_(
                    PrintQueueEntry.printer_id == printer.id,
                    and_(
                        PrintQueueEntry.printer_id.is_(None),
                        PrintQueueEntry.recipe_id.in_(recipes),
                    ),
                ),
            )
        )
    ).all()
    for entry in pinned:
        if entry.state != QueueState.FAILED:
            entry.state = QueueState.HELD
        entry.hold_reason = HOLD_PRINTER_DELETED
        entry.last_error = f"{reason}; add this print again and choose a printer"
    batches = (
        await db.scalars(
            select(PrintBatch).where(
                PrintBatch.status == "draft",
                or_(
                    PrintBatch.printer_id == printer.id,
                    and_(PrintBatch.printer_id.is_(None), PrintBatch.recipe_id.in_(recipes)),
                ),
            )
        )
    ).all()
    for batch in batches:
        batch.options = {**(batch.options or {}), HOLD_PRINTER_DELETED: True}
        batch.notes = f"On hold: {reason}. Choose a printer.\n{batch.notes or ''}".strip()


async def _refile_live_files(settings: Settings, printer_id: int) -> None:
    """Drop a deleted printer's live state, keeping finished jobs' frames for
    the archive tasks still to run. Best-effort: the delete is committed."""

    def refile() -> None:
        layer_timelapse.keep_for_history(get_sync_redis(settings.redis_url), settings, printer_id)

    try:
        await anyio.to_thread.run_sync(refile)
    except (OSError, RedisError):
        logger.warning("could not tidy live files of printer %s", printer_id, exc_info=True)


@router.delete(
    "/{printer_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def delete_printer(printer_id: int, db: AsyncSession = Depends(get_db)) -> None:
    deny_over_mcp()
    printer = await _get_or_404(db, printer_id)
    # Locked: no job can be created on it between the in-progress check and the delete.
    await db.refresh(printer, with_for_update=True)
    await _hold_pinned_work(db, printer)
    # History outlives the printer (the FK nulls ``printer_id``) under its name.
    await db.execute(
        sa_update(PrintJob)
        .where(PrintJob.printer_id == printer_id)
        .values(printer_name=printer.name)
    )
    # Plugs survive (FK SET NULL) but must not keep acting on their own once
    # unlinked: switch off every automation; control becomes admin-only.
    await db.execute(
        sa_update(SmartPlug)
        .where(SmartPlug.printer_id == printer_id)
        .values(
            schedule_enabled=False,
            auto_off=False,
            auto_on_before_print=False,
            auto_off_after_drying=False,
            controls_printer_power=False,
            orphaned_at=func.now(),
        )
    )
    await db.delete(printer)
    await db.commit()
    await _refile_live_files(get_settings(), printer_id)
    await orcaslicer_proxy.resync(db, get_settings())
    await events.publish_event(get_settings().redis_url, {"type": "orcaslicer.printers_changed"})


@router.post(
    "/{printer_id}/test",
    response_model=ProbeOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def test_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProbeOut:
    printer = await _get_or_404(db, printer_id)
    conn = connection_from_printer(settings, printer)  # decrypts here only
    adapter = build_adapter(printer.kind, conn)
    result = await anyio.to_thread.run_sync(adapter.test_connection)
    return ProbeOut(ok=result.ok, detail=result.detail, gcode_state=result.gcode_state)


@router.post(
    "/{printer_id}/print",
    status_code=status.HTTP_201_CREATED,
    response_model=PrintJobOut,
    dependencies=[Depends(require_printer_access("print"))],
)
async def start_print(
    printer_id: int,
    payload: PrintRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> PrintJobOut:
    """Fast pre-checks only (SPEC "Printer integration"; Task 6): a cheap
    format check (no archive read) and a Redis preflight read. Both are
    re-checked AUTHORITATIVELY inside ``send_to_printer`` itself -- this
    endpoint only ever creates the ``print_jobs`` row and enqueues the task;
    every heavy step (fetching the file, opening the archive, the FTPS
    upload, the MQTT start) happens in the worker, never on the request
    path.

    P5 Task 7: the body now lives in ``app.services.print_plan.create_job``,
    shared with the new ``POST /print/send`` route -- this handler is kept as
    a thin legacy alias so existing callers (and the frontend, until it
    migrates to the plan/send flow) are unaffected.
    """
    job = await create_job(db, settings, ctx, printer_id, payload)
    return PrintJobOut.from_model(job)


def _validate_slot(unit: int, slot: int) -> None:
    valid = unit in _VALID_UNITS and (
        (unit == spool_inventory.EXTERNAL_UNIT and slot == spool_inventory.EXTERNAL_SLOT)
        or (unit in _HT_UNITS and slot == 0)
        or (unit < 4 and slot in _VALID_SLOTS)
    )
    if not valid:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid unit/slot")


@router.put(
    "/{printer_id}/slots/{unit}/{slot}",
    response_model=None,
    dependencies=[Depends(require_printer_access("control"))],
)
async def set_slot(
    printer_id: int,
    unit: int,
    slot: int,
    payload: SlotConfigIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """Point an AMS slot at a registered spool, or clear it (P5 Task 6).
    ``unit``/``slot`` are the PER-UNIT coordinates the printer itself
    reports (not the global tray id) -- ``unit`` 255 + ``slot`` 254 is the
    "external spool" sentinel pair (``app.services.spool_inventory``).

    T3: when device-side fields are sent (``tray_type``/``color``/temps) the
    filament profile is also written to the slot on the printer (only when
    ``apply_device`` and printerd has state for it) and the response becomes
    ``{"trays": [...], "device": {"status": applied|pending|skipped|failed, ...}}``;
    without device fields it stays the plain tray list. Sending device fields
    without ``spool_id`` leaves the DB assignment untouched.
    """
    deny_over_mcp()
    _validate_slot(unit, slot)
    printer = await _get_or_404(db, printer_id)
    device = payload.device_args()
    if device is not None and (
        device["tray_type"] is None
        or device["color"] is None
        or device["nozzle_min"] is None
        or device["nozzle_max"] is None
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "tray_type, color, nozzle_min and nozzle_max are required together",
        )
    assign_db = device is None or "spool_id" in payload.model_fields_set
    if assign_db and payload.spool_id is not None and await db.get(Spool, payload.spool_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "spool not found")

    # Delegates to the shared `spool_inventory.assign_slot` (sync -- the
    # same one printerd's RFID auto-assign uses) via its own short-lived
    # sync session, rather than re-implementing the move/clear logic here
    # against the async session. A concurrent duplicate assignment racing
    # past the read-then-write above surfaces as a DB-level IntegrityError
    # (the `spool_slots` unique constraints) -- caught as a 409, not a 500.
    def _assign() -> set[int]:
        """The printers whose slots changed (a moved spool also frees its old slot)."""
        with base.sync_session() as s:
            affected = {printer_id}
            if payload.spool_id is not None:
                moved = s.scalars(
                    select(SpoolSlot.printer_id).where(SpoolSlot.spool_id == payload.spool_id)
                ).all()
                affected.update(moved)
            old_row = spool_inventory._slot_row(s, printer_id, unit, slot)
            old_spool_id = old_row.spool_id if old_row is not None else None
            try:
                spool_inventory.assign_slot(s, printer_id, unit, slot, payload.spool_id)
            except IntegrityError:
                s.rollback()
                raise
            spoolman.on_slot_change(s, printer_id, unit, slot, old_spool_id, payload.spool_id)
            return affected

    if assign_db:
        try:
            affected = await anyio.to_thread.run_sync(_assign)
        except IntegrityError as e:
            raise HTTPException(status.HTTP_409_CONFLICT, "slot already assigned") from e
        for pid in sorted(affected):
            await printer_events.anotify_spools_url(settings.redis_url, pid)
        with contextlib.suppress(Exception):  # T2: fresh assignment -> fixer starts over
            flags = get_async_redis(settings.redis_url)
            try:
                from app.services import kprofiles as _kp

                await _kp.clear_tray_flags_async(flags, printer_id, unit, slot)
            finally:
                await flags.aclose()

    client = get_async_redis(settings.redis_url)
    try:
        state = await read_state_async(client, printer_id)
    finally:
        await client.aclose()

    dev: dict = {"status": "skipped"}
    if device is not None and payload.apply_device and state is not None:
        from app.api.printer_control import run_command
        from app.services.slot_hooks import kprofile_after_slot_configure

        resp = await run_command(
            db,
            settings,
            ctx,
            printer,
            "ams_slot_configure",
            {"ams_id": unit, "tray_id": slot, **device},
        )
        body = json.loads(resp.body)
        if resp.status_code == 200:
            dev = {"status": "applied"}
            await kprofile_after_slot_configure(
                db,
                settings,
                ctx,
                printer,
                unit,
                slot,
                payload.spool_id,
                tray_info_idx=device.get("tray_info_idx"),
            )
        elif resp.status_code == 202:
            dev = {"status": "pending", "request_id": body.get("request_id")}
        else:
            dev = {"status": "failed", "code": body.get("code"), "detail": body.get("detail")}

    trays = [AmsTrayOut(**t) for t in ((state or {}).get("trays") or [])]
    await fill_tray_spools(db, printer_id, trays)
    if device is None:
        return trays
    return {"trays": [t.model_dump() for t in trays], "device": dev}


# POST alias used by the web slot-configure dialog.
router.add_api_route(
    "/{printer_id}/slots/{unit}/{slot}",
    set_slot,
    methods=["POST"],
    response_model=None,
    name="set_slot_post",
    dependencies=[Depends(require_printer_access("control"))],
)


@router.delete(
    "/{printer_id}/slots/{unit}/{slot}/device",
    dependencies=[Depends(require_printer_access("control"))],
)
async def reset_slot_device(
    printer_id: int,
    unit: int,
    slot: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """Reset the slot's filament profile on the printer (empties it device-side).
    The spool assignment in the DB is untouched."""
    from app.api.printer_control import run_command

    _validate_slot(unit, slot)
    printer = await _get_enabled_or_404(db, printer_id)
    return await run_command(
        db, settings, ctx, printer, "ams_slot_reset", {"ams_id": unit, "tray_id": slot}
    )


@router.get("/{printer_id}/status", response_model=PrinterStatusOut)
async def printer_status(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> PrinterStatusOut:
    """Read-only poll of printerd's last-reported state (SPEC "Printer
    integration"; Task 7). Deliberately NOT gated on ``printer.enabled`` --
    last-known/"unknown" status for a disabled printer is harmless and still
    useful (unlike the command endpoints below, this never talks to
    printerd). An absent or corrupt Redis key degrades to ``online: False``,
    never a 500 (mirrors the send flow's preflight fail-closed behavior).
    """
    _require_visible(ctx, printer_id)
    printer = await _get_or_404(db, printer_id)
    client = get_async_redis(settings.redis_url)
    try:
        state = await read_state_async(client, printer_id)
        return await build_status(db, settings, printer, state, client)
    finally:
        await client.aclose()


async def _publish_command(
    settings: Settings,
    printer_id: int,
    command: str,
    args: dict | None = None,
    request_id: str | None = None,
) -> str:
    """Command envelope v2: ``{command, args, request_id}`` (printerd writes
    its result to ``cmd_result_key``). Returns the request id."""
    deny_over_mcp()
    request_id = request_id or uuid.uuid4().hex
    client = get_async_redis(settings.redis_url)
    try:
        await client.publish(
            command_channel(printer_id),
            json.dumps({"command": command, "args": args or {}, "request_id": request_id}),
        )
        return request_id
    finally:
        await client.aclose()


async def _get_enabled_or_404(db: AsyncSession, printer_id: int) -> Printer:
    """Same access-control principle as ``start_print`` (Task 6): a disabled
    printer isn't supervised by printerd, so a command published for it
    would never be heard -- reject up front instead of silently publishing
    into the void.
    """
    printer = await _get_or_404(db, printer_id)
    if not printer.enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "printer is disabled")
    return printer


async def _is_online(settings: Settings, printer_id: int) -> bool:
    client = get_async_redis(settings.redis_url)
    try:
        state = await read_state_async(client, printer_id)
    finally:
        await client.aclose()
    return state is not None and state.get("connected") is not False


async def _require_online(settings: Settings, printer_id: int) -> None:
    """A command published to an offline printer is silently lost: say so."""
    if not await _is_online(settings, printer_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "printer is offline")


# -- Q5: discovery, diagnostics, HMS, firmware ---------------------------------


@router.post(
    "/discover",
    response_model=list[DiscoveredOut],
    dependencies=[Depends(require_perm("settings:write"))],
)
async def discover_printers(payload: DiscoverIn | None = None) -> list[DiscoveredOut]:
    """SSDP listen + bounded /24 TCP-8883 sweep (~10 s budget)."""
    cidr = payload.cidr if payload else None
    if cidr:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid CIDR") from e
        if net.version != 4 or net.prefixlen < 22 or not net.is_private:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "CIDR must be a private IPv4 network of /22 or smaller",
            )
    items = await anyio.to_thread.run_sync(lambda: discovery.discover(cidr, budget=10.0))
    return [DiscoveredOut(**i) for i in items]


@router.post(
    "/diagnostic",
    response_model=DiagnosticOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def diagnostic_adhoc(payload: DiagnosticIn) -> DiagnosticOut:
    """Connection diagnostic for a not-yet-saved printer."""
    report = await anyio.to_thread.run_sync(
        lambda: probe.diagnose(
            payload.host, payload.serial, payload.access_code, model=payload.model
        )
    )
    return DiagnosticOut(**report)


@router.get(
    "/{printer_id}/diagnostic",
    response_model=DiagnosticOut,
    dependencies=[Depends(require_perm("settings:write"))],
)
async def diagnostic_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DiagnosticOut:
    printer = await _get_or_404(db, printer_id)
    conn = connection_from_printer(settings, printer)  # decrypts here only
    state = await _read_state(settings, printer_id)
    report = await anyio.to_thread.run_sync(
        lambda: probe.diagnose(
            conn.host, conn.serial, conn.access_code, model=conn.model, state=state
        )
    )
    return DiagnosticOut(**report)


async def _read_state(settings: Settings, printer_id: int) -> dict | None:
    client = get_async_redis(settings.redis_url)
    try:
        return await read_state_async(client, printer_id)
    finally:
        await client.aclose()


@router.get(
    "/{printer_id}/hms",
    response_model=list[HmsFaultOut],
    dependencies=[Depends(require_printer_access("print"))],
)
async def printer_hms(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[HmsFaultOut]:
    printer = await _get_or_404(db, printer_id)
    state = await _read_state(settings, printer_id)
    return [HmsFaultOut(**f) for f in hms_svc.decode_state(state, printer.serial)]


@router.get(
    "/{printer_id}/firmware",
    response_model=FirmwareInfoOut,
    dependencies=[Depends(require_printer_access("print"))],
)
async def printer_firmware(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> FirmwareInfoOut:
    printer = await _get_or_404(db, printer_id)
    client = get_async_redis(settings.redis_url)
    try:
        state = await read_state_async(client, printer_id)
        raw = await client.get(fw.upload_status_key(printer_id))
    finally:
        await client.aclose()
    current = ((state or {}).get("firmware") or {}).get("ota")
    key = fw.api_key_for(printer.model)
    row = await db.get(Setting, fw.CACHE_KEY)
    info = ((row.value if row else {}) or {}).get(key or "") or {}
    try:
        upload = json.loads(raw) if raw else None
    except ValueError:
        upload = None
    return FirmwareInfoOut(
        model_supported=key is not None,
        current=current,
        latest=info.get("version"),
        release_notes=info.get("release_notes"),
        release_time=info.get("release_time"),
        checked_at=info.get("checked_at"),
        download_available=bool(info.get("download_url")),
        update_available=fw.update_available(current, info.get("version")),
        upload=upload,
    )


@router.post(
    "/{printer_id}/firmware/upload",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(require_perm("settings:write")),
        Depends(require_printer_access("control")),
    ],
)
async def firmware_upload(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> dict:
    """Stage the latest image on the printer's SD card. The flash itself is
    always triggered on the printer."""
    deny_over_mcp()
    info = await printer_firmware(printer_id, db, settings)
    if not info.update_available or not info.download_available:
        raise HTTPException(status.HTTP_409_CONFLICT, "no firmware update available to stage")
    from app.tasks.firmware import upload_firmware

    task = upload_firmware.delay(printer_id, f"user:{ctx.user.id}")
    return {"status": "queued", "task_id": task.id}


@router.post(
    "/{printer_id}/pause",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_printer_access("control"))],
)
async def pause_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    await _get_enabled_or_404(db, printer_id)
    await _require_online(settings, printer_id)
    await _publish_command(settings, printer_id, "pause")
    return {"status": "sent"}


@router.post(
    "/{printer_id}/resume",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_printer_access("control"))],
)
async def resume_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    await _get_enabled_or_404(db, printer_id)
    await _require_online(settings, printer_id)
    await _publish_command(settings, printer_id, "resume")
    return {"status": "sent"}


@router.post(
    "/{printer_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_printer_access("control"))],
)
async def stop_printer(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    await _get_enabled_or_404(db, printer_id)
    await _require_online(settings, printer_id)
    await _publish_command(settings, printer_id, "stop")
    return {"status": "sent"}


# -- Camera (P4 "Live camera and timelapse" plan, Task 4) ------------------
#
# ``camera_public_router`` is mounted directly on ``api_router`` (see
# ``app.api``'s module docstring), NOT under ``protected_router`` -- the
# stream/snapshot routes accept a session cookie OR a scoped camera token,
# so they can't sit under a blanket ``require_session`` dependency that
# would run before the handler ever sees the query string (same reasoning
# as ``files.public_router``'s signed download route). A request with
# neither still 401s (``_authorize_camera`` below), so the auth sweep is
# unaffected without needing an entry in its ``PUBLIC_ROUTES``.
camera_public_router = APIRouter(prefix="/printers", tags=["printers"])

MAX_FPS = camera_http.MAX_FPS
OVERLAY_PREFIX = "ovl_"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def _overlay_token_valid(db: AsyncSession, printer_id: int, token: str) -> bool:
    row = (
        await db.execute(
            select(OverlayToken.id).where(
                OverlayToken.token_hash == _hash_token(token),
                OverlayToken.printer_id == printer_id,
                OverlayToken.revoked_at.is_(None),
            )
        )
    ).first()
    return row is not None


@router.get(
    "/{printer_id}/camera/status",
    response_model=CameraStatusOut,
    dependencies=[Depends(require_printer_access("print"))],
)
async def camera_status(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CameraStatusOut:
    printer = await _get_or_404(db, printer_id)
    source = camera_kind(printer.model, printer.serial, printer.options)
    redis = get_async_redis(settings.redis_url)
    try:
        live = await cs.aget_status(redis, printer_id)
    finally:
        await redis.aclose()
    return CameraStatusOut(
        status="unsupported" if source == "none" else (live or "idle"),
        source=source,
        beta=RTSP_BETA and source == "rtsp",
        rotation=rotation_of(printer.options),
        default_fps=DEFAULT_FPS,
    )


@router.post(
    "/{printer_id}/overlay-tokens",
    response_model=OverlayTokenCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_printer_access("control"))],
)
async def create_overlay_token(
    printer_id: int,
    payload: OverlayTokenIn | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> OverlayTokenCreatedOut:
    """Mints a read-only overlay token; the plaintext is returned ONCE."""
    await _get_or_404(db, printer_id)
    token = OVERLAY_PREFIX + secrets.token_urlsafe(32)
    row = OverlayToken(
        printer_id=printer_id,
        token_hash=_hash_token(token),
        label=payload.label if payload else None,
        created_by_user_id=ctx.user.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return OverlayTokenCreatedOut(
        **OverlayTokenOut.model_validate(row, from_attributes=True).model_dump(),
        token=token,
        overlay_url=f"/overlay/{printer_id}?token={token}",
    )


@router.get(
    "/{printer_id}/overlay-tokens",
    response_model=list[OverlayTokenOut],
    dependencies=[Depends(require_printer_access("control"))],
)
async def list_overlay_tokens(
    printer_id: int, db: AsyncSession = Depends(get_db)
) -> list[OverlayToken]:
    await _get_or_404(db, printer_id)
    rows = await db.execute(
        select(OverlayToken).where(OverlayToken.printer_id == printer_id).order_by(OverlayToken.id)
    )
    return list(rows.scalars())


@router.delete(
    "/{printer_id}/overlay-tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_printer_access("control"))],
)
async def revoke_overlay_token(
    printer_id: int, token_id: int, db: AsyncSession = Depends(get_db)
) -> None:
    row = await db.get(OverlayToken, token_id)
    if row is None or row.printer_id != printer_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "overlay token not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await db.commit()


overlay_router = APIRouter(prefix="/overlay", tags=["overlay"])


@overlay_router.get("/{printer_id}", response_model=OverlayOut)
async def overlay(
    printer_id: int,
    token: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> OverlayOut:
    """Public (token-scoped) overlay data for OBS browser sources."""
    async with get_sessionmaker()() as db:
        if not token.startswith(OVERLAY_PREFIX) or not await _overlay_token_valid(
            db, printer_id, token
        ):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or revoked token")
        config = await get_app_config(db, settings)
        if not config.printer_enabled:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "printer integration is disabled"
            )
        printer = await db.get(Printer, printer_id)
        if printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
        name, options = printer.name, printer.options
    redis = get_async_redis(settings.redis_url)
    try:
        state = await read_state_async(redis, printer_id) or {}
    finally:
        await redis.aclose()
    return OverlayOut(
        printer_name=name,
        gcode_state=state.get("gcode_state"),
        progress=state.get("mc_percent"),
        layer=state.get("layer_num"),
        total_layers=state.get("total_layer_num"),
        remaining_min=state.get("mc_remaining_time"),
        nozzle_temp=state.get("nozzle_temper"),
        bed_temp=state.get("bed_temper"),
        subtask_name=state.get("subtask_name"),
        rotation=rotation_of(options),
        stream_url=f"/api/printers/{printer_id}/camera/stream?token={token}",
        snapshot_url=f"/api/printers/{printer_id}/camera/snapshot?token={token}",
    )


@router.post(
    "/{printer_id}/camera/token",
    response_model=CameraUrlsOut,
    dependencies=[Depends(require_printer_access("print"))],
)
async def mint_camera_token(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> CameraUrlsOut:
    """Mint a scoped, short-lived token authorizing THIS user to open the
    public stream/snapshot routes for ``printer_id`` with no session
    cookie -- for a plain ``<img>``/``<video>`` tag, which can't carry one
    cross-origin the way a fetch() with credentials can.
    """
    await _get_or_404(db, printer_id)
    scope = f"camera:{printer_id}:{ctx.user.id}"
    token = signed_urls.sign_scoped(settings, scope)
    expires_at = datetime.now(UTC) + timedelta(seconds=signed_urls.DEFAULT_TTL_S)
    return CameraUrlsOut(
        stream_url=f"/api/printers/{printer_id}/camera/stream?token={token}",
        snapshot_url=f"/api/printers/{printer_id}/camera/snapshot?token={token}",
        expires_at=expires_at,
    )


async def _authorize_camera(
    printer_id: int,
    token: str | None,
    tdmm_session: str | None,
    settings: Settings,
) -> dict:
    """Returns the printer's ``options`` (rotation etc.). Session cookie,
    scoped camera token, or overlay token authorizes the public
    stream/snapshot routes -- both need only ``print`` access to the printer
    (viewing is not control). The token path is a minimal active-user +
    ``can_print_async`` check, not a rebuilt ``AuthContext``. Uses its own
    short-lived async DB session -- closed before this returns, well before
    a stream route's response ever starts yielding -- rather than FastAPI's
    per-request ``get_db`` dependency, since that connection could otherwise
    be held open for as long as the MJPEG stream runs.
    """
    async with get_sessionmaker()() as db:
        if token is not None and token.startswith(OVERLAY_PREFIX):
            if not await _overlay_token_valid(db, printer_id, token):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or revoked token")
            allowed = True
        elif token is not None:
            scope = signed_urls.verify_scoped(settings, token, f"camera:{printer_id}:")
            if scope is None:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
            try:
                uid = int(scope.rsplit(":", 1)[-1])
            except ValueError as exc:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc
            user = await db.get(User, uid)
            if user is None or not user.is_active:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
            allowed = await can_print_async(db, user, printer_id)
        else:
            ctx = await require_session(tdmm_session=tdmm_session, db=db)
            ctx.require_printer(printer_id, "print")
            allowed = True

        config = await get_app_config(db, settings)
        if not config.printer_enabled:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "printer integration is disabled"
            )
        printer = await db.get(Printer, printer_id)
        options = dict(printer.options or {}) if printer is not None else {}

    if not allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "printer access denied")
    return options


@camera_public_router.get("/{printer_id}/camera/stream")
async def camera_stream(
    printer_id: int,
    token: str | None = Query(default=None),
    fps: int | None = Query(default=None, ge=1, le=MAX_FPS),
    tdmm_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    options = await _authorize_camera(printer_id, token, tdmm_session, settings)
    return await camera_http.stream_response(settings, printer_id, options, fps)


@camera_public_router.get("/{printer_id}/camera/snapshot")
async def camera_snapshot(
    printer_id: int,
    token: str | None = Query(default=None),
    tdmm_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    settings: Settings = Depends(get_settings),
) -> Response:
    options = await _authorize_camera(printer_id, token, tdmm_session, settings)
    return await camera_http.snapshot_response(settings, printer_id, options)
