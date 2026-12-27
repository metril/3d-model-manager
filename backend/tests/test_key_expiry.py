"""API key expiry: the 401 that says so, Extend, and the alerts before and at
expiry (``app.services.key_expiry``)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.models import ApiToken, User
from app.models.notify import UserEmailPreference
from app.services import api_tokens, key_expiry
from app.services.notify.catalog import default_template, sample_payload
from app.services.notify.templates import render_strict
from app.services.server_config import ServerConfig, SmtpConfig, set_server_config
from app.tasks import notify as ntask

DAY = timedelta(days=1)


@pytest.fixture
def sent():
    out: list[tuple[str, dict]] = []

    def send(event: str, payload: dict) -> bool:
        out.append((event, payload))
        return True

    send.calls = out
    return send


@pytest.fixture
def mint(db_session, make_user, redis_url):
    async def _mint(days: float | None = 30, **user):
        owner = await make_user("member", **user)
        expires = None if days is None else datetime.now(UTC) + days * DAY
        key, row = await api_tokens.mint_key(
            db_session, user_id=owner.id, label="ha", scopes=["read"], expires_at=expires
        )
        return key, row

    return _mint


async def _notified(db_session, key_id: int) -> int:
    stmt = select(ApiToken.expiry_notified).where(ApiToken.id == key_id)
    value = await db_session.scalar(stmt)
    await db_session.commit()
    return value


def test_stage_at():
    now = datetime.now(UTC)
    for left, stage in ((8, 0), (7, 1), (2, 1), (1, 2), (0.5, 2), (0, 3), (-3, 3)):
        assert key_expiry.stage_at(now + left * DAY, now) == stage
    assert key_expiry.stage_at(None, now) == 0


async def test_each_stage_once(db_session, mint, sent):
    _, row = await mint(30)
    end = row.expires_at
    delay, failed = await key_expiry.run_due(end - 8 * DAY, sent)
    assert (round(delay), failed, sent.calls) == (86400, False, [])
    delay, _ = await key_expiry.run_due(end - 7 * DAY, sent)
    assert round(delay) == 6 * 86400
    await key_expiry.run_due(end - 6 * DAY, sent)  # nothing twice
    await key_expiry.run_due(end - DAY, sent)
    delay, _ = await key_expiry.run_due(end, sent)
    assert delay is None
    assert [(e, p["days_left"]) for e, p in sent.calls] == [
        ("api_key_expiring", 7),
        ("api_key_expiring", 1),
        ("api_key_expired", 0),
    ]
    assert await _notified(db_session, row.id) == 3


async def test_downtime_sends_only_the_latest_stage(mint, sent):
    _, row = await mint(30)
    await key_expiry.run_due(row.expires_at + 5 * DAY, sent)
    assert [e for e, _ in sent.calls] == ["api_key_expired"]


@pytest.mark.parametrize(("days", "marked"), [(1, 2), (7, 1), (30, 0), (None, 0)])
async def test_short_lived_keys_skip_passed_windows(mint, db_session, days, marked):
    _, row = await mint(days)
    assert await _notified(db_session, row.id) == marked


async def test_payload_has_no_secret(mint, sent):
    key, row = await mint(30)
    await key_expiry.run_due(row.expires_at, sent)
    payload = sent.calls[0][1]
    text = json.dumps(payload)
    assert key not in text and row.key_prefix not in text and row.token_hash not in text
    assert payload["label"] == "ha" and payload["last_used"] == "never used"
    for event in ("api_key_expiring", "api_key_expired"):
        assert payload["expires_on"] in render_strict(*default_template(event), payload)[1]
        render_strict(*default_template(event), sample_payload(event))


async def test_replicas_send_each_alert_once(mint, sent):
    _, row = await mint(30)
    now = row.expires_at - DAY
    await asyncio.gather(*(key_expiry.run_due(now, sent) for _ in range(4)))
    assert len(sent.calls) == 1


async def test_failed_send_is_retried_and_others_still_go(db_session, mint, sent):
    _, bad = await mint(30)
    _, good = await mint(30)
    bad_id, good_id, now = bad.id, good.id, good.expires_at

    def flaky(event: str, payload: dict) -> bool:
        return payload["key_id"] != bad_id and sent(event, payload)

    _, failed = await key_expiry.run_due(now, flaky)
    assert failed and [p["key_id"] for _, p in sent.calls] == [good_id]
    assert await _notified(db_session, bad_id) == 0
    _, failed = await key_expiry.run_due(now, sent)
    assert not failed and [p["key_id"] for _, p in sent.calls] == [good_id, bad_id]


async def test_cut_off_before_the_commit_is_sent_again(db_session, mint, sent):
    class Crash(BaseException):
        pass

    def die(event: str, payload: dict) -> bool:
        sent(event, payload)
        raise Crash

    _, row = await mint(30)
    key_id, end = row.id, row.expires_at
    with pytest.raises(Crash):
        await key_expiry.run_due(end, die)
    assert await _notified(db_session, key_id) == 0
    await key_expiry.run_due(end, sent)
    assert [e for e, _ in sent.calls] == ["api_key_expired"] * 2
    assert await _notified(db_session, key_id) == 3


async def test_inactive_owner_is_skipped(db_session, mint, sent):
    _, row = await mint(30)
    await db_session.execute(update(User).where(User.id == row.user_id).values(is_active=False))
    await db_session.commit()
    delay, failed = await key_expiry.run_due(row.expires_at, sent)
    assert (delay, failed, sent.calls) == (None, False, [])


async def test_extend_reschedules_and_revoke_drops(db_session, mint, sent):
    _, row = await mint(3)
    key_id, user_id = row.id, row.user_id
    assert await _notified(db_session, key_id) == 1
    row = await api_tokens.extend_key(db_session, key_id, user_id=user_id, days=60)
    assert await _notified(db_session, key_id) == 0
    delay, _ = await key_expiry.run_due(datetime.now(UTC), sent)
    assert 52 * 86400 < delay <= 53 * 86400 and sent.calls == []
    await api_tokens.revoke(db_session, key_id)
    assert await key_expiry.run_due(datetime.now(UTC) + 90 * DAY, sent) == (None, False)


async def test_watch_wakes_on_a_new_key(mint, redis_url):
    loop = asyncio.get_running_loop()
    got: asyncio.Queue = asyncio.Queue()

    def send(event: str, payload: dict) -> bool:
        loop.call_soon_threadsafe(got.put_nowait, event)
        return True

    looked = asyncio.Event()

    def clock() -> datetime:  # 29 days and a half ahead: a 30-day key is nearly over
        looked.set()
        return datetime.now(UTC) + 29.5 * DAY

    task = asyncio.create_task(key_expiry.watch(redis_url, clock=clock, send=send))
    try:
        await asyncio.wait_for(looked.wait(), 5)  # subscribed, and nothing is due
        await mint(30)
        assert await asyncio.wait_for(got.get(), 5) == "api_key_expiring"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# -- HTTP ----------------------------------------------------------------------


async def _mint_http(client, **body) -> dict:
    r = await client.post("/api/settings/api-keys", json={"label": "k", "scopes": ["read"], **body})
    assert r.status_code == 201, r.text
    return r.json()


async def _set_expiry(db_session, key_id: int, at: datetime) -> None:
    await db_session.execute(update(ApiToken).where(ApiToken.id == key_id).values(expires_at=at))
    await db_session.commit()


async def test_expired_key_says_so(authenticated_client, client, db_session):
    minted = await _mint_http(authenticated_client, expires_in_days=30)
    await _set_expiry(db_session, minted["id"], datetime(2020, 12, 20, 12, tzinfo=UTC))
    authenticated_client.cookies.clear()
    for path in ("/api/ext/v2/ping", "/api/ext/v2/library/tags", "/api/events"):
        r = await client.get(path, headers={"X-API-Key": minted["key"]})
        assert r.status_code == 401, path
        assert r.headers["X-API-Key-Expired"] == "2020-12-20T12:00:00Z"
        assert r.json()["detail"] == "This API key expired on Dec 20, 2020"
    r = await client.get("/api/ext/v2/ping", headers={"X-API-Key": "tdmm_wrong"})
    assert r.status_code == 401 and "X-API-Key-Expired" not in r.headers


async def test_extend(authenticated_client, member_client, client, db_session):
    minted = await _mint_http(authenticated_client, expires_in_days=30)
    url = f"/api/settings/api-keys/{minted['id']}/extend"

    assert (await member_client.post(url, json={"expires_in_days": 90})).status_code == 404
    for days in (0, 3651, 1):  # out of range, and not later than now's expiry
        r = await authenticated_client.post(url, json={"expires_in_days": days})
        assert r.status_code == 422, days
    r = await authenticated_client.post(url, json={"expires_in_days": 90})
    assert r.status_code == 200 and "key" not in r.json()
    assert r.json()["expires_at"] > minted["expires_at"]
    ping = await client.get("/api/ext/v2/ping", headers={"X-API-Key": minted["key"]})
    assert ping.status_code == 200

    await _set_expiry(db_session, minted["id"], datetime.now(UTC) - DAY)
    r = await authenticated_client.post(url, json={"expires_in_days": 90})
    assert r.status_code == 409
    never = await _mint_http(authenticated_client)
    r = await authenticated_client.post(
        f"/api/settings/api-keys/{never['id']}/extend", json={"expires_in_days": 90}
    )
    assert r.status_code == 409 and r.json()["detail"] == "this key never expires"


# -- the owner's email ---------------------------------------------------------


async def test_owner_is_emailed_only_when_opted_in(db_session, mint, sent, monkeypatch):
    mails: list[str] = []
    monkeypatch.setattr(ntask.mailer, "send", lambda to, *a: mails.append(to))
    await set_server_config(
        db_session,
        ServerConfig(slicer_enabled=False, smtp=SmtpConfig(host="smtp.test", from_addr="a@b.c")),
    )
    _, row = await mint(30, email="owner@example.com")
    user_id = row.user_id
    await key_expiry.run_due(row.expires_at, sent)
    event, payload = sent.calls[0]
    item = {"event": event, "payload": payload}
    assert await asyncio.to_thread(ntask.email_key_owner, item) is False
    db_session.add(
        UserEmailPreference(user_id=user_id, created_by_user_id=user_id, api_key_expiry=True)
    )
    await db_session.commit()
    assert await asyncio.to_thread(ntask.email_key_owner, item) is True
    assert mails == ["owner@example.com"]
