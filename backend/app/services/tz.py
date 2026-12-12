"""IANA time-zone query-param parsing shared by the calendar / stats buckets."""

from __future__ import annotations

import logging
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status

log = logging.getLogger(__name__)


def server_tz_name() -> str:
    """The deployment's zone: the ``TZ`` env var when it names a valid IANA
    zone, else ``UTC`` (with a warning for a set-but-invalid value). There is no
    per-app time-zone setting."""
    name = os.environ.get("TZ") or "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        log.warning("TZ=%r is not a valid IANA time zone; using UTC", name)
        return "UTC"
    return name


def server_tz() -> ZoneInfo:
    return ZoneInfo(server_tz_name())


def parse_tz(name: str | None) -> ZoneInfo:
    """Validate an IANA zone name (default: the app time-zone setting); 422 on unknown names."""
    if not name:
        return ZoneInfo(default_name())
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown time zone") from e


# --- the app-wide time-zone setting ---------------------------------------
# One ``settings`` row ``sched:tz`` ({"timezone": ""}): "" means the server
# default (``TZ`` env, then UTC). Schedules and "the user's local time" fall
# back to it; zones a user set explicitly (quiet hours, plugs, stats) win.

TZ_KEY = "sched:tz"
_CACHE_TTL_S = 30.0
_cache: tuple[float, str] | None = None


def valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return bool(name)


def configured_name(session) -> str:
    """The saved zone name ("" = server default) from an open sync session."""
    from app.services import settings_store as store

    v = store.get_value_sync(session, TZ_KEY) or {}
    return str(v.get("timezone") or "")


def problem(session) -> str | None:
    """Why the saved zone cannot be used (invalid or unreadable), else ``None``."""
    try:
        name = configured_name(session)
    except Exception:  # noqa: BLE001
        return "the time-zone setting could not be read"
    if name and not valid_zone(name):
        return f"time zone {name!r} is not valid"
    return None


def effective_name(session) -> str:
    """The zone in force: the saved one when valid, else the server default."""
    try:
        name = configured_name(session)
    except Exception:  # noqa: BLE001 -- unreadable settings: keep maintenance running
        log.warning("could not read the time-zone setting; using the server default", exc_info=True)
        return server_tz_name()
    if name and not valid_zone(name):
        log.warning("saved time zone %r is invalid; using the server default", name)
        return server_tz_name()
    return name or server_tz_name()


def effective_tz(session) -> ZoneInfo:
    return ZoneInfo(effective_name(session))


def default_name() -> str:
    """``effective_name`` for code with no session at hand (30 s process cache)."""
    import time

    global _cache
    now = time.monotonic()
    if _cache and now - _cache[0] < _CACHE_TTL_S:
        return _cache[1]
    try:
        from app.tasks.base import sync_session

        with sync_session() as s:
            name = effective_name(s)
    except Exception:  # noqa: BLE001
        name = server_tz_name()
    _cache = (now, name)
    return name


def reset_cache() -> None:
    global _cache
    _cache = None
