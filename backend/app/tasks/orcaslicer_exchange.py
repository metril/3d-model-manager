"""``scan_orcaslicer_exchange``: ingest files the OrcaSlicer sidecar saved under
``<orcaslicer_exchange_dir>/<token>/`` back into the model/revision the session
was opened from, and sweep expired session directories.

Mirrors ``app.tasks.slicer_watch`` (mtime-stability gate, temp-name skip,
``.imported/``/``.failed/`` terminal dirs, Redis singleton lock, per-file
isolation) but resolves the destination from the Redis session record
(``tdmm:orcaslicer:session:<token>``) instead of the filename. ``<token>/in/``
(the input copy) and dot-dirs are never scanned. A sliced ``.gcode.3mf``
needs no special marking: ``layout.infer_blob_kind_format`` classifies it
as sliced by name, exactly as for every other ingest path.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path

from blake3 import blake3
from redis import Redis
from sqlalchemy import select

from app.config import Settings, get_settings
from app.importers.download import stage_local_file
from app.models.enums import BlobFormat, BlobKind
from app.models.library import File, Model, Revision
from app.services import events, library
from app.services.layout import classify_blob
from app.services.orcaslicer_sessions import ACTIVE_KEY, SESSION_TTL_S, record_files, session_key
from app.services.redis_pool import get_sync_redis
from app.services.server_config import current_sync
from app.services.slicer_naming import _safe_basename
from app.tasks import base
from app.tasks.celery_app import celery_app
from app.tasks.slicer_watch import (
    FAILED_DIRNAME,
    IMPORTED_DIRNAME,
    _looks_like_temp_file,
    _move_to,
)

logger = logging.getLogger(__name__)

ORCASLICER_SCAN_LOCK_KEY = "tdmm:orcaslicer:scan:lock"
_LOCK_TIMEOUT_S = 600
INPUT_DIRNAME = "in"
SEEN_KEY = "tdmm:orcaslicer:seen:{token}"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,24}")


def _return_files(token_dir: Path) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(token_dir):
        at_top = Path(dirpath) == token_dir
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and not (at_top and d == INPUT_DIRNAME)
        )
        out.extend(Path(dirpath) / f for f in sorted(filenames))
    return out


def _unique_rel_path(taken: set[str], name: str) -> str:
    stem, suffix = (
        (name[:-10], name[-10:])
        if name.lower().endswith(".gcode.3mf")
        else (
            Path(name).stem,
            Path(name).suffix,
        )
    )
    candidate, n = name, 1
    while candidate in taken:
        candidate = f"{stem} (orcaslicer){suffix}" if n == 1 else f"{stem} (orcaslicer {n}){suffix}"
        n += 1
    return candidate


def _import_one_orcaslicer(settings: Settings, entry: Path, rec: dict) -> dict | None:
    """Attach ``entry`` to the session's revision. Returns the event payload,
    or ``None`` when identical bytes are already on that revision."""
    name = _safe_basename(entry.name)
    kind, format_ = classify_blob(name, entry)
    if (kind is BlobKind.OTHER and format_ is BlobFormat.OTHER) or kind is BlobKind.DOC:
        raise ValueError(f"unsupported file {name!r}")
    staged = stage_local_file(settings, entry, rel_path=name)
    try:
        with base.sync_session() as s:
            model = s.get(Model, rec["model_id"])
            revision = s.get(Revision, rec["revision_id"])
        if revision is not None and revision.deleted_at:
            revision = None
            if model is None or model.deleted_at is not None or revision is None:
                raise LookupError("session target model/revision is gone")
            rows = s.execute(
                select(File.rel_path, File.blob_hash).where(File.revision_id == revision.id)
            ).all()
            # also an untouched copy of a session input (cleaned, so not the library's bytes)
            copies = {f.get("copy_hash") for f in record_files(rec)}
            if staged.blob_hash in copies or any(h == staged.blob_hash for _, h in rows):
                staged.spool_path.unlink(missing_ok=True)
                return None
            staged = replace(staged, rel_path=_unique_rel_path({p for p, _ in rows}, name))
            file = library.store_imported_file_sync(
                s, model=model, revision=revision, staged=staged
            )
            return {
                "type": "orcaslicer.file_returned",
                "model_slug": model.slug,
                "model_id": model.id,
                "file_id": file.id,
                "name": file.rel_path,
                "sliced": format_ is BlobFormat.GCODE_3MF,
            }
    except Exception:
        staged.spool_path.unlink(missing_ok=True)
        raise


def _file_hash(path: Path) -> str:
    h = blake3()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _stable(settings: Settings, entry: Path, now: float) -> os.stat_result | None:
    if entry.name.startswith(".") or _looks_like_temp_file(entry.name):
        return None
    try:
        st = entry.stat()
    except FileNotFoundError:
        return None
    return None if now - st.st_mtime < settings.watch_stable_s else st


def _ingest(
    settings: Settings, client: Redis, entry: Path, token: str, token_dir: Path, *, move: bool
) -> bool:
    """Import ``entry`` into the session ``token`` resolves to. ``move`` False
    keeps the file in place (OrcaSlicer still has it open)."""
    raw = client.get(session_key(token))
    if raw is None:
        logger.warning("orcaslicer exchange: no session for %r, quarantining", entry)
        if move:
            _move_to(entry, token_dir / FAILED_DIRNAME)
        return False
    try:
        payload = _import_one_orcaslicer(settings, entry, json.loads(raw))
    except Exception:
        logger.exception("orcaslicer exchange: failed to import %r", entry)
        if move:
            _move_to(entry, token_dir / FAILED_DIRNAME)
        return False
    if payload is not None:
        events.publish_event_sync(settings.redis_url, payload)
    if move:
        token_dir.mkdir(exist_ok=True)
        _move_to(entry, token_dir / IMPORTED_DIRNAME)
    return True


def _scan_input_saves(settings: Settings, client: Redis, token_dir: Path, now: float) -> None:
    """Saves OrcaSlicer writes into ``in/``: ingest each file once per change
    and leave it where it is. A copied-in input (Ctrl+S rewrites it in place)
    counts only when its content differs from its own original; any other
    name (e.g. ``pod.3mf`` saved beside ``pod.stl``) is a new save. Content
    already in the revision is deduped on import."""
    in_dir = token_dir / INPUT_DIRNAME
    if not in_dir.is_dir():
        return
    token = token_dir.name
    raw = client.get(session_key(token))
    if raw is None:
        return
    # compare with what was written into in/: the cleaned copy (older records: the original)
    hashes = {
        f["name"]: f.get("copy_hash") or f.get("source_hash") for f in record_files(json.loads(raw))
    }
    seen_key = SEEN_KEY.format(token=token)
    for entry in sorted(p for p in in_dir.iterdir() if p.is_file()):
        source_hash = hashes.get(entry.name)  # None: a new file saved into in/
        st = _stable(settings, entry, now)
        if st is None:
            continue
        sig = f"{st.st_mtime_ns}:{st.st_size}"
        prev = client.hget(seen_key, entry.name)
        prev_sig, _, prev_hash = (prev.decode() if prev else "::").rpartition(":")
        if prev and prev_sig == sig:
            continue
        digest = _file_hash(entry)
        if digest != source_hash and digest != prev_hash:
            _ingest(settings, client, entry, token, token_dir, move=False)
        client.hset(seen_key, entry.name, f"{sig}:{digest}")
        client.expire(seen_key, SESSION_TTL_S)


def _scan_once(settings: Settings, client: Redis) -> None:
    root = settings.orcaslicer_exchange_dir
    now = time.time()
    active = client.get(ACTIVE_KEY)
    active_token = active.decode() if active else None
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_file():
            # Stray file in the exchange root: belongs to the active session, if any.
            if active_token and TOKEN_RE.fullmatch(active_token) and _stable(settings, entry, now):
                _ingest(settings, client, entry, active_token, root / active_token, move=True)
            continue
        token_dir = entry
        if not entry.is_dir() or not TOKEN_RE.fullmatch(entry.name):
            continue  # never touch (or sweep) anything that is not a session dir
        try:
            if now - token_dir.stat().st_mtime > SESSION_TTL_S:
                shutil.rmtree(token_dir, ignore_errors=True)  # sweeper
                continue
        except FileNotFoundError:
            continue
        _scan_input_saves(settings, client, token_dir, now)
        for f in _return_files(token_dir):
            if _stable(settings, f, now) is not None:
                _ingest(settings, client, f, token_dir.name, token_dir, move=True)


@celery_app.task(name="app.tasks.orcaslicer_exchange.scan_orcaslicer_exchange")
def scan_orcaslicer_exchange() -> None:
    settings = get_settings()
    root = settings.orcaslicer_exchange_dir
    if not current_sync(settings).orcaslicer_enabled or not root.is_dir():
        return
    client = get_sync_redis(settings.redis_url)
    try:
        lock = client.lock(ORCASLICER_SCAN_LOCK_KEY, timeout=_LOCK_TIMEOUT_S, blocking=False)
        if not lock.acquire(blocking=False):
            return
        try:
            _scan_once(settings, client)
        finally:
            with contextlib.suppress(Exception):
                lock.release()
    finally:
        with contextlib.suppress(Exception):
            client.close()
