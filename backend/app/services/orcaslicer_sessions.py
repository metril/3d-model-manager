"""OrcaSlicer sidecar sessions (Redis-backed, one active at a time).

``create`` copies a library file to ``<exchange>/<token>/in/<name>``, records
the session under ``tdmm:orcaslicer:session:<token>`` (24 h TTL), asks the
launcher to open the file and then points ``tdmm:orcaslicer:active`` at it. Files
OrcaSlicer saves under ``<exchange>/<token>/`` are ingested by
``app.tasks.orcaslicer_exchange``. The api and orcaslicer containers must run as the
same PUID/PGID (compose) so each can read/write the other's files.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import httpx
import redis.asyncio as aioredis
from blake3 import blake3
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models.library import File, Model, Revision
from app.pipeline.sanitize3mf import QUIET_KEYS, UnsafeModel, sanitize_model
from app.services.launcher_token import launcher_headers
from app.services.server_config import ServerConfig
from app.services.slicer_naming import _safe_basename
from app.services.storage_backends import resolve_backend_for_file

logger = logging.getLogger(__name__)

SESSION_TTL_S = 24 * 3600
ACTIVE_KEY = "tdmm:orcaslicer:active"
ARRANGEABLE_EXTS = (".3mf", ".stl", ".obj", ".step", ".stp")
LAUNCHER_TIMEOUT_S = 10.0
# the launcher's /add waits up to 20s (ADD_TIMEOUT) for the handoff
LAUNCHER_ADD_TIMEOUT_S = 25.0
CREATE_LOCK_KEY = "tdmm:orcaslicer:create-lock"
CREATE_LOCK_TTL_S = 120  # copy-in of a large file + launcher round trip
_RELEASE_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
)


def session_key(token: str) -> str:
    return f"tdmm:orcaslicer:session:{token}"


@dataclass(frozen=True, slots=True)
class CreatedSession:
    token: str
    replaced: bool
    files: list[dict]  # [{"id", "name"}]
    removed_settings: list[str]

    @property
    def file_name(self) -> str:
        return self.files[0]["name"]


def record_files(rec: dict) -> list[dict]:
    """``[{id, name, source_hash}]`` of a session record; legacy single-file
    records (``file_id``/``file_name``/``source_hash``) read as a one-item list."""
    files = rec.get("files")
    if files is not None:
        return files
    if "file_id" in rec:
        return [
            {
                "id": rec["file_id"],
                "name": rec.get("file_name"),
                "source_hash": rec.get("source_hash"),
            }
        ]
    return []


def unique_basenames(rel_paths: list[str], taken: set[str] | None = None) -> list[str]:
    """Safe basenames, de-duplicated case-sensitively with `` (2)``-style suffixes."""
    used = set(taken or ())
    out: list[str] = []
    for rp in rel_paths:
        name = _safe_basename(rp)
        cand, n = name, 2
        while cand in used:
            stem, dot, ext = name.rpartition(".")
            cand = f"{stem} ({n}).{ext}" if dot and stem else f"{name} ({n})"
            n += 1
        used.add(cand)
        out.append(cand)
    return out


def _copy_in(backend, storage_path: str, dest: Path) -> tuple[str, list[str]]:
    """Writes the session's copy of a library file, without any script/print-host
    settings it carries. Returns ``(hash of the copy, key names removed)``. The copy
    appears at ``dest`` only once checked. Blocking: run in a thread."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    for d in (dest.parent.parent, dest.parent):
        d.chmod(0o775)  # mkdir's mode is umask-masked
    # dot name: hidden from the exchange watcher; same suffix for the sanitizer
    tmp = dest.with_name(f".{secrets.token_hex(8)}{dest.suffix}")
    try:
        with tmp.open("wb") as fh:
            for chunk in backend.read(storage_path):
                fh.write(chunk)
        try:
            removed = sanitize_model(tmp)
        except UnsafeModel as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "unsafe_model",
                    "message": f"{dest.name} was not opened in OrcaSlicer because it could "
                    f"not be checked for embedded scripts: {exc}.",
                },
            ) from None
        hasher = blake3()
        with tmp.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                hasher.update(chunk)
        tmp.chmod(0o664)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    if removed:
        logger.warning("removed embedded settings from %s: %s", dest.name, ", ".join(removed))
    return hasher.hexdigest(), [k for k in removed if k not in QUIET_KEYS]


async def _launcher(
    cfg: ServerConfig, method: str, path: str, *, timeout: float = LAUNCHER_TIMEOUT_S, **kw
) -> httpx.Response:
    headers = launcher_headers(cfg)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as c:
            return await c.request(
                method, f"{cfg.orcaslicer_launcher_url.rstrip('/')}{path}", headers=headers, **kw
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail={"code": "launcher_unreachable"}
        ) from exc


async def notify_provision(cfg: ServerConfig, *, attempts: int = 4) -> bool:
    """Tell the launcher to re-read provision.json (push, not poll). Best-effort with backoff;
    the launcher also re-checks for a few minutes after its own boot."""
    delay = 1.0
    for i in range(attempts):
        try:
            if (await _launcher(cfg, "POST", "/provision", timeout=5.0)).status_code == 200:
                return True
        except HTTPException:
            pass
        if i < attempts - 1:
            await asyncio.sleep(delay)
            delay *= 3
    return False


async def launcher_get(cfg: ServerConfig, path: str) -> httpx.Response:
    return await _launcher(cfg, "GET", path, timeout=3.0)


async def _locked(r: aioredis.Redis):
    lock_token = secrets.token_hex(8)
    if not await r.set(CREATE_LOCK_KEY, lock_token, nx=True, ex=CREATE_LOCK_TTL_S):
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "orcaslicer_busy"})
    return lock_token


async def _unlock(r: aioredis.Redis, lock_token: str) -> None:
    # compare-and-delete: never release a lock that expired and was re-taken
    await r.eval(_RELEASE_LUA, 1, CREATE_LOCK_KEY, lock_token)


async def create(
    db: AsyncSession,
    settings: Settings,
    cfg: ServerConfig,
    r: aioredis.Redis,
    *,
    model: Model,
    revision: Revision,
    files: list[File],
    user_id: int,
    printer_id: int | None = None,
    filaments: dict | None = None,
) -> CreatedSession:
    """``printer_id``/``filaments``: the printer chosen for this session and its loaded
    filaments, preloaded into OrcaSlicer by the launcher (older launchers ignore them)."""
    lock_token = await _locked(r)
    try:
        return await _create(
            db, settings, cfg, r, model, revision, files, user_id, printer_id, filaments
        )
    finally:
        await _unlock(r, lock_token)


async def _create(
    db, settings, cfg, r, model, revision, files, user_id, printer_id=None, filaments=None
) -> CreatedSession:
    token = secrets.token_urlsafe(16)
    names = unique_basenames([f.rel_path for f in files])
    root = settings.orcaslicer_exchange_dir / token
    record = {
        "model_id": model.id,
        "model_slug": model.slug,
        "revision_id": revision.id,
        "files": [
            {"id": f.id, "name": n, "source_hash": f.blob_hash}
            for f, n in zip(files, names, strict=True)
        ],
        "user_id": user_id,
        "created_at": datetime.now(UTC).isoformat(),
        "printer_id": printer_id,
    }
    # printer_id: the printer OrcaSlicer selects on start (its proxy identity); None = first
    open_body: dict = {
        "paths": [f"/exchange/{token}/in/{n}" for n in names],
        "printer_id": printer_id,
    }
    if filaments:
        open_body["filaments"] = filaments
    removed: set[str] = set()
    try:
        for f, n, entry in zip(files, names, record["files"], strict=True):
            backend = await resolve_backend_for_file(db, settings, f)
            entry["copy_hash"], keys = await anyio.to_thread.run_sync(
                _copy_in, backend, f.storage_path, root / "in" / n
            )
            removed.update(keys)
        await r.set(session_key(token), json.dumps(record), ex=SESSION_TTL_S)
        resp = await _launcher(
            cfg,
            "POST",
            "/open",
            json=open_body,
        )
        if resp.status_code == 409:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "launcher_busy"})
        if resp.status_code != 202:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, detail={"code": "launcher_unreachable"}
            )
    except BaseException:
        await r.delete(session_key(token))
        await anyio.to_thread.run_sync(lambda: shutil.rmtree(root, ignore_errors=True))
        raise
    # The previous session's record is left to expire so a late save still lands.
    prev = await r.getset(ACTIVE_KEY, token)
    await r.expire(ACTIVE_KEY, SESSION_TTL_S)
    return CreatedSession(
        token=token,
        replaced=prev is not None,
        files=[{"id": f["id"], "name": f["name"]} for f in record["files"]],
        removed_settings=sorted(removed),
    )


async def add(
    db: AsyncSession,
    settings: Settings,
    cfg: ServerConfig,
    r: aioredis.Redis,
    *,
    model: Model,
    file: File,
    filaments: dict | None = None,
) -> dict:
    """Add ``file`` to the active session (same model only). Returns
    ``{"mode": "handoff"|"import", "file": {"id", "name"}, "token", "files"}``.

    "handoff": the launcher forwarded the file to the running OrcaSlicer (single_instance).
    "import": any launcher failure; the user imports from ``in/`` (File -> Import).
    """
    lock_token = await _locked(r)
    try:
        rec = await get_active(r)
        if rec is None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "no_session"})
        if rec["model_id"] != model.id:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "session_other_model"})
        if file.revision_id != rec["revision_id"]:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "session_other_revision"})
        files = record_files(rec)
        if any(f["id"] == file.id for f in files):
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "already_in_session"})
        token = rec["token"]
        in_dir = settings.orcaslicer_exchange_dir / token / "in"

        def _existing() -> set[str]:
            try:
                return set(os.listdir(in_dir))
            except FileNotFoundError:
                return set()

        taken = {f["name"] for f in files} | await anyio.to_thread.run_sync(_existing)
        (name,) = unique_basenames([file.rel_path], taken)
        dest = in_dir / name
        backend = await resolve_backend_for_file(db, settings, file)
        copy_hash, removed = await anyio.to_thread.run_sync(
            _copy_in, backend, file.storage_path, dest
        )
        entry = {"id": file.id, "name": name, "source_hash": file.blob_hash}
        files = [*files, {**entry, "copy_hash": copy_hash}]
        new_rec = {k: v for k, v in rec.items() if k not in ("token", "expires_at")}
        for legacy in ("file_id", "file_name", "source_hash"):
            new_rec.pop(legacy, None)
        new_rec["files"] = files
        if not await r.set(session_key(token), json.dumps(new_rec), xx=True, keepttl=True):
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"code": "no_session"})
        lpath = f"/exchange/{token}/in/{name}"
        mode = "import"
        preload = None
        add_body: dict = {"path": lpath}
        if filaments:  # re-resolved on every add; the launcher reports the outcome
            add_body["filaments"] = filaments
        try:  # never fail the add because of the handoff (404 old launcher, 409, 5xx, network)
            resp = await _launcher(
                cfg, "POST", "/add", json=add_body, timeout=LAUNCHER_ADD_TIMEOUT_S
            )
            if resp.status_code == status.HTTP_202_ACCEPTED:
                mode = "handoff"
                with contextlib.suppress(ValueError, AttributeError):
                    preload = resp.json().get("preload")
        except HTTPException:
            pass
        if mode == "import":
            # best-effort: let OrcaSlicer's user read the new file (older launchers 404)
            with contextlib.suppress(HTTPException):
                await _launcher(cfg, "POST", "/chown", json={"path": lpath})
        return {
            "mode": mode,
            "preload": preload,
            "removed_settings": removed,
            "token": token,
            "file": {"id": file.id, "name": name},
            "files": [{"id": f["id"], "name": f["name"]} for f in files],
        }
    finally:
        await _unlock(r, lock_token)


async def get_active(r: aioredis.Redis) -> dict | None:
    token = await r.get(ACTIVE_KEY)
    if token is None:
        return None
    token = token.decode() if isinstance(token, bytes) else token
    raw = await r.get(session_key(token))
    if raw is None:
        await r.delete(ACTIVE_KEY)
        return None
    rec = json.loads(raw)
    created = datetime.fromisoformat(rec["created_at"])
    rec["token"] = token
    rec["files"] = record_files(rec)
    rec["expires_at"] = (created + timedelta(seconds=SESSION_TTL_S)).isoformat()
    return rec


async def end(cfg: ServerConfig, r: aioredis.Redis) -> None:
    """Stop OrcaSlicer and clear the active pointer. The session record stays
    (until its TTL) so a late save still lands; files stay for the sweeper."""
    if cfg.orcaslicer_enabled:
        # clearing our state matters more than a dead launcher
        with contextlib.suppress(HTTPException):
            await _launcher(cfg, "POST", "/stop")
    await r.delete(ACTIVE_KEY)
