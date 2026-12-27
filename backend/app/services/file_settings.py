"""Slicing with a 3MF's own process settings (``file_settings``): what the file
embeds, a per-blob cache of that, and the checks that make the option safe."""

from __future__ import annotations

import io
import re
import time
import zipfile
from collections import OrderedDict
from collections.abc import Iterable

import anyio
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Blob, File
from app.models.enums import BlobFormat, ProfileKind
from app.models.slicing import SlicerProfile
from app.pipeline import plates3mf
from app.schemas.slice_overrides import layer_height_problem
from app.services.profile_names import is_ai_name

_CACHE_MAX = 512
# blob hash -> embedded summary (``None`` = none). Blobs are content-addressed,
# so an entry never goes stale.
_cache: OrderedDict[str, dict | None] = OrderedDict()
# Briefly remember a storage failure so a list view doesn't retry every request.
_FAIL_TTL_S = 30.0
_failed: dict[str, float] = {}
# Bump when the summary's shape changes.
SUMMARY_VERSION = 3


def _cache_key(blob_hash: str) -> str:
    return f"v{SUMMARY_VERSION}:{blob_hash}"


def _remember(blob_hash: str, value: dict | None) -> None:
    key = _cache_key(blob_hash)
    _cache[key] = value
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)


def _read_ranged(backend, storage_path: str) -> dict | None:
    from app.services.derivatives import _RangedReader

    reader = io.BufferedReader(_RangedReader(backend, storage_path), buffer_size=1 << 16)
    try:
        with zipfile.ZipFile(reader) as zf:
            return plates3mf.read_embedded_process(zf)
    finally:
        reader.close()


def _read_ranged_config(backend, storage_path: str) -> dict | None:
    from app.services.derivatives import _RangedReader

    reader = io.BufferedReader(_RangedReader(backend, storage_path), buffer_size=1 << 16)
    try:
        with zipfile.ZipFile(reader) as zf:
            return plates3mf.read_project_settings(zf)
    finally:
        reader.close()


async def project_config_for_file(db: AsyncSession, settings: Settings, file: File) -> dict:
    """The raw ``project_settings.config`` of a 3MF file. Raises ``ValueError``
    when it is missing, empty or unreadable."""
    from app.services.storage_backends import resolve_backend_for_file

    if file.verified_at is None:
        raise ValueError("project settings unreadable")
    try:
        backend = await resolve_backend_for_file(db, settings, file)
        cfg = await anyio.to_thread.run_sync(_read_ranged_config, backend, file.storage_path)
    except Exception as exc:
        raise ValueError("project settings unreadable") from exc
    if not cfg:
        raise ValueError("project settings empty")
    return cfg


async def embedded_for_file(
    db: AsyncSession, settings: Settings, file: File, blob: Blob
) -> dict | None:
    """The raw 3MF's embedded process summary; ``None`` for any other format or
    a 3MF without usable project settings. Cached by blob hash."""
    if blob.format != BlobFormat.THREEMF or file.verified_at is None:
        return None
    key = _cache_key(blob.hash)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    if _failed.get(key, 0.0) > time.monotonic():
        return None
    from app.services.storage_backends import resolve_backend_for_file

    try:
        backend = await resolve_backend_for_file(db, settings, file)
        value = await anyio.to_thread.run_sync(_read_ranged, backend, file.storage_path)
    except Exception:  # best-effort; remember the failure only briefly
        _failed[key] = time.monotonic() + _FAIL_TTL_S
        if len(_failed) > _CACHE_MAX:
            now = time.monotonic()
            for k in [k for k, t in _failed.items() if t <= now]:
                del _failed[k]
        return None
    _failed.pop(key, None)
    _remember(blob.hash, value)
    return value


async def embedded_for_files(
    db: AsyncSession, settings: Settings, files: Iterable[File]
) -> dict[int, dict | None]:
    """``{file_id: summary}`` for the 3MF-format files among ``files`` (their
    ``blob`` already loaded). One zip read per DISTINCT uncached blob, none once
    cached; other formats are absent."""
    out: dict[int, dict | None] = {}
    by_hash: dict[str, dict | None] = {}
    for f in files:
        blob = f.blob
        if blob is None or blob.format != BlobFormat.THREEMF:
            continue
        if blob.hash not in by_hash:
            by_hash[blob.hash] = await embedded_for_file(db, settings, f, blob)
        out[f.id] = by_hash[blob.hash]
    return out


def unusable_reason(embedded: dict | None, printer_profile: SlicerProfile | None) -> str | None:
    """Why slicing with the file's settings on this recipe's printer would be
    wrong, or ``None``. Pure so the sync slice task shares it."""
    if embedded is None:
        return (
            "file_settings_unavailable: only a 3MF with project settings can keep its own settings"
        )
    file_nozzle = embedded.get("nozzle_mm")
    printer_nozzle = printer_profile.nozzle_mm if printer_profile is not None else None
    if (
        file_nozzle is not None
        and printer_nozzle is not None
        and abs(file_nozzle - printer_nozzle) > 1e-3
    ):
        return (
            f"file_settings_nozzle_mismatch: the file is set up for a {file_nozzle:g} mm nozzle "
            f"but the recipe's printer uses {printer_nozzle:g} mm"
        )
    return None


def resolve_printer_profile(
    session: Session, printer, embedded: dict | None
) -> SlicerProfile | None:
    """The printer profile to slice a file with when no recipe names one: a
    profile for the target/assigned printer's model + nozzle (the one named like
    the file's ``printer_settings_id`` first); with no printer, the profile
    named exactly like the file's ``printer_settings_id``. ``None`` when
    nothing resolves."""
    from app.services import slicer_profiles

    wanted = (embedded or {}).get("printer_settings_id")
    if printer is not None and printer.model:
        key = slicer_profiles.model_key(printer.model)
        nozzle = printer.nozzle_mm or (embedded or {}).get("nozzle_mm")
        rows = session.scalars(
            select(SlicerProfile).where(SlicerProfile.kind == ProfileKind.PRINTER)
        ).all()
        cands = [
            p
            for p in rows
            if key is not None
            and (p.printer_model_key == key or slicer_profiles.model_key(p.printer_model) == key)
            and slicer_profiles.nozzle_fits(p.nozzle_mm, nozzle)
        ]
        if cands:
            # An AI-made copy is picked only when nothing else fits.
            first = min(cands, key=lambda p: (is_ai_name(p.name), p.name))
            return next((p for p in cands if p.name == wanted), first)
    if printer is not None:
        return None  # a target printer never silently falls back to the file's own
    if wanted:
        return session.scalars(
            select(SlicerProfile).where(
                SlicerProfile.kind == ProfileKind.PRINTER, SlicerProfile.name == wanted
            )
        ).first()
    return None


async def require_usable(
    db: AsyncSession,
    settings: Settings,
    file: File,
    printer_profile_id: int | None,
    printer_id: int | None = None,
    overrides: dict | None = None,
) -> None:
    """422 unless ``file`` is a 3MF with project settings whose nozzle matches
    the printer profile (the recipe's, or -- with no recipe -- the one resolved
    for ``printer_id`` / the file's own ``printer_settings_id``)."""
    from app.models import Printer

    blob = await db.get(Blob, file.blob_hash)
    embedded = await embedded_for_file(db, settings, file, blob) if blob is not None else None
    profile = await db.get(SlicerProfile, printer_profile_id) if printer_profile_id else None
    if profile is None and printer_profile_id is None and embedded is not None:
        printer = await db.get(Printer, printer_id) if printer_id is not None else None
        if printer_id is not None and printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"printer {printer_id} not found")
        profile = await db.run_sync(lambda s: resolve_printer_profile(s, printer, embedded))
        if profile is None:
            target = (
                f"{printer.name} (model + nozzle)"
                if printer is not None
                else f"the file's printer {embedded.get('printer_settings_id')!r}"
            )
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "file_settings_printer_profile_unresolved: no synced printer profile "
                f"matches {target}",
            )
    reason = unusable_reason(embedded, profile)
    if reason is None:
        nozzle = profile.nozzle_mm if profile is not None else None
        nozzle = nozzle or (embedded or {}).get("nozzle_mm")
        reason = layer_height_problem(overrides, nozzle)
    if reason is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, reason)


_META_KEY_RE = re.compile(
    r"^(name|from|inherits|include|version|type|instantiation|setting_id|description"
    r"|renamed_from|compatible_.*|.*_settings_id)$"
)
_NON_PROCESS_KEY_RE = re.compile(
    r"^(filament_.*|nozzle_.*|machine_.*|printer_.*|.*_plate_temp.*|curr_bed_type"
    r"|different_settings_to_system|.*_settings_id|inherits|name|from|version"
    r"|compatible_.*|print_compatible_printers|upward_compatible_machine"
    r"|default_filament_.*|.*_vendor|.*_ids)$"
)


def process_key_set(
    cfg: dict,
    process_profiles: dict[str, dict],
    print_settings_id: str | None,
    other_keys: Iterable[str] = (),
) -> set[str]:
    """Which ``project_settings`` keys are process settings: the keys of the
    (inherit-resolved) process profile named like the file's
    ``print_settings_id`` UNION the keys of every synced process profile (a
    user-changed Orca-only key may be absent from the named preset); with no
    synced process profile at all, every key that isn't printer/filament/
    bookkeeping (``other_keys`` are the keys of any synced printer/filament
    profile)."""
    from app.services import slicer_profiles

    keys: set[str] = set()
    if print_settings_id and print_settings_id in process_profiles:
        try:
            keys = set(slicer_profiles.resolve(print_settings_id, process_profiles))
        except slicer_profiles.ProfileImportError:
            keys = set(process_profiles[print_settings_id])
    for data in process_profiles.values():
        keys |= set(data)
    if not process_profiles:
        excluded = set(other_keys)
        keys = {k for k in cfg if k not in excluded and not _NON_PROCESS_KEY_RE.match(k)}
    return {k for k in keys if not _META_KEY_RE.match(k) and k in cfg}


def build_process_data(cfg: dict, keys: Iterable[str], overrides: dict | None) -> dict:
    """The file's values for every process key, then the overrides on top."""
    from app.schemas.slice_overrides import process_patch

    return {**{k: cfg[k] for k in keys if k in cfg}, **process_patch(overrides)}


def recipe_settings_summary(
    process: dict,
    filaments: list[tuple[str | None, dict | None]],
    printer_name: str | None,
    process_name: str | None,
) -> dict:
    """The embedded-summary shape for a recipe: ``process`` is the resolved
    process profile, ``filaments`` one ``(profile name, resolved profile)`` per
    slot. Missing or mistyped values are ``None``."""
    first = plates3mf._first
    colours = []
    for _name, data in filaments:
        d = data or {}
        colours.append(first(d.get("default_filament_colour")) or first(d.get("filament_colour")))
    cfg = {
        "filament_settings_id": [n for n, _d in filaments],
        "filament_type": [first((d or {}).get("filament_type")) for _n, d in filaments],
        "filament_colour": colours,
    }
    return {
        "settings": plates3mf.process_settings_summary(process),
        "filaments": plates3mf.filament_summary(cfg),
        "printer_settings_id": printer_name,
        "print_settings_id": process_name,
    }
