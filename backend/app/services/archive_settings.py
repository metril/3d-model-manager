"""T7 settings groups: ``archive_purge`` and ``confirm`` (one ``settings`` row
each). The purge row also carries the last-run stats, which a PUT preserves."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.services import settings_store as store
from app.services.mcp_guard import deny_over_mcp

PURGE_KEY = "archive_purge"
CONFIRM_KEY = "confirm"


class PurgeConfig(BaseModel):
    enabled: bool = False
    older_than_days: int = Field(365, ge=1, le=3650)
    keep_failed: bool = False
    keep_with_verdict: bool = True


class PurgePatch(BaseModel):
    """Partial update: only the fields sent change."""

    enabled: bool | None = None
    older_than_days: int | None = Field(None, ge=1, le=3650)
    keep_failed: bool | None = None
    keep_with_verdict: bool | None = None


class ConfirmConfig(BaseModel):
    enabled: bool = False
    external_prints: bool = False
    default_outcome: Literal["good", "bad"] | None = None
    default_after_h: int = Field(24, ge=1, le=720)
    default_good_on_plate_clear: bool = False


class PurgeStats(BaseModel):
    last_run_at: str | None = None
    last_deleted: int = 0
    last_bytes: int = 0


_PURGE_FIELDS = set(PurgeConfig.model_fields)
_STAT_FIELDS = set(PurgeStats.model_fields)


def _purge(value: dict | None) -> PurgeConfig:
    """For display and saving: an invalid stored field shows its default (a save
    then repairs it). Deletion never uses this; it reads strictly through
    ``schedules.require``, which refuses until the value is repaired."""
    v = value or {}
    data = {k: v[k] for k in _PURGE_FIELDS if k in v}
    try:
        return PurgeConfig(**data)
    except ValidationError as exc:
        bad = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
        return PurgeConfig(**{k: x for k, x in data.items() if k not in bad})


def _confirm(value: dict | None) -> ConfirmConfig:
    v = value or {}
    return ConfirmConfig(**{k: v[k] for k in ConfirmConfig.model_fields if k in v})


async def get_purge_async(db: AsyncSession) -> PurgeConfig:
    return _purge(await store.get_value(db, PURGE_KEY))


def get_purge(session: Session) -> PurgeConfig:
    return _purge(store.get_value_sync(session, PURGE_KEY))


async def set_purge_async(db: AsyncSession, cfg: PurgeConfig) -> PurgeConfig:
    deny_over_mcp()
    old = await store.get_value(db, PURGE_KEY) or {}
    value = {**{k: v for k, v in old.items() if k in _STAT_FIELDS}, **cfg.model_dump()}
    await store.put_value(db, PURGE_KEY, value)
    await db.commit()
    return cfg


async def patch_purge_async(db: AsyncSession, patch: PurgePatch) -> PurgeConfig:
    """Merge the sent fields into the stored row under a row lock (stats and
    every field not sent are preserved)."""
    deny_over_mcp()
    from app.services import schedules  # local: schedules imports this module

    sent = patch.model_dump(exclude_unset=True, exclude_none=True)
    if "enabled" in sent:  # lock order: the job's own row, then this row
        await schedules.alock(db, "archive_purge")
    row = await store.lock_or_create(db, PURGE_KEY)
    old = dict(row.value or {})
    was_on = old.get("enabled", False) is True
    new = {**old, **sent}  # only the keys sent change; stats and others stay
    row.value = new
    if sent.get("enabled") is True and not was_on:
        await schedules.arearm(db, "archive_purge")  # no catch-up for passed slots
    await db.commit()
    return _purge(new)


async def get_purge_stats_async(db: AsyncSession) -> PurgeStats:
    v = await store.get_value(db, PURGE_KEY) or {}
    return PurgeStats(**{k: v[k] for k in _STAT_FIELDS if k in v})


def set_purge_stats(session: Session, stats: PurgeStats) -> None:
    store.patch_value_sync(session, PURGE_KEY, stats.model_dump())
    session.commit()


async def get_confirm_async(db: AsyncSession) -> ConfirmConfig:
    return _confirm(await store.get_value(db, CONFIRM_KEY))


def get_confirm(session: Session) -> ConfirmConfig:
    return _confirm(store.get_value_sync(session, CONFIRM_KEY))


async def set_confirm_async(db: AsyncSession, cfg: ConfirmConfig) -> ConfirmConfig:
    deny_over_mcp()
    await store.put_value(db, CONFIRM_KEY, cfg.model_dump())
    await db.commit()
    return cfg
