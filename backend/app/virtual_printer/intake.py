"""Hand an uploaded 3MF to the library and (per mode) the print queue.

Sync (worker-side world, ``app.tasks.base.sync_session``): the service calls
``ingest`` through ``asyncio.to_thread``. File resolution reuses
``services.slicer_intake`` (same naming/attach rules as Bambu Studio's
slicer intake endpoint).
"""

from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings
from app.importers.download import stage_local_file
from app.models.enums import BlobFormat, QueueState, ReviewState, VirtualPrinterMode
from app.models.library import Blob, File, Model, PrintQueueEntry, Revision
from app.services import billing, events, file_parts, slicer_intake, spool_inventory
from app.services.app_config import get_app_config_sync
from app.services.library import get_live_file_sync, hold_live_file_sync
from app.services.print_plan import estimate_item_sync
from app.services.printer_state import read_state_sync
from app.services.queue_position import append_position_sync
from app.services.redis_pool import get_sync_redis
from app.services.server_config import ServerConfig, get_server_config_sync
from app.services.slicer_naming import _safe_basename
from app.services.storage_backends import resolve_default_backend_sync
from app.tasks import base
from app.virtual_printer import print_name

log = logging.getLogger("virtual_printer")

SOURCE_ORCASLICER = "orcaslicer"
_UNMAPPED = -1
_EXTERNAL = 254  # global id of the external spool (``spool_inventory.EXTERNAL_SLOT``)
_MAX_GLOBAL_TRAY = 4 * (128 + 4)  # AMS units 0-3, AMS HT units 128-131
_MAX_FILAMENTS = 64


@dataclass(frozen=True)
class VpNetwork:
    """The virtual printer's listen network (the ``vp_*`` fields of the DB-backed
    ``ServerConfig``), frozen so ``wanted != current`` detects a change."""

    bind: str
    port_ssdp: int
    port_mqtt: int
    port_ftp: int
    pasv_min: int
    pasv_max: int
    pasv_address: str = ""  # "" = the control socket's local IP
    port_camera: int = 0  # 0 = no liveview listener (proxy printers only)

    @classmethod
    def from_config(cls, cfg: ServerConfig) -> VpNetwork:
        return cls(
            bind=cfg.vp_bind,
            port_ssdp=cfg.vp_port_ssdp,
            port_mqtt=cfg.vp_port_mqtt,
            port_ftp=cfg.vp_port_ftp,
            pasv_min=cfg.vp_pasv_min,
            pasv_max=cfg.vp_pasv_max,
            pasv_address=cfg.vp_pasv_address or "",
        )


def load_network(settings: Settings | None = None) -> VpNetwork:
    with base.sync_session() as session:
        return VpNetwork.from_config(get_server_config_sync(session, settings))


@dataclass(frozen=True)
class VpConfig:
    id: int
    name: str
    model: str
    serial: str
    access_code: str = field(repr=False)
    mode: VirtualPrinterMode
    target_printer_id: int | None
    created_by_user_id: int | None
    # An OrcaSlicer proxy printer: its slots are the real printer's, so the slicer's AMS
    # mapping is kept (validated) and the entry is tagged ``source="orcaslicer"``.
    internal: bool = False
    session: SessionTarget | None = None  # set per print, never part of the stored row


@dataclass(frozen=True)
class SessionTarget:
    """The active OrcaSlicer session, read once per print (see ``internal.read_session``)."""

    user_id: int | None = None
    model_id: int | None = None
    revision_id: int | None = None
    names: tuple[str, ...] = ()  # the session files' names
    files: tuple[tuple[int, str], ...] = ()  # (file id, name) of the session files


@dataclass(frozen=True)
class IngestResult:
    model_id: int
    file_id: int
    queue_entry_id: int | None


_PLATE_RE = re.compile(r"plate_(\d+)\.gcode", re.I)


def normalize_name(name: str) -> str:
    """Key used to match an FTP upload to its ``project_file`` command."""
    n = Path(name).name.lower()
    for suf in (".gcode.3mf", ".3mf", ".gcode"):
        if n.endswith(suf):
            return n[: -len(suf)]
    return n


def _sliced_name(path: Path) -> Path:
    """A sliced export uploaded as plain ``x.3mf`` (Studio does this) is
    renamed ``x.gcode.3mf`` so blob typing sees a sliced file."""
    if not path.name.lower().endswith(".3mf") or path.name.lower().endswith(".gcode.3mf"):
        return path
    try:
        with zipfile.ZipFile(path) as zf:
            if not any(_PLATE_RE.search(n) for n in zf.namelist() if n.lower().endswith(".gcode")):
                return path
    except (zipfile.BadZipFile, OSError):
        return path
    target = path.with_name(path.name[: -len(".3mf")] + ".gcode.3mf")
    path.rename(target)
    return target


def _plate(options: dict[str, Any]) -> int | None:
    m = _PLATE_RE.search(str(options.get("param") or ""))
    if m:
        return int(m.group(1))
    idx = options.get("plate_idx")
    return int(idx) if isinstance(idx, int) and idx > 0 else None


def ingest(
    settings: Settings, cfg: VpConfig, path: Path, options: dict[str, Any] | None
) -> IngestResult:
    """Store ``path`` in the library; when ``options`` (a ``project_file``
    command) is given and the mode isn't ``archive``, also queue it."""
    path = _sliced_name(path)
    try:
        return _ingest(settings, cfg, path, options)
    except Exception:
        path.unlink(missing_ok=True)  # may be the renamed path
        raise


def _printed_plate(path: Path, options: dict[str, Any] | None) -> int | None:
    plate = _plate(options or {})
    if plate is None and (m := re.search(r"_plate_(\d+)\.gcode\.3mf$", path.name, re.I)):
        plate = int(m.group(1))
    return plate


def _plan_parts(
    s,
    path: Path,
    options: dict[str, Any] | None,
    target: tuple[Model, Revision],
    sess: SessionTarget | None,
    filename: str,
) -> tuple[list[file_parts.PartLink], str]:
    """Every plate's parts matched to the revision's files, and the folder to store the
    print in (that of the printed plate's); ``([], "")`` (top folder, no links) on any
    problem."""
    try:
        plates, _ = print_name.read_plates(path)
        printed = print_name.names(
            print_name.pick_plate(plates, _printed_plate(path, options)) or []
        )
        opened = sess.files if sess else ()
        names = file_parts.names_sync(s, target[1].id, opened)
        counts = print_name.part_counts(printed)
        _, folder = file_parts.plan_sync(s, target[1].id, counts, opened, filename, names)
        links = [
            link
            for plate, live in sorted(plates, key=lambda p: p[0])
            for link in file_parts.with_ids(
                names.links(print_name.part_counts(print_name.names(live))),
                plate,
                print_name.object_ids(live),
            )
        ]
        return links, folder
    except Exception:  # noqa: BLE001
        log.warning("could not match the print's parts", exc_info=True)
        s.rollback()  # a failed query must not take the print down with it
        return [], ""


def _print_filename(path: Path, options: dict[str, Any] | None, sess: SessionTarget | None) -> str:
    """The name an OrcaSlicer print is stored under (see ``print_name``); Orca's own on any
    problem."""
    try:
        plate = _printed_plate(path, options)
        found = print_name.plate_objects(path, plate)
        if found is None:
            return path.name
        live, every = found
        return print_name.print_name(path.name, live, every, sess.names if sess else ())
    except Exception:  # noqa: BLE001
        log.warning("could not name the print after its objects", exc_info=True)
        return path.name


def _session_target(s, sess: SessionTarget | None) -> tuple[Model, Revision] | None:
    """The session's model and revision, unless gone, trashed or mismatched."""
    if sess is None or sess.model_id is None or sess.revision_id is None:
        return None
    model, revision = s.get(Model, sess.model_id), s.get(Revision, sess.revision_id)
    if model is None or model.deleted_at is not None or revision is None or revision.deleted_at:
        return None
    return (model, revision) if revision.model_id == model.id else None


def _ingest(
    settings: Settings, cfg: VpConfig, path: Path, options: dict[str, Any] | None
) -> IngestResult:
    staged = stage_local_file(settings, path, rel_path=_safe_basename(path.name))
    returned: dict[str, Any] | None = None
    try:
        with base.sync_session() as s:
            backend, _ = resolve_default_backend_sync(s, settings)
            target = _session_target(s, cfg.session) if cfg.internal else None
            # without a session the model is matched by Orca's own name, so keep that name
            filename = _print_filename(path, options, cfg.session) if target else path.name
            links, folder = (
                _plan_parts(s, path, options, target, cfg.session, filename) if target else ([], "")
            )
            res = slicer_intake.resolve_and_attach_sync(
                s,
                backend,
                settings,
                filename=filename,
                staged=staged,
                keep_existing=cfg.internal,
                target=target,
                folder=folder,
            )
            file_parts.record_sync(s, res.file_id, links)
            if cfg.internal and res.action != "reused":
                model, file = s.get(Model, res.model_id), s.get(File, res.file_id)
                if model is not None and file is not None:
                    returned = {
                        "type": "orcaslicer.file_returned",
                        "model_slug": model.slug,
                        "model_id": model.id,
                        "file_id": file.id,
                        "name": file.rel_path,
                        "sliced": True,
                        "source": "print",
                    }
            entry_id = None
            if options is not None and cfg.mode is not VirtualPrinterMode.ARCHIVE:
                entry_id = _enqueue(s, settings, cfg, res.model_id, res.file_id, options)
    except Exception:
        staged.spool_path.unlink(missing_ok=True)
        raise
    path.unlink(missing_ok=True)
    if returned is not None:
        events.publish_event_sync(settings.redis_url, returned)
    if entry_id is not None:
        events.publish_event_sync(
            settings.redis_url, {"type": "queue.updated", "model_ids": [res.model_id]}
        )
    return IngestResult(res.model_id, res.file_id, entry_id)


def _enqueue(
    s, settings: Settings, cfg: VpConfig, model_id: int, file_id: int, options: dict[str, Any]
) -> int | None:
    # get_live_file_sync: a file whose model is in the trash is never queued
    # (the model can be trashed between attach and enqueue); library-only.
    file = get_live_file_sync(s, file_id)
    blob = s.get(Blob, file.blob_hash) if file else None
    if blob is None or blob.format != BlobFormat.GCODE_3MF:
        return None  # not a sliced file: library only, nothing printable to queue
    file_parts.retry(file)
    mode = cfg.mode
    if cfg.internal:
        mode = VirtualPrinterMode.REVIEW  # an OrcaSlicer print always waits for approval
    if mode is VirtualPrinterMode.PROXY and cfg.target_printer_id is None:
        log.warning("virtual printer %r: proxy target is gone; falling back to review", cfg.name)
        mode = VirtualPrinterMode.REVIEW
    proxy = mode is VirtualPrinterMode.PROXY
    target = cfg.target_printer_id if proxy or cfg.internal else None
    mapping, slots = (
        orca_mapping(settings, cfg.target_printer_id, options) if cfg.internal else (None, None)
    )
    if hold_live_file_sync(s, file_id) is None:  # not trashed since it was read
        return None
    position = append_position_sync(s)
    entry = PrintQueueEntry(
        model_id=model_id,
        file_id=file_id,
        sliced_file_id=file_id,
        printer_id=target,
        plate=_plate(options),
        copies=1,
        state=QueueState.READY,
        position=position,
        review_state=(
            ReviewState.PENDING if mode is VirtualPrinterMode.REVIEW else ReviewState.NONE
        ),
        created_by_user_id=cfg.created_by_user_id,
        # A LAN virtual printer has no AMS, so its slicer mapping is meaningless: the
        # dispatcher plans one against the real printer. An OrcaSlicer proxy mirrors the
        # real printer's slots, so its (validated) mapping is the user's choice.
        ams_mapping=mapping,
        source=SOURCE_ORCASLICER if cfg.internal else None,
        slots=slots,
    )
    s.add(entry)
    s.flush()
    uid = cfg.created_by_user_id
    app_cfg = get_app_config_sync(s, settings)
    if app_cfg.billing_enabled and uid is not None:
        cc = billing.ensure_private_center(s, uid)
        entry.cost_center_id = cc.id
        est = estimate_item_sync(s, settings, entry)
        billing.reserve(
            s, app_cfg, entry, Decimal(str(est)) if est is not None else None, user_id=uid
        )
    s.commit()
    return entry.id


def _global_tray(ams_id: Any, slot_id: Any) -> int | None:
    """One ``ams_mapping2`` item -> the repo's global tray id (``unit * 4 + slot``, 254 =
    external spool, -1 = unused); None when malformed."""
    if isinstance(ams_id, bool) or isinstance(slot_id, bool):
        return None
    if not isinstance(ams_id, int) or not isinstance(slot_id, int):
        return None
    if ams_id == 255 and slot_id == 255:
        return _UNMAPPED  # OrcaSlicer's "this filament is not used"
    if ams_id in (254, 255):
        return _EXTERNAL  # the external spool (main/deputy nozzle)
    if 0 <= ams_id <= 131 and 0 <= slot_id <= 3:
        return spool_inventory.global_tray(ams_id, slot_id)
    return None


def convert_ams_mapping(options: dict[str, Any]) -> list[int] | None:
    """OrcaSlicer's ``project_file`` mapping -> the repo's global-slot list (one entry per
    project filament; -1 unused). ``ams_mapping2`` (``[{ams_id, slot_id}]``) wins; the legacy
    ``ams_mapping`` (``unit * 4 + slot``, -1 for unused AND external) is the fallback. None
    when absent or malformed."""
    v2 = options.get("ams_mapping2")
    if isinstance(v2, list) and v2:
        if len(v2) > _MAX_FILAMENTS:
            return None
        out = [
            _global_tray(i.get("ams_id"), i.get("slot_id")) if isinstance(i, dict) else None
            for i in v2
        ]
        return None if any(v is None for v in out) else [int(v) for v in out if v is not None]
    legacy = options.get("ams_mapping")
    if (
        isinstance(legacy, list)
        and 0 < len(legacy) <= _MAX_FILAMENTS
        and all(isinstance(v, int) and not isinstance(v, bool) for v in legacy)
    ):
        return [v if v >= 0 else _UNMAPPED for v in legacy]
    return None


def orca_mapping(
    settings: Settings, printer_id: int | None, options: dict[str, Any]
) -> tuple[list[int] | None, list[dict[str, Any]] | None]:
    """``(ams_mapping, slots)`` for an OrcaSlicer print on ``printer_id``: the converted mapping,
    kept only when every slot exists on the real printer (an unknown slot would send the
    print to the wrong spool), plus the 1-based slots the print uses for the review card."""
    mapping = convert_ams_mapping(options)
    if mapping is None:
        return None, None
    state = _printer_state(settings, printer_id)
    trays = {
        t["slot"]: t
        for t in (state or {}).get("trays") or []
        if isinstance(t, dict) and isinstance(t.get("slot"), int)
    }
    for v in mapping:
        if v in (_UNMAPPED, _EXTERNAL):
            continue
        if not 0 <= v < _MAX_GLOBAL_TRAY or (trays and v not in trays):
            log.warning(
                "orcaslicer print: slot %s is not on printer %s; mapping dropped", v, printer_id
            )
            return None, []
    slots = []
    for v in dict.fromkeys(v for v in mapping if v not in (_UNMAPPED, _EXTERNAL)):
        t = trays.get(v) or {}
        slots.append({"slot": v + 1, "color": t.get("color"), "material": t.get("material")})
    return mapping, slots


def _printer_state(settings: Settings, printer_id: int | None) -> dict | None:
    if printer_id is None:
        return None
    try:
        client = get_sync_redis(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
        try:
            return read_state_sync(client, printer_id)
        finally:
            client.close()
    except Exception:  # noqa: BLE001
        log.warning("could not read printer %s state for the OrcaSlicer mapping", printer_id)
        return None
