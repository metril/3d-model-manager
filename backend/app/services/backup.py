"""Backups (Q7): ``pg_dump`` + a settings JSON export, written through the
configured storage backend under ``backups/<stamp>/``, optionally pushed to a
git host. The DB is NEVER auto-restored; only the settings JSON can be
re-applied (``restore_settings``). Manual DB restore: see the Q7 plan doc."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import BackupRun, Setting
from app.services import git_backup, schedules, two_factor
from app.services import settings_store as store
from app.services.mcp_guard import deny_over_mcp
from app.services.notify import events
from app.services.ops_settings import OpsConfig, get_ops_config_sync
from app.services.server_config import config_from_row, get_server_config_sync
from app.services.storage_backends import (
    backend_for_id_sync,
    list_backends_sync,
    resolve_default_backend_sync,
)
from app.storage.base import StorageBackend
from app.storage.errors import StorageKeyNotFound

log = logging.getLogger(__name__)

PREFIX = "backups"
DUMP_TIMEOUT_S = 1800
# Rows never exported/restored: transient or derived caches.
_SKIP_SETTINGS = {"update_cache"}
# Never restored: would silently repoint/replace the live storage backend config.
_NO_RESTORE = _SKIP_SETTINGS | {"storage"}
# A run still "running" past the task hard limit (+ margin) was killed.
STALE_AFTER_S = 2100


class BackupError(Exception):
    pass


def pg_args(database_url: str) -> tuple[list[str], dict[str, str]]:
    """libpq connection args + env for ``pg_dump`` from ``DATABASE_URL``
    (password via ``PGPASSWORD``, never on the command line)."""
    u = urlsplit(database_url.replace("+asyncpg", "").replace("+psycopg", ""))
    args = ["--host", u.hostname or "localhost", "--port", str(u.port or 5432)]
    if u.username:
        args += ["--username", unquote(u.username)]
    args += ["--dbname", (u.path or "/").lstrip("/")]
    env = dict(os.environ)
    if u.password:
        env["PGPASSWORD"] = unquote(u.password)
    return args, env


def dump_database(settings: Settings, dest: Path) -> None:
    args, env = pg_args(settings.database_url)
    cmd = ["pg_dump", "--format=custom", "--no-owner", *args]
    try:
        with dest.open("wb") as fh:
            proc = subprocess.run(  # noqa: S603 -- fixed argv, no shell
                cmd,
                stdout=fh,
                stderr=subprocess.PIPE,
                env=env,
                timeout=DUMP_TIMEOUT_S,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError("pg_dump could not run") from None
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode(errors="replace").strip().splitlines()[-1:]
        raise BackupError(f"pg_dump failed: {tail[0][:200] if tail else proc.returncode}")


def export_settings(session: Session) -> dict:
    rows = session.scalars(select(Setting).order_by(Setting.key)).all()
    return {r.key: r.value for r in rows if r.key not in _SKIP_SETTINGS}


def _chunks(path: Path, size: int = 1 << 20) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while chunk := fh.read(size):
            yield chunk


def _run_backends(session: Session, settings: Settings, run: BackupRun) -> list[StorageBackend]:
    """Where ``run``'s files can be: the backend it was written to, or every
    backend (default first) for a run that didn't record one."""
    if run.backend_id is not None:
        return [backend_for_id_sync(session, settings, run.backend_id)]
    rows = sorted(list_backends_sync(session), key=lambda r: not r.is_default)
    if not rows:
        return [resolve_default_backend_sync(session, settings)[0]]
    return [backend_for_id_sync(session, settings, r.id) for r in rows]


def _prune(session: Session, settings: Settings, keep: int) -> None:
    runs = session.scalars(
        select(BackupRun)
        .where(BackupRun.status == "ok", BackupRun.location.is_not(None))
        .order_by(BackupRun.id.desc())
    ).all()
    if keep < 1:
        raise ValueError(f"keep must be at least 1, got {keep}")
    for run in runs[keep:]:
        try:
            for backend in _run_backends(session, settings, run):
                for entry in list(backend.walk(run.location)):
                    # Two backends may be one store: already gone is fine.
                    with contextlib.suppress(StorageKeyNotFound):
                        backend.delete(entry.key)
        except Exception:  # noqa: BLE001 -- pruning is best-effort
            log.warning("backup prune failed for run %s", run.id)
            continue
        run.location = None
        run.status = "pruned"


GIT_PUSH_ATTEMPTS = 3
GIT_RETRY_DELAY_S = 2.0
# After consecutive failures, wait min(interval, BASE * 2^(n-1)) before retrying.
FAIL_BACKOFF_BASE_S = 15 * 60


def _git_push(cfg: OpsConfig, stamp: str, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        for attempt in range(1, GIT_PUSH_ATTEMPTS + 1):
            try:
                git_backup.push_file(
                    provider=cfg.git_provider or "",
                    base_url=cfg.git_base_url,
                    repo=cfg.git_repo or "",
                    branch=cfg.git_branch,
                    token=cfg.git_token or "",
                    path=f"tdmm-backups/{name}",
                    content=content,
                    message=f"backup {stamp}",
                )
                break
            except git_backup.GitPushError:
                if attempt == GIT_PUSH_ATTEMPTS:
                    raise
                time.sleep(GIT_RETRY_DELAY_S * attempt)


def _discard_partial(backend: StorageBackend, prefix: str) -> None:
    """Remove whatever a failed run managed to write (best-effort)."""
    try:
        for entry in list(backend.walk(prefix)):
            backend.delete(entry.key)
    except Exception:  # noqa: BLE001
        log.warning("could not remove partial backup %s", prefix)


def new_run(session: Session, kind: str, user_id: int | None) -> BackupRun:
    run = BackupRun(kind=kind, status="running", created_by_user_id=user_id)
    session.add(run)
    session.commit()
    return run


def run_backup(session: Session, settings: Settings, run_id: int) -> BackupRun:
    run = session.get(BackupRun, run_id)
    if run is None:
        raise BackupError("backup run not found")
    cfg = get_ops_config_sync(session, settings)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"{PREFIX}/{stamp}-{run.id}"
    backend = None
    stored = False  # True once the dump + settings are safely in storage
    try:
        backend, backend_id = resolve_default_backend_sync(session, settings)
        settings_json = json.dumps(export_settings(session), indent=2, sort_keys=True).encode()
        with tempfile.TemporaryDirectory(prefix="tdmm-backup-") as tmp:
            dump = Path(tmp) / "db.dump"
            dump_database(settings, dump)
            size = dump.stat().st_size + len(settings_json)
            backend.write(f"{prefix}/db.dump", _chunks(dump))
            backend.write(f"{prefix}/settings.json", iter([settings_json]))
            run.location, run.size_bytes = prefix, size
            run.backend_id = backend_id
            # The backup itself is safe in storage; a git push problem is a
            # warning on an otherwise-ok run, not a failed backup.
            run.status, run.error = "ok", None
            stored = True
            if cfg.git_active:
                try:
                    files = {f"{stamp}/settings.json": settings_json}
                    too_big = False
                    if cfg.git_push_dump:
                        too_big = dump.stat().st_size > git_backup.MAX_FILE_BYTES
                        if not too_big:
                            files[f"{stamp}/db.dump"] = dump.read_bytes()
                    _git_push(cfg, stamp, files)
                    run.git_pushed = True
                    if too_big:
                        run.git_dump_skipped = True
                        limit = git_backup.MAX_FILE_BYTES // (1024 * 1024)
                        run.error = (
                            f"git push left out the database: the dump is over {limit} MB "
                            "(settings only)"
                        )
                except git_backup.GitPushError as exc:
                    run.git_pushed = False
                    run.error = f"git push failed: {exc}"[:500]
                except Exception:  # noqa: BLE001 -- the stored backup stays ok
                    log.exception("backup run %s: git push crashed", run.id)
                    run.git_pushed = False
                    run.error = "git push failed (see logs)"
        try:
            # Strict read of the keep count, right before deleting. A bad value
            # never stops a backup being made; it only skips (and reports) pruning.
            try:
                keep = schedules.require_field(session, settings, "backups", "keep")
            except schedules.InvalidSettings as exc:
                run.error = run.error or f"old backups were not pruned: {exc}"[:500]
            else:
                _prune(session, settings, keep)
        except Exception:  # noqa: BLE001 -- pruning never fails a stored backup
            log.exception("backup run %s: prune failed", run.id)
            session.rollback()
            run.error = run.error or "prune failed (see logs)"
    except BackupError as exc:
        run.status = "failed"
        run.error = str(exc)[:500]
        if backend is not None and not stored:
            _discard_partial(backend, prefix)
        run.location = None
    except Exception:  # noqa: BLE001
        log.exception("backup run %s failed", run.id)
        run.status = "failed"
        run.error = "unexpected error (see logs)"
        if backend is not None and not stored:
            _discard_partial(backend, prefix)
        run.location = None
    run.finished_at = datetime.now(UTC)
    session.commit()
    if run.status == "failed":
        events.emit("backup_failed", payload={"error": run.error})
    return run


def _read_settings(session: Session, settings: Settings, run: BackupRun) -> object:
    key = f"{run.location}/settings.json"
    try:
        for backend in _run_backends(session, settings, run):
            try:
                return json.loads(b"".join(backend.read(key)))
            except StorageKeyNotFound:
                continue
    except Exception:  # noqa: BLE001 -- unreachable storage or a damaged file
        log.warning("restore: could not read %s", key, exc_info=True)
        raise BackupError(
            "settings.json could not be read; check the storage backend it was written to"
        ) from None
    raise BackupError("settings.json is missing from the storage it was written to")


def _guard_email_2fa(session: Session, restored: object) -> None:
    """Refuse a restore that would break outgoing mail while accounts depend on
    it to sign in."""
    if not isinstance(restored, dict) or not get_server_config_sync(session).smtp.configured:
        return
    smtp = config_from_row(restored).smtp
    # A password saved under another key is dropped on load: mail would fail.
    lost = bool((restored.get("smtp") or {}).get("password")) and smtp.password is None
    if smtp.configured and not lost:
        return
    if n := session.scalar(two_factor.email_only_count()):
        raise BackupError(two_factor.smtp_required_message(n))


def restore_settings(session: Session, settings: Settings, run: BackupRun) -> int:
    """Re-apply the settings JSON of ``run`` (upsert per key; keys absent from
    the file are left alone). Returns the number of keys restored."""
    deny_over_mcp()
    if run.status != "ok" or not run.location:
        raise BackupError("backup is not available")
    data = _read_settings(session, settings, run)
    if not isinstance(data, dict):
        raise BackupError("settings.json is malformed")
    _guard_email_2fa(session, data.get("server"))
    n = 0
    schedules.lock_all_sched(session)  # lock order: job rows before the rows they adapt
    for key, value in data.items():
        if key in _NO_RESTORE or not isinstance(value, dict):
            continue
        if key.startswith("sched:"):  # job settings only; never the old run state
            value = schedules.strip_server_state(value)
        row = store.lock_row_sync(session, key)  # locked, freshly loaded
        if row is None:
            session.add(Setting(key=key, value=value))
        else:
            row.value = value
        n += 1
    # Re-arm every schedule in the same transaction: a restore must never make a
    # purge due immediately because the restored (or kept) state looks overdue.
    session.flush()
    schedules.rearm_all(session)
    session.commit()
    return n


def expire_stale(session: Session, now: datetime | None = None) -> int:
    """Fail runs stuck ``running`` past the hard time limit (worker killed)."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(seconds=STALE_AFTER_S)
    rows = session.scalars(
        select(BackupRun).where(BackupRun.status == "running", BackupRun.created_at < cutoff)
    ).all()
    for r in rows:
        r.status, r.error, r.finished_at = "failed", "timed out (worker killed)", now
    session.commit()
    for r in rows:
        events.emit("backup_failed", payload={"error": r.error})
    return len(rows)


def due(session: Session, settings: Settings, now: datetime | None = None) -> bool:
    """Scheduled-backup gate: enabled and the last non-failed run is older
    than ``backup_interval_hours`` (or none exists)."""
    raw = store.get_value_sync(session, "ops") or {}
    on, hours = raw.get("backup_enabled"), raw.get("backup_interval_hours")
    if (on is not None and not isinstance(on, bool)) or (
        hours is not None
        and not (isinstance(hours, int) and not isinstance(hours, bool) and hours >= 1)
    ):
        # An unreadable schedule value: make no backup rather than guess one.
        log.warning("scheduled backup skipped: invalid backup settings (%r, %r)", on, hours)
        return False
    cfg = get_ops_config_sync(session, settings)
    if not cfg.backup_enabled:
        return False
    now = now or datetime.now(UTC)
    expire_stale(session, now)
    if session.scalar(select(BackupRun.id).where(BackupRun.status == "running").limit(1)):
        return False
    last = session.scalar(
        select(BackupRun.created_at)
        .where(BackupRun.status.in_(("running", "ok", "pruned")))
        .order_by(BackupRun.id.desc())
        .limit(1)
    )
    interval_s = cfg.backup_interval_hours * 3600
    if not _failure_backoff_elapsed(session, now, interval_s):
        return False
    if last is None:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return (now - last).total_seconds() >= interval_s


def _failure_backoff_elapsed(session: Session, now: datetime, interval_s: int) -> bool:
    """Retry failures with exponential backoff
    (instead of a failing dump every 10 minutes)."""
    recent = session.execute(
        select(BackupRun.status, BackupRun.created_at).order_by(BackupRun.id.desc()).limit(10)
    ).all()
    streak = 0
    for st, _ in recent:
        if st != "failed":
            break
        streak += 1
    if streak == 0:
        return True
    last_at = recent[0][1]
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=UTC)
    wait = min(interval_s, FAIL_BACKOFF_BASE_S * 2 ** (streak - 1))
    return (now - last_at).total_seconds() >= wait
