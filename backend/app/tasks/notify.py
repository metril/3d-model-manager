"""Q6 notification delivery. ``deliver_pending`` (beat, every 10 s) drains the
Redis list ``notify:queue`` and fans each event out to subscribed channels as
``send_one`` tasks (3 retries with backoff, final outcome logged);
``digest`` (beat, every minute) flushes digest channels on their cron."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.config import get_settings
from app.models.auth import ApiToken, User
from app.models.notify import (
    NotificationChannel,
    NotificationLog,
    NotificationTemplate,
    UserEmailPreference,
)
from app.models.printing import Printer, PrintJob
from app.services import mailer
from app.services.notify import Message, ProviderError
from app.services.notify.delivery import (
    cron_due,
    fetch_photo,
    in_quiet_hours,
    send_message,
)
from app.services.notify.events import QUEUE_KEY
from app.services.notify.templates import base_context, render
from app.services.redis_pool import get_sync_redis
from app.services.server_config import get_server_config_sync
from app.tasks import base
from app.tasks.celery_app import celery_app
from app.text import plural

log = logging.getLogger(__name__)

DRAIN_INTERVAL_S = 10
DRAIN_BATCH = 200
MAX_RETRIES = 3
BACKOFF_S = (5, 30, 120)
DIGEST_LAST_KEY = "notify:digest:last:{}"


def build_message(session, event: str, printer_id: int | None, payload: dict) -> tuple[str, str]:
    printer = session.get(Printer, printer_id) if printer_id else None
    tpl = session.scalar(select(NotificationTemplate).where(NotificationTemplate.event == event))
    ctx = base_context(event, printer_id, printer.name if printer else None, payload)
    return render(event, tpl.title_tpl if tpl else None, tpl.body_tpl if tpl else None, ctx)


def _log(session, channel_id, event, printer_id, status, error=None, payload=None) -> None:
    session.add(
        NotificationLog(
            channel_id=channel_id,
            event=event,
            printer_id=printer_id,
            status=status,
            error=error,
            payload=payload,
        )
    )
    session.commit()


PROCESSING_KEY = "notify:processing"
DELIVER_LOCK_KEY = "notify:deliver:lock"
DELIVER_LOCK_TTL_S = 300

# event -> user_email_preferences column
EMAIL_PREF_BY_EVENT = {
    "job_started": "notify_print_start",
    "job_finished": "notify_print_complete",
    "job_failed": "notify_print_failed",
    "job_paused": "notify_print_stopped",
}


def email_job_owner(item: dict) -> bool:
    """Email the job's starter when SMTP is set, they have an address and the
    matching preference. Independent of channels; never raises."""
    col = EMAIL_PREF_BY_EVENT.get(item.get("event", ""))
    payload = item.get("payload") or {}
    if item.get("event") == "job_failed" and payload.get("result") == "canceled":
        col = "notify_print_stopped"  # a cancelled print is "stopped", not "failed"
    if col is None or not payload.get("job_id"):
        return False
    try:
        with base.sync_session() as s:
            if not get_server_config_sync(s).smtp.configured:
                return False
            job = s.get(PrintJob, int(payload["job_id"]))
            if job is None or job.created_by_user_id is None:
                return False
            user = s.get(User, job.created_by_user_id)
            if user is None or not user.email:
                return False
            pref = s.scalar(
                select(UserEmailPreference).where(UserEmailPreference.user_id == user.id)
            )
            if pref is None or not getattr(pref, col):
                return False
            title, body = build_message(s, item["event"], item.get("printer_id"), payload)
            to = str(user.email)
        mailer.send(to, title, body)
        return True
    except Exception as exc:
        log.warning("notify: owner email failed: %s", type(exc).__name__)
        return False


KEY_EVENTS = ("api_key_expiring", "api_key_expired")


def email_key_owner(item: dict) -> bool:
    """Email a key's owner about its expiry when they opted in. Never raises."""
    payload = item.get("payload") or {}
    if item.get("event") not in KEY_EVENTS or not payload.get("key_id"):
        return False
    try:
        with base.sync_session() as s:
            if not get_server_config_sync(s).smtp.configured:
                return False
            key = s.get(ApiToken, int(payload["key_id"]))
            user = s.get(User, key.user_id) if key else None
            if user is None or not user.is_active or not user.email:
                return False
            pref = s.scalar(
                select(UserEmailPreference).where(UserEmailPreference.user_id == user.id)
            )
            if pref is None or not pref.api_key_expiry:
                return False
            title, body = build_message(s, item["event"], None, payload)
            to = str(user.email)
        mailer.send(to, title, body)
        return True
    except Exception as exc:
        log.warning("notify: key owner email failed: %s", type(exc).__name__)
        return False


@celery_app.task(name="app.tasks.notify.deliver_pending")
def deliver_pending() -> int:
    """Items move queue -> processing (LMOVE) and are only removed once their
    fan-out was handed to Celery, so a crash/DB error never loses them: the
    next run first moves any leftover processing items back to the queue."""
    r = get_sync_redis(get_settings().redis_url)
    # Singleton: a second overlapping run would move the first's in-flight
    # items from PROCESSING back to the queue and deliver them twice.
    lock = r.lock(DELIVER_LOCK_KEY, timeout=DELIVER_LOCK_TTL_S, blocking=False)
    if not lock.acquire(blocking=False):
        r.close()
        return 0
    try:
        while r.lmove(PROCESSING_KEY, QUEUE_KEY, "RIGHT", "LEFT") is not None:
            pass  # recover leftovers, order preserved
        claimed: list[tuple[bytes, dict]] = []
        for _ in range(DRAIN_BATCH):
            raw = r.lmove(QUEUE_KEY, PROCESSING_KEY, "LEFT", "RIGHT")
            if raw is None:
                break
            try:
                claimed.append((raw, json.loads(raw)))
            except ValueError:
                r.lrem(PROCESSING_KEY, 1, raw)  # unparseable: drop
        if not claimed:
            return 0
        with base.sync_session() as s:
            channels = list(
                s.scalars(select(NotificationChannel).where(NotificationChannel.enabled))
            )
        dispatched = 0
        for raw, it in claimed:
            for c in channels:
                if it.get("event") in (c.events or []):
                    send_one.apply_async(
                        args=[c.id, it["event"], it.get("printer_id"), it.get("payload") or {}]
                    )
                    dispatched += 1
            email_job_owner(it)
            email_key_owner(it)
            r.lrem(PROCESSING_KEY, 1, raw)
        return dispatched
    finally:
        with contextlib.suppress(Exception):
            lock.release()
        r.close()


@celery_app.task(name="app.tasks.notify.send_one", bind=True, max_retries=MAX_RETRIES)
def send_one(self, channel_id: int, event: str, printer_id: int | None, payload: dict) -> str:
    """Returns the logged status (sent|failed|queued|quiet|skipped)."""
    with base.sync_session() as s:
        channel = s.get(NotificationChannel, channel_id)
        if channel is None or not channel.enabled:
            return "skipped"
        if in_quiet_hours(channel.quiet_hours):
            _log(s, channel.id, event, printer_id, "quiet", payload=payload)
            return "quiet"
        title, body = build_message(s, event, printer_id, payload)
        if channel.digest_cron:
            _log(
                s,
                channel.id,
                event,
                printer_id,
                "queued",
                payload={**payload, "_title": title, "_body": body},
            )
            return "queued"
        error: str | None = None
        try:
            photo = fetch_photo(printer_id, payload) if channel.attach_photo else None
            send_message(channel, Message(title, body, event, photo))
        except ProviderError as exc:
            error = str(exc)
            failure: Exception = exc
        except Exception as exc:  # unexpected: type only, text could echo secrets
            error = type(exc).__name__
            failure = exc
        if error is not None:
            retries = self.request.retries
            if retries < MAX_RETRIES:
                raise self.retry(exc=failure, countdown=BACKOFF_S[retries]) from failure
            _log(s, channel.id, event, printer_id, "failed", error=error, payload=payload)
            return "failed"
        _log(s, channel.id, event, printer_id, "sent", payload=payload)
        return "sent"


@celery_app.task(name="app.tasks.notify.digest")
def digest(now: datetime | None = None) -> int:
    """Send one digest per due channel; returns how many were sent."""
    now = now or datetime.now(UTC)
    sent = 0
    r = get_sync_redis(get_settings().redis_url)
    try:
        with base.sync_session() as s:
            channels = list(
                s.scalars(
                    select(NotificationChannel).where(
                        NotificationChannel.enabled, NotificationChannel.digest_cron.is_not(None)
                    )
                )
            )
            for ch in channels:
                key = DIGEST_LAST_KEY.format(ch.id)
                raw = r.get(key)
                last = datetime.fromisoformat(raw.decode()) if raw else ch.created_at
                try:
                    if not cron_due(
                        ch.digest_cron or "", last, now, (ch.quiet_hours or {}).get("tz")
                    ):
                        continue
                except Exception:
                    continue
                r.set(key, now.isoformat())
                rows = list(
                    s.scalars(
                        select(NotificationLog)
                        .where(
                            NotificationLog.channel_id == ch.id, NotificationLog.status == "queued"
                        )
                        .order_by(NotificationLog.id)
                    )
                )
                if not rows:
                    continue
                lines = [
                    f"- {row.sent_at:%H:%M} {(row.payload or {}).get('_title', row.event)}"
                    for row in rows
                ]
                msg = Message(
                    f"Digest: {plural(len(rows), 'notification')}", "\n".join(lines), "digest"
                )
                try:
                    send_message(ch, msg)
                except ProviderError as exc:
                    _log(s, ch.id, "digest", None, "failed", error=str(exc))
                    continue
                for row in rows:
                    row.status = "digested"
                s.commit()
                _log(s, ch.id, "digest", None, "sent", payload={"count": len(rows)})
                sent += 1
    finally:
        r.close()
    return sent
