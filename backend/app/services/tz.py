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
    """Validate an IANA zone name (default UTC); 422 on unknown names."""
    if not name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown time zone") from e
