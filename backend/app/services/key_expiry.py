"""API key expiry alerts: 7 days and 1 day before, then when the key expires.

Not polled: ``watch`` works out from the database when the next alert is due and
sleeps until exactly then. Any change to a key publishes on ``CHANNEL`` to wake
it early. An alert is sent while its key's row is locked and marked in the same
transaction: several API replicas send it once, one cut off before the commit is
sent again (at least once), and after downtime only the latest stage reached is
sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import ApiToken, User
from app.services import tz
from app.services.redis_pool import get_async_redis

log = logging.getLogger("key_expiry")

CHANNEL = "api_keys:changed"
# How long before the expiry stage 1, 2 and 3 are reached. ``expiry_notified``
# holds the last stage dealt with (0 none, 1 week, 2 day, 3 expired).
BEFORE = (timedelta(days=7), timedelta(days=1), timedelta(0))
EXPIRED = len(BEFORE)
_BACKOFF_S = 2.0
_MAX_BACKOFF_S = 300.0

Send = Callable[[str, dict], bool]


def stage_at(expires_at: datetime | None, now: datetime) -> int:
    """The latest stage a key with this expiry has reached at ``now``."""
    if expires_at is None:
        return 0
    return sum(expires_at - now <= before for before in BEFORE)


def human_date(at: datetime, zone: tzinfo) -> str:
    local = at.astimezone(zone)
    return f"{local:%b} {local.day}, {local.year}"


async def app_zone(db: AsyncSession) -> tzinfo:
    return await db.run_sync(tz.effective_tz)


async def changed() -> None:
    """Wake the watchers after a key was created, changed or removed (best effort)."""
    try:
        r = get_async_redis(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)
        await r.publish(CHANNEL, "1")
    except Exception as exc:  # noqa: BLE001 -- the change itself is already saved
        log.warning("could not announce an API key change: %s", type(exc).__name__)


def _send(event: str, payload: dict) -> bool:
    from app.services.notify.events import emit

    return emit(event, None, payload)


def _kick() -> None:
    """Deliver now instead of at the next tick."""
    from app.tasks.notify import deliver_pending

    try:
        deliver_pending.apply_async(retry=False)
    except Exception as exc:  # noqa: BLE001 -- the tick picks it up
        log.warning("could not start notification delivery: %s", type(exc).__name__)


async def _alert(db: AsyncSession, key, stage: int, now: datetime, send: Send) -> None:
    """Send ``stage`` for one key unless that is done; an inactive owner's is only marked.

    The row stays locked until the commit, so another replica waits and then
    finds it done. A failure before the commit leaves it to be sent again."""
    due = (
        select(ApiToken.id)
        .where(
            ApiToken.id == key.id,
            ApiToken.expires_at == key.expires_at,
            ApiToken.expiry_notified < stage,
        )
        .with_for_update()
    )
    if (await db.execute(due)).scalar_one_or_none() is None:
        await db.commit()
        return
    if key.is_active:
        zone = await app_zone(db)
        payload = {
            "key_id": key.id,
            "label": key.label,
            "owner": key.username,
            "expires_at": key.expires_at.astimezone(UTC).isoformat(),
            "expires_on": human_date(key.expires_at, zone),
            "days_left": max(0, math.ceil((key.expires_at - now) / timedelta(days=1))),
            "last_used": (
                f"last used {human_date(key.last_used_at, zone)}"
                if key.last_used_at
                else "never used"
            ),
        }
        event = "api_key_expired" if stage == EXPIRED else "api_key_expiring"
        if not await asyncio.to_thread(send, event, payload):
            raise RuntimeError("could not queue the notification")
    await db.execute(update(ApiToken).where(ApiToken.id == key.id).values(expiry_notified=stage))
    await db.commit()
    if key.is_active and send is _send:
        await asyncio.to_thread(_kick)


async def run_due(now: datetime, send: Send = _send) -> tuple[float | None, bool]:
    """Send what is due at ``now``. Returns the seconds until the next alert
    (``None``: nothing is coming) and whether any key failed."""
    stmt = (
        select(
            ApiToken.id,
            ApiToken.label,
            ApiToken.expires_at,
            ApiToken.expiry_notified,
            ApiToken.last_used_at,
            User.username,
            User.is_active,
        )
        .join(User, User.id == ApiToken.user_id)
        .where(
            ApiToken.scopes.is_not(None),
            ApiToken.expires_at.is_not(None),
            ApiToken.expiry_notified < EXPIRED,
        )
        .order_by(ApiToken.expires_at)
    )
    due: list[datetime] = []
    failed = False
    async with get_sessionmaker()() as db:
        keys = (await db.execute(stmt)).all()
        await db.commit()
        for key in keys:
            stage = stage_at(key.expires_at, now)
            if stage > key.expiry_notified:
                try:
                    await _alert(db, key, stage, now, send)
                except Exception as exc:  # noqa: BLE001 -- the other keys still go out
                    failed = True
                    log.warning("expiry alert for key %s failed: %s", key.id, type(exc).__name__)
                    with contextlib.suppress(Exception):
                        await db.rollback()
                    continue
            done = max(stage, key.expiry_notified)
            if done < EXPIRED:
                due.append(key.expires_at - BEFORE[done])
    return (max(0.0, (min(due) - now).total_seconds()) if due else None), failed


async def _listen(ps, wake: asyncio.Event) -> None:
    # A "subscribe" message here means redis-py reconnected: changes may have been missed.
    async for _ in ps.listen():
        wake.set()


async def _run(ps, clock: Callable[[], datetime], send: Send) -> None:
    """Alert until the subscription is lost."""
    wake = asyncio.Event()
    reader = asyncio.create_task(_listen(ps, wake))
    retry = _BACKOFF_S
    try:
        while True:
            wake.clear()
            try:
                delay, failed = await run_due(clock(), send)
            except Exception as exc:  # noqa: BLE001 -- the database is away
                log.warning("key expiry check failed: %s", type(exc).__name__)
                delay, failed = None, True
            if failed:
                delay = retry if delay is None else min(delay, retry)
                retry = min(retry * 2, _MAX_BACKOFF_S)
            else:
                retry = _BACKOFF_S
            waiter = asyncio.create_task(wake.wait())
            try:
                await asyncio.wait({waiter, reader}, timeout=delay, return_when="FIRST_COMPLETED")
            finally:
                waiter.cancel()
            if reader.done():
                reader.result()
                raise ConnectionError("subscription ended")
    finally:
        reader.cancel()
        with contextlib.suppress(BaseException):
            await reader


async def watch(
    redis_url: str, *, clock: Callable[[], datetime] | None = None, send: Send = _send
) -> None:
    """Run until cancelled; resubscribes (with backoff) after a Redis or database blip."""
    clock = clock or (lambda: datetime.now(UTC))
    r = get_async_redis(redis_url)
    backoff = _BACKOFF_S
    try:
        while True:
            ps = r.pubsub()
            try:
                # Subscribe before reading the database, so no change is lost.
                await ps.subscribe(CHANNEL)
                await ps.get_message(timeout=5.0)
                backoff = _BACKOFF_S
                await _run(ps, clock, send)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("key expiry watcher resubscribing: %s", type(exc).__name__)
            finally:
                with contextlib.suppress(Exception):
                    await ps.aclose()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_S)
    finally:
        with contextlib.suppress(Exception):
            await r.aclose()
