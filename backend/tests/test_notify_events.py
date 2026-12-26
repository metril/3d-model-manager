from datetime import UTC, datetime

import pytest
import redis as redis_lib
from sqlalchemy import select

from app import printerd as printerd_module
from app.config import get_settings
from app.models.notify import NotificationChannel, NotificationLog, NotificationTemplate
from app.services.notify import ProviderError
from app.services.notify import events as nev
from app.services.notify.delivery import cron_due, dump_config, in_quiet_hours
from app.services.notify.templates import base_context, render
from app.tasks import base
from app.tasks import notify as ntask
from tests.cassettes import bambu_snapshots as cass
from tests.test_printerd import _seed_active_job, worker  # noqa: F401


@pytest.fixture
def emitted(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        printerd_module,
        "emit_bg",
        lambda ev, pid=None, payload=None: calls.append((ev, pid, payload)),
    )
    return calls


def test_printerd_emits_job_lifecycle(worker, emitted):  # noqa: F811
    w, _a, pid, _c = worker
    _seed_active_job(pid)
    w.handle_report(cass.SNAPSHOT_PRINTING)
    w.handle_report(cass.SNAPSHOT_FINISH)
    names = [e[0] for e in emitted]
    assert names == ["job_started", "job_finished"]
    assert emitted[1][1] == pid and emitted[1][2]["job_id"]


def test_printerd_emits_job_failed_on_error(worker, emitted):  # noqa: F811
    w, _a, pid, _c = worker
    _seed_active_job(pid)
    w.handle_report(cass.SNAPSHOT_PRINTING)
    emitted.clear()
    w.handle_report(cass.SNAPSHOT_ERROR)
    assert [e[0] for e in emitted] == ["job_failed"]


def test_printerd_emits_new_hms_only_and_dev_mode_off(worker, emitted):  # noqa: F811
    w, adapter, pid, _c = worker
    base_pub = adapter.public_state(cass.SNAPSHOT_IDLE)
    base_pub.hms = [{"attr": 0x03000100, "code": 0x10001}]
    w._write_public(base_pub)  # baseline: seeds, no event
    assert emitted == []
    base_pub.hms = base_pub.hms + [{"attr": 0x07000100, "code": 0x20002}]
    w._write_public(base_pub)
    assert [e[0] for e in emitted] == ["hms_error"]
    assert emitted[0][2]["raw_code"] == "0700010000020002"
    w._write_public(base_pub)  # same codes: nothing new
    assert len(emitted) == 1
    w.devmode.state = True
    w._write_public(base_pub)
    w.devmode.state = False
    w._write_public(base_pub)
    assert emitted[-1][0] == "dev_mode_off"


def test_emit_pushes_to_queue_and_swallows_errors(redis_url, monkeypatch):
    r = redis_lib.Redis.from_url(redis_url)
    r.delete(nev.QUEUE_KEY)
    assert nev.emit("job_started", 1, {"a": 1})
    assert r.llen(nev.QUEUE_KEY) == 1
    r.delete(nev.QUEUE_KEY)
    monkeypatch.setattr(nev, "get_sync_redis", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert nev.emit("job_started") is False


def test_template_sandbox_and_fallback():
    ctx = base_context("job_finished", 1, "P", {"subtask_name": "x"})
    assert render("job_finished", "Hi {{ subtask_name }}", "b", ctx) == ("Hi x", "b")
    # undefined variable -> default template
    assert render("job_finished", "{{ nope }}", "b", ctx)[0].startswith("Print finished")
    # sandbox escape attempt -> default template, not code execution
    evil = "{{ ''.__class__.__mro__[1].__subclasses__() }}"
    assert render("job_finished", evil, "b", ctx)[0].startswith("Print finished")


def test_quiet_hours_and_cron():
    q = {"start": "22:00", "end": "07:00", "tz": "UTC"}
    at = lambda h: datetime(2026, 10, 23, h, 0, tzinfo=UTC)  # noqa: E731
    assert in_quiet_hours(q, at(23)) and in_quiet_hours(q, at(3)) and not in_quiet_hours(q, at(12))
    assert not in_quiet_hours(None, at(3))
    last = datetime(2026, 10, 23, 8, 0, tzinfo=UTC)
    assert cron_due("0 9 * * *", last, datetime(2026, 10, 23, 9, 1, tzinfo=UTC))
    assert not cron_due(
        "0 9 * * *",
        datetime(2026, 10, 23, 9, 0, tzinfo=UTC),
        datetime(2026, 10, 23, 12, tzinfo=UTC),
    )


def _channel(**kw) -> int:
    with base.sync_session() as s:
        ch = NotificationChannel(
            kind=kw.pop("kind", "ntfy"),
            name="c",
            config_enc=dump_config(get_settings(), {"topic": "t"}),
            events=kw.pop("events", ["job_finished"]),
            **kw,
        )
        s.add(ch)
        s.commit()
        return ch.id


def _logs() -> list[NotificationLog]:
    with base.sync_session() as s:
        return list(s.scalars(select(NotificationLog).order_by(NotificationLog.id)))


@pytest.fixture
def sent(monkeypatch, redis_url, migrated_db):
    redis_lib.Redis.from_url(redis_url).delete(nev.QUEUE_KEY)
    calls: list = []
    monkeypatch.setattr(ntask, "send_message", lambda ch, msg, **k: calls.append((ch.id, msg)))
    return calls


def test_deliver_fans_out_to_subscribed_channels_with_template(sent):
    a = _channel()
    _channel(events=["job_failed"])
    _channel(enabled=False)
    with base.sync_session() as s:
        s.add(
            NotificationTemplate(
                event="job_finished", title_tpl="Done {{ subtask_name }}", body_tpl="b"
            )
        )
        s.commit()
    nev.emit("job_finished", None, {"subtask_name": "benchy"})
    nev.emit("job_started", None, {})
    assert ntask.deliver_pending() == 1
    assert [(c, m.title) for c, m in sent] == [(a, "Done benchy")]
    assert [row.status for row in _logs()] == ["sent"]


def test_quiet_hours_suppress_and_log(sent):
    _channel(quiet_hours={"start": "00:00", "end": "23:59", "tz": "UTC"})
    nev.emit("job_finished", None, {})
    ntask.deliver_pending()
    assert sent == [] and [r.status for r in _logs()] == ["quiet"]


def test_retries_three_times_then_logs_failed(monkeypatch, sent):
    cid = _channel()
    attempts = []

    def boom(ch, msg, **k):
        attempts.append(1)
        raise ProviderError("down")

    monkeypatch.setattr(ntask, "send_message", boom)

    class Retried(Exception):
        pass

    def fake_retry(exc=None, countdown=None, **k):
        raise Retried(countdown)

    monkeypatch.setattr(ntask.send_one, "retry", fake_retry)
    args = (cid, "job_finished", None, {})
    for n, backoff in enumerate(ntask.BACKOFF_S):  # attempts 1-3 retry, log nothing yet
        ntask.send_one.push_request(retries=n)
        with pytest.raises(Retried) as e:
            ntask.send_one.run(*args)
        ntask.send_one.pop_request()
        assert e.value.args == (backoff,) and _logs() == []
    ntask.send_one.push_request(retries=3)
    assert ntask.send_one.run(*args) == "failed" and len(attempts) == 4
    ntask.send_one.pop_request()
    logs = _logs()
    assert [r.status for r in logs] == ["failed"] and logs[0].error == "down"


def test_digest_queues_then_flushes_on_cron(sent, redis_url):
    cid = _channel(digest_cron="0 9 * * *")
    redis_lib.Redis.from_url(redis_url).delete(ntask.DIGEST_LAST_KEY.format(cid))
    nev.emit("job_finished", None, {"subtask_name": "a"})
    nev.emit("job_finished", None, {"subtask_name": "b"})
    ntask.deliver_pending()
    assert sent == [] and [r.status for r in _logs()] == ["queued", "queued"]
    now = datetime.now(UTC)
    assert ntask.digest(now=now.replace(hour=9, minute=1)) in (0, 1)
    # force due: channel created "now", so use a later day
    from datetime import timedelta

    assert ntask.digest(now=now + timedelta(days=1, hours=0)) >= 0
    statuses = [r.status for r in _logs()]
    assert statuses.count("digested") == 2 and statuses[-1] == "sent"
    assert "Digest: 2" in sent[-1][1].title and "Print finished: a" in sent[-1][1].body


def test_deliver_recovers_items_after_failure(monkeypatch, sent, redis_url):
    _channel()
    nev.emit("job_finished", None, {"subtask_name": "a"})
    nev.emit("job_finished", None, {"subtask_name": "b"})
    r = redis_lib.Redis.from_url(redis_url)
    r.delete(ntask.PROCESSING_KEY)
    real = base.sync_session

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ntask.base, "sync_session", boom)
    with pytest.raises(RuntimeError):
        ntask.deliver_pending()
    assert r.llen(nev.QUEUE_KEY) == 0 and r.llen(ntask.PROCESSING_KEY) == 2
    monkeypatch.setattr(ntask.base, "sync_session", real)
    assert ntask.deliver_pending() == 2
    assert r.llen(ntask.PROCESSING_KEY) == 0 and len(sent) == 2


def test_unexpected_send_error_logs_type_and_retries(monkeypatch, sent):
    cid = _channel()

    def boom(ch, msg, **k):
        raise KeyError("secret-token")

    monkeypatch.setattr(ntask, "send_message", boom)

    class Retried(Exception):
        pass

    def fake_retry(exc=None, countdown=None, **k):
        raise Retried

    monkeypatch.setattr(ntask.send_one, "retry", fake_retry)
    ntask.send_one.push_request(retries=0)
    with pytest.raises(Retried):
        ntask.send_one.run(cid, "job_finished", None, {})
    ntask.send_one.pop_request()
    ntask.send_one.push_request(retries=3)
    assert ntask.send_one.run(cid, "job_finished", None, {}) == "failed"
    ntask.send_one.pop_request()
    row = _logs()[0]
    assert row.status == "failed" and row.error == "KeyError"


def test_emit_warns_when_queue_overflows(monkeypatch, redis_url, caplog):
    monkeypatch.setattr(nev, "MAX_QUEUE", 2)
    monkeypatch.setattr(nev, "_last_warn", 0.0)
    r = redis_lib.Redis.from_url(redis_url)
    r.delete(nev.QUEUE_KEY)
    with caplog.at_level("WARNING"):
        for _ in range(4):
            nev.emit("job_started")
    assert r.llen(nev.QUEUE_KEY) == 2
    assert len([x for x in caplog.records if "dropping" in x.message]) == 1


def test_fetch_photo_caps_size(redis_url):
    from app.services.notify import delivery

    r = redis_lib.Redis.from_url(redis_url)
    r.set("printer:77:camera:frame", b"x" * 100, ex=30)
    assert delivery.fetch_photo(77, {}) == b"x" * 100
    r.set("printer:77:camera:frame", b"x" * (delivery.MAX_PHOTO_BYTES + 1), ex=30)
    assert delivery.fetch_photo(77, {}) is None


def test_hms_dedup_fake_clock(redis_url):
    from app.services.notify import hms_dedup as hd

    r = redis_lib.Redis.from_url(redis_url)
    r.delete("notify:hms:91:C")
    cfg = hd.NotifySettings(hms_renotify_clear_s=300, hms_renotify_after_s=3600)
    assert hd.should_notify(r, 91, "C", cfg, now=1000.0)
    # flicker: clears and re-raises within seconds -> suppressed
    hd.mark_cleared(r, 91, "C", now=1010.0)
    assert not hd.should_notify(r, 91, "C", cfg, now=1020.0)
    # clear again, stays clear >= clear_s -> notify
    hd.mark_cleared(r, 91, "C", now=1100.0)
    assert hd.should_notify(r, 91, "C", cfg, now=1100.0 + 300)
    # episode older than after_s -> notify even without a clear
    assert not hd.should_notify(r, 91, "C", cfg, now=1400.0 + 3599)
    assert hd.should_notify(r, 91, "C", cfg, now=1400.0 + 3600)
    r.delete("notify:hms:91:C")


def test_printerd_suppresses_flickering_hms(worker, emitted):  # noqa: F811
    w, adapter, pid, _c = worker
    for k in w.redis.scan_iter(f"notify:hms:{pid}:*"):
        w.redis.delete(k)
    pub = adapter.public_state(cass.SNAPSHOT_IDLE)
    pub.hms = []
    w._write_public(pub)
    pub.hms = [{"attr": 0x03000100, "code": 0x10001}]
    w._write_public(pub)
    pub.hms = []
    w._write_public(pub)
    pub.hms = [{"attr": 0x03000100, "code": 0x10001}]
    w._write_public(pub)
    assert [e[0] for e in emitted] == ["hms_error"]


def test_send_one_attaches_photo_only_when_enabled(monkeypatch, sent):
    monkeypatch.setattr(ntask, "fetch_photo", lambda pid, payload: b"JPEG")
    on = _channel(attach_photo=True)
    off = _channel(attach_photo=False)
    ntask.send_one.run(on, "job_finished", None, {})
    ntask.send_one.run(off, "job_finished", None, {})
    assert {cid: m.photo for cid, m in sent} == {on: b"JPEG", off: None}
    monkeypatch.setattr(ntask, "fetch_photo", lambda pid, payload: None)  # no frame: silent
    sent.clear()
    ntask.send_one.run(on, "job_finished", None, {})
    assert sent[0][1].photo is None


async def test_notify_settings_api(authenticated_client):
    c = authenticated_client
    body = (await c.get("/api/notifications/settings")).json()
    assert body == {"hms_renotify_clear_s": 300, "hms_renotify_after_s": 3600}
    body = (await c.patch("/api/notifications/settings", json={"hms_renotify_clear_s": 60})).json()
    assert body == {"hms_renotify_clear_s": 60, "hms_renotify_after_s": 3600}
    assert (
        await c.patch("/api/notifications/settings", json={"hms_renotify_clear_s": -1})
    ).status_code == 422


def test_bad_stored_quiet_zone_falls_back_to_app_zone(monkeypatch):
    from app.services.notify import delivery

    monkeypatch.setattr(delivery, "default_name", lambda: "UTC")
    quiet = {"start": "22:00", "end": "07:00", "tz": "Mars/Olympus"}
    assert in_quiet_hours(quiet, datetime(2026, 1, 1, 23, 0, tzinfo=UTC))
    assert not in_quiet_hours(quiet, datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
