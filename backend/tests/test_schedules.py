"""Maintenance scheduler: registry defaults, schedule maths, due/claim rules,
run idempotency and locks, the beat wiring, and the admin API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import Setting
from app.models.library import Blob
from app.services import schedules as sc
from app.services import settings_store as store
from app.services import tz as tzmod
from app.tasks import schedules as st
from app.tasks.base import sync_session
from app.tasks.celery_app import celery_app
from tests.test_blob_sweep import _blob

NY = ZoneInfo("America/New_York")
SETTINGS = get_settings()


def L(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=NY)


@pytest.fixture(autouse=True)
def _ny(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    tzmod.reset_cache()


def J(i):
    return sc.BY_ID[i]


def cfg(job="blob_sweep", **kw):
    j = J(job)
    base = sc.parse_cfg(j, {})
    for k, v in kw.items():
        setattr(base, k, v)
    return base


class Sent:
    def __init__(self):
        self.slots = []

    def __call__(self, slot):
        self.slots.append(slot)


def claim(s, job, now, sent=None):
    """Claim a slot and simulate its run finishing (so it is not 'lost')."""
    sent = sent if sent is not None else Sent()
    got = sc.claim(s, SETTINGS, J(job), now, sent)
    if got:
        sc.mark_slot_done(s, J(job), sent.slots[-1])
    return got


def arm(s, job, now, **row):
    s.merge(Setting(key=sc.row_key(job), value={"armed_at": now.isoformat(), **row}))
    s.commit()


# --- registry ---------------------------------------------------------------


def test_defaults_equal_the_former_beat_entries():
    got = {j.id: (j.kind, j.time, j.every_min) for j in sc.JOBS}
    assert got["billing_recompute"] == ("daily", "00:05", 0)
    assert got["sensors_prune"][:2] == ("daily", "03:15")
    assert got["archive_purge"][:2] == ("daily", "03:30")
    assert got["obico_prune"][:2] == ("daily", "03:30")
    assert got["trash_purge"][:2] == ("daily", "03:45")
    assert got["blob_sweep"][:2] == ("daily", "04:10")
    assert got["updates_check"][:2] == ("daily", "04:17")
    assert got["firmware_check"] == ("interval", "00:00", 24 * 60)
    assert got["stock_forecast"] == ("interval", "00:00", 6 * 60)
    assert got["spoolman_reconcile"] == ("interval", "00:00", 5)
    assert all(j.days == tuple(range(7)) for j in sc.JOBS)
    assert J("billing_recompute").always_on


def test_beat_has_one_gate_and_no_moved_crontabs():
    beat = celery_app.conf.beat_schedule
    assert beat["schedules-gate"]["schedule"] == st.GATE_INTERVAL_S
    for gone in (
        "billing-recompute",
        "sensors-prune",
        "trash-purge",
        "blob-sweep",
        "updates-check",
        "obico-prune",
        "archive-purge",
        "firmware-check",
        "stock-forecast",
        "spoolman-reconcile",
    ):
        assert gone not in beat
    for kept in ("dispatch-queue", "notify-deliver", "beat-tick", "backup-scheduled", "ha-poll"):
        assert kept in beat
    assert set(st.RUNNERS) == {j.id for j in sc.JOBS if not j.external}


def test_retention_defaults_come_from_existing_settings():
    with sync_session() as s:
        c = sc.parse_cfg(J("trash_purge"), {}, s, SETTINGS)
        assert c.extra["days"] == 30
        assert sc.parse_cfg(J("sensors_prune"), {}, s, SETTINGS).extra["days"] == 30
        assert sc.parse_cfg(J("archive_purge"), {}, s, SETTINGS).enabled is False
        assert sc.parse_cfg(J("obico_prune"), {}, s, SETTINGS).extra["days"] == 30
        assert sc.parse_cfg(J("blob_sweep"), {}, s, SETTINGS).extra["keep_hours"] == 24


def test_minimum_keep_covers_the_redelivery_window():
    from app.tasks.celery_app import VISIBILITY_TIMEOUT_S

    assert J("blob_sweep").fields[0].lo * 3600 >= 2 * VISIBILITY_TIMEOUT_S


# --- maths ----------------------------------------------------------------------


def test_weekday_rollover_and_dst():
    mon = cfg(days=[0])
    now = L(2026, 12, 11, 12)  # Friday
    assert sc.latest_slot(mon, now, NY) == L(2026, 12, 7, 4, 10)
    assert sc.next_slot(mon, now, NY) == L(2026, 12, 14, 4, 10)
    assert sc.next_slot(cfg(days=[2]), L(2026, 12, 30, 5), NY) == L(2027, 1, 6, 4, 10)
    spring = cfg(time="02:30")  # does not exist on 2026-03-08
    assert sc.latest_slot(spring, L(2026, 3, 8, 12), NY) == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    fall = cfg(time="01:30")  # happens twice on 2026-11-01: first pass only
    first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert sc.latest_slot(fall, datetime(2026, 11, 1, 6, 45, tzinfo=UTC), NY) == first
    assert sc.next_slot(fall, datetime(2026, 11, 1, 6, 45, tzinfo=UTC), NY) == L(2026, 11, 2, 1, 30)


# --- due / claim -------------------------------------------------------------------


def test_first_sight_arms_without_firing_a_past_slot():
    with sync_session() as s:
        sc.ensure_rows(s, L(2026, 12, 11, 4, 30))
        assert sc.most_overdue(s, SETTINGS, L(2026, 12, 11, 4, 31)) == []
        due = sc.most_overdue(s, SETTINGS, L(2026, 12, 12, 4, 11))
        assert "blob_sweep" in [j.id for _, j in due]


def test_runs_once_per_slot_and_not_before():
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 10, 12))
        assert not claim(s, "blob_sweep", L(2026, 12, 11, 4, 9))
        assert claim(s, "blob_sweep", L(2026, 12, 11, 4, 10))
        assert not claim(s, "blob_sweep", L(2026, 12, 11, 4, 11))
        assert not claim(s, "blob_sweep", L(2026, 12, 11, 23))
        assert claim(s, "blob_sweep", L(2026, 12, 12, 4, 10))


def test_missed_slot_runs_once_however_late():
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 1, 12), days=[0])  # Mondays
        sent = Sent()
        assert claim(s, "blob_sweep", L(2026, 12, 10, 9), sent)  # Mon Dec 7 missed, 3 days late
        assert not claim(s, "blob_sweep", L(2026, 12, 10, 9, 1), sent)
        assert (
            len(sent.slots) == 1
            and sent.slots[0] == L(2026, 12, 7, 4, 10).astimezone(UTC).isoformat()
        )


def test_publish_failure_rolls_back_the_claim():
    def boom(slot):
        raise RuntimeError("broker down")

    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 10, 12))
        with pytest.raises(RuntimeError):
            sc.claim(s, SETTINGS, J("blob_sweep"), L(2026, 12, 11, 4, 10), boom)
    with sync_session() as s:
        assert claim(s, "blob_sweep", L(2026, 12, 11, 4, 12))  # slot still due


def test_interval_job_and_most_overdue_first():
    t0 = L(2026, 12, 11, 4, 0)
    with sync_session() as s:
        for j in sc.JOBS:
            s.merge(
                Setting(key=sc.row_key(j.id), value={"armed_at": L(2026, 12, 10, 12).isoformat()})
            )
        s.commit()
        due = sc.most_overdue(s, SETTINGS, t0 + timedelta(hours=1))
        ids = [j.id for _, j in due]
        assert (
            ids[0] == "firmware_check"
            or ids[0] == "spoolman_reconcile"
            or ids[0] == "stock_forecast"
        )
        assert [d for d, _ in due] == sorted(d for d, _ in due)
        assert claim(s, "spoolman_reconcile", t0 + timedelta(hours=1))
        assert not claim(s, "spoolman_reconcile", t0 + timedelta(hours=1, minutes=4))
        assert claim(s, "spoolman_reconcile", t0 + timedelta(hours=1, minutes=5, seconds=1))


def test_keep_only_edit_does_not_drop_a_pending_slot_but_timing_edit_rearms():
    now = L(2026, 12, 11, 6)
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 10, 12))
        sc.apply_update(s, SETTINGS, J("blob_sweep"), {"extra": {"keep_hours": 48}}, now=now)
        assert claim(s, "blob_sweep", now)  # 04:10 slot still due
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 10, 12))
        sc.apply_update(s, SETTINGS, J("blob_sweep"), {"time": "05:00"}, now=now)
        assert not claim(
            s, "blob_sweep", now + timedelta(minutes=1)
        )  # 05:00 already past: re-armed
        assert claim(s, "blob_sweep", L(2026, 12, 12, 5))


def test_reenable_and_tz_change_rearm():
    now = L(2026, 12, 11, 6)
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 10, 12), enabled=False)
        assert not claim(s, "blob_sweep", L(2026, 12, 11, 5))
        sc.apply_update(s, SETTINGS, J("blob_sweep"), {"enabled": True}, now=now)
        assert not claim(s, "blob_sweep", now + timedelta(minutes=1))
    with sync_session() as s:
        arm(s, "trash_purge", L(2026, 12, 10, 12))
        sc.rearm_all(s, now)
        s.commit()
        assert not claim(s, "trash_purge", now + timedelta(minutes=1))


def test_validation_and_always_on():
    with sync_session() as s:
        for job, bad in [
            ("blob_sweep", {"extra": {"keep_hours": 11}}),
            ("blob_sweep", {"extra": {"keep_hours": 2161}}),
            ("blob_sweep", {"time": "24:00"}),
            ("blob_sweep", {"days": []}),
            ("blob_sweep", {"days": [7]}),
            ("blob_sweep", {"every_min": 5}),
            ("spoolman_reconcile", {"every_min": 0}),
            ("spoolman_reconcile", {"time": "01:00"}),
            ("billing_recompute", {"enabled": False}),
            ("obico_prune", {"extra": {"days": 0}}),
            ("blob_sweep", {"extra": {"nope": 1}}),
        ]:
            with pytest.raises(sc.InvalidSchedule):
                sc.apply_update(s, SETTINGS, J(job), bad)
            s.rollback()


def test_adapters_write_the_existing_settings():
    with sync_session() as s:
        sc.apply_update(s, SETTINGS, J("trash_purge"), {"extra": {"days": 7}})
        sc.apply_update(s, SETTINGS, J("sensors_prune"), {"extra": {"days": 10}})
        sc.apply_update(s, SETTINGS, J("archive_purge"), {"enabled": True, "extra": {"days": 90}})
        sc.apply_update(s, SETTINGS, J("updates_check"), {"enabled": False})
        sc.apply_update(
            s, SETTINGS, J("backups"), {"enabled": True, "every_min": 120, "extra": {"keep": 3}}
        )
    with sync_session() as s:
        from app.services.app_config import get_app_config_sync
        from app.services.ops_settings import get_ops_config_sync

        a = get_app_config_sync(s, SETTINGS)
        assert (a.trash_retention_days, a.sensor_history_days) == (7, 10)
        p = store.get_value_sync(s, "archive_purge")
        assert p["enabled"] is True and p["older_than_days"] == 90
        o = get_ops_config_sync(s, SETTINGS)
        assert (
            o.update_check_enabled,
            o.backup_enabled,
            o.backup_interval_hours,
            o.backup_retention,
        ) == (False, True, 2, 3)


def test_unreadable_zone_falls_back(caplog):
    with sync_session() as s:
        s.merge(Setting(key=tzmod.TZ_KEY, value={"timezone": "Nope/Zone"}))
        s.commit()
        assert tzmod.effective_name(s) == "America/New_York"


# --- gate task / run_job -------------------------------------------------------------


@pytest.fixture
def sent_tasks(monkeypatch):
    calls = []
    monkeypatch.setattr(
        celery_app, "send_task", lambda name, args=None, **kw: calls.append((name, args))
    )
    return calls


def test_gate_publishes_one_job_per_tick(sent_tasks):
    long_ago = datetime.now(UTC) - timedelta(days=3)
    with sync_session() as s:
        for j in sc.JOBS:
            s.merge(Setting(key=sc.row_key(j.id), value={"armed_at": long_ago.isoformat()}))
        s.commit()
    first = st.gate()
    second = st.gate()
    assert first and second and first != second
    assert [c[0] for c in sent_tasks] == [st.RUN_TASK, st.RUN_TASK]
    assert sent_tasks[0][1][0] == first and sent_tasks[0][1][2] is False


def test_gate_survives_broker_failure(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(celery_app, "send_task", boom)
    long_ago = datetime.now(UTC) - timedelta(days=3)
    with sync_session() as s:
        for j in sc.JOBS:
            s.merge(Setting(key=sc.row_key(j.id), value={"armed_at": long_ago.isoformat()}))
        s.commit()
    assert st.gate() is None
    with sync_session() as s:
        assert sc.most_overdue(s, SETTINGS, datetime.now(UTC))  # nothing consumed


def _age(s, h, hours):
    s.get(Blob, h).first_seen_at = datetime.now(UTC) - timedelta(hours=hours)


@pytest.mark.usefixtures("library_root", "data_dir")
def test_run_job_uses_keep_time_is_idempotent_per_slot_and_records(redis_url):
    with sync_session() as s:
        a, b = _blob(s, "rj30", old=False), _blob(s, "rj60", old=False)
        _age(s, a, 30)
        _age(s, b, 60)
        arm(s, "blob_sweep", L(2026, 12, 1, 0), extra={"keep_hours": 48})
    slot = "2026-12-11T09:10:00+00:00"
    assert st.run_job("blob_sweep", slot, False) == "removed 1"
    with sync_session() as s:
        assert set(s.scalars(select(Blob.hash).where(Blob.hash.in_([a, b])))) == {a}
        v = sc.read_row(s, J("blob_sweep"))
        assert v["last_status"] == "ok" and v["done_slot"] == slot and "running" not in v
    assert st.run_job("blob_sweep", slot, False) is None  # duplicate delivery of the same slot
    assert st.run_job("blob_sweep", "", True) is not None  # manual always runs
    with sync_session() as s:
        assert sc.read_row(s, J("blob_sweep"))["done_slot"] == slot  # manual never consumes a slot


def test_run_job_records_errors_and_isolates(monkeypatch, redis_url):
    monkeypatch.setitem(
        st.RUNNERS, "sensors_prune", lambda s, st_: (_ for _ in ()).throw(ValueError("bad"))
    )
    assert st.run_job("sensors_prune", "slot1", False).startswith("ValueError")
    with sync_session() as s:
        v = sc.read_row(s, J("sensors_prune"))
        assert v["last_status"] == "error" and v["done_slot"] == "slot1"
    assert st.run_job("trash_purge", "slot1", False) is not None  # others unaffected


# --- API -------------------------------------------------------------------------------

URL = "/api/admin/schedules"


async def test_api_get_put_and_permissions(authenticated_client, viewer_client, sent_tasks):
    r = await authenticated_client.get(URL)
    assert r.status_code == 200
    j = r.json()
    assert j["timezone"] == {
        "timezone": "",
        "effective": "America/New_York",
        "server_default": "America/New_York",
        "error": None,
    }
    jobs = {x["id"]: x for x in j["jobs"]}
    assert jobs["blob_sweep"]["time"] == "04:10" and jobs["blob_sweep"]["fields"][0]["value"] == 24
    assert jobs["billing_recompute"]["always_on"] and jobs["blob_sweep"]["next_run"]
    for method, path, body in [
        ("get", "", None),
        ("put", "/timezone", {"timezone": "UTC"}),
        ("put", "/jobs/blob_sweep", {"time": "01:00"}),
        ("post", "/jobs/blob_sweep/run", None),
    ]:
        kw = {"json": body} if body is not None else {}
        assert (await getattr(viewer_client, method)(URL + path, **kw)).status_code == 403
    r = await authenticated_client.put(URL + "/timezone", json={"timezone": "Asia/Tokyo"})
    assert r.json()["effective"] == "Asia/Tokyo"
    assert (
        await authenticated_client.put(URL + "/timezone", json={"timezone": "Not/AZone"})
    ).status_code == 422
    r = await authenticated_client.put(
        URL + "/jobs/blob_sweep",
        json={"days": [1, 3], "time": "02:45", "extra": {"keep_hours": 72}},
    )
    assert (
        r.status_code == 200 and r.json()["days"] == [1, 3] and r.json()["fields"][0]["value"] == 72
    )
    for bad in ({"time": "25:00"}, {"days": []}, {"extra": {"keep_hours": 11}}):
        assert (
            await authenticated_client.put(URL + "/jobs/blob_sweep", json=bad)
        ).status_code == 422
    assert (
        await authenticated_client.put(URL + "/jobs/billing_recompute", json={"enabled": False})
    ).status_code == 422
    assert (await authenticated_client.put(URL + "/jobs/nope", json={})).status_code == 404
    assert (await authenticated_client.post(URL + "/jobs/backups/run")).status_code == 400
    r = await authenticated_client.post(URL + "/jobs/blob_sweep/run")
    assert r.status_code == 202 and sent_tasks[-1] == (st.RUN_TASK, ["blob_sweep", "", True, 0])
    tzs = (await authenticated_client.get(URL + "/timezones")).json()
    assert "America/New_York" in tzs and "UTC" in tzs


async def test_api_run_now_conflicts_while_running(authenticated_client, redis_url, sent_tasks):
    from app.services.redis_pool import get_sync_redis

    lock = get_sync_redis(redis_url).lock(st.lock_key("blob_sweep"), timeout=30)
    assert lock.acquire(blocking=False)
    try:
        assert (await authenticated_client.post(URL + "/jobs/blob_sweep/run")).status_code == 409
    finally:
        lock.release()


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_leftovers_split_and_cleanup_uses_keep_even_when_disabled(authenticated_client):
    with sync_session() as s:
        a, b = _blob(s, "api30", old=False), _blob(s, "api60", old=False)
        _age(s, a, 30)
        _age(s, b, 60)
        s.commit()
    await authenticated_client.put(
        URL + "/jobs/blob_sweep", json={"enabled": False, "extra": {"keep_hours": 48}}
    )
    j = (await authenticated_client.get("/api/admin/blobs/leftovers")).json()
    assert (j["count"], j["ready"], j["recent"]) == (2, 1, 1)
    r = await authenticated_client.post("/api/admin/blobs/leftovers/cleanup")
    assert r.status_code == 200 and r.json()["deleted"] == 1


# --- time-zone setting consumers -------------------------------------------------------


# === review fixes ===================================================================

import threading  # noqa: E402


def test_missing_values_default_but_invalid_ones_are_problems():
    c = sc.parse_cfg(J("blob_sweep"), {})
    assert c.problems == [] and c.extra["keep_hours"] == 24
    bad = sc.parse_cfg(
        J("blob_sweep"),
        {"days": "x", "time": "99:99", "extra": {"keep_hours": 1}, "enabled": "yes"},
    )
    assert len(bad.problems) == 4
    assert bad.time == "04:10" and bad.extra["keep_hours"] == 24  # defaults only for display


@pytest.mark.usefixtures("library_root", "data_dir")
def test_deleting_job_with_invalid_settings_does_not_run_and_shows_error(redis_url):
    with sync_session() as s:
        h = _blob(s, "corrupt")
        arm(s, "blob_sweep", L(2026, 12, 1), extra={"keep_hours": 1})  # below the 12 h minimum
    out = st.run_job("blob_sweep", "slotc", False)
    assert out and "invalid" in out
    with sync_session() as s:
        assert s.get(Blob, h) is not None  # nothing deleted
        v = sc.read_row(s, J("blob_sweep"))
        assert v["last_status"] == "error" and "keep_hours" in v["last_result"]


def test_non_deleting_job_with_invalid_settings_falls_back(monkeypatch, redis_url):
    monkeypatch.setitem(st.RUNNERS, "firmware_check", lambda s, st_: "checked")
    with sync_session() as s:
        arm(s, "firmware_check", L(2026, 12, 1), every_min=-5)
    assert st.run_job("firmware_check", "slotf", False) == "checked"


def test_disabled_job_is_skipped_at_run_time(monkeypatch, redis_url):
    monkeypatch.setitem(
        st.RUNNERS, "trash_purge", lambda s, st_: (_ for _ in ()).throw(AssertionError("ran"))
    )
    with sync_session() as s:
        arm(s, "trash_purge", L(2026, 12, 1), enabled=False)
    assert st.run_job("trash_purge", "slotd", False) is None
    with sync_session() as s:
        assert sc.read_row(s, J("trash_purge"))["last_status"] == "skipped"


def test_ensure_rows_arms_missing_and_unparsable_armed_at():
    with sync_session() as s:
        for j in sc.JOBS:
            s.merge(Setting(key=sc.row_key(j.id), value={"enabled": True}))  # no armed_at
        s.merge(
            Setting(key=sc.row_key("blob_sweep"), value={"armed_at": "garbage", "last_slot": "x"})
        )
        s.commit()
        now = L(2026, 12, 11, 12)
        sc.ensure_rows(s, now)
    with sync_session() as s:
        for j in sc.JOBS:
            assert sc._dt(sc.read_row(s, j).get("armed_at")) is not None, j.id
        assert sc.read_row(s, J("blob_sweep"))["armed_at"] == now.astimezone(UTC).isoformat()


def test_busy_lock_never_marks_the_slot_done_and_retries(redis_url, sent_tasks):
    from app.services.redis_pool import get_sync_redis

    lock = get_sync_redis(redis_url).lock(st.lock_key("trash_purge"), timeout=30)
    assert lock.acquire(blocking=False)
    try:
        assert st.run_job("trash_purge", "s9", False) is None
        with sync_session() as s:
            assert "done_slot" not in sc.read_row(s, J("trash_purge"))
        assert sent_tasks[-1][0] == st.RUN_TASK and sent_tasks[-1][1][:3] == [
            "trash_purge",
            "s9",
            False,
        ]
        assert sent_tasks[-1][1][3] == 1  # attempt counter
        assert st.is_running("trash_purge")
        # after the cap the run gives up visibly, still without consuming the slot
        assert st.run_job("trash_purge", "s9", False, st.MAX_BUSY_RETRIES) is None
        with sync_session() as s:
            v = sc.read_row(s, J("trash_purge"))
            assert v["last_status"] == "error" and "done_slot" not in v
    finally:
        lock.release()
    assert not st.is_running("trash_purge")


def test_real_duplicates_still_stop_at_done_slot(monkeypatch, redis_url):
    calls = []
    monkeypatch.setitem(st.RUNNERS, "trash_purge", lambda s, st_: calls.append(1) or "ok")
    assert st.run_job("trash_purge", "dup", False) == "ok"
    assert st.run_job("trash_purge", "dup", False) is None
    assert len(calls) == 1


def test_time_limits_ordered_and_match_previous_limits(sent_tasks):
    for j in sc.JOBS:
        assert j.soft_s < j.hard_s < j.lock_ttl, j.id
    assert (J("spoolman_reconcile").soft_s, J("spoolman_reconcile").hard_s) == (120, 150)
    assert (J("stock_forecast").soft_s, J("stock_forecast").hard_s) == (120, 150)
    assert (J("firmware_check").soft_s, J("firmware_check").hard_s) == (300, 330)
    assert (J("updates_check").soft_s, J("updates_check").hard_s) == (30, 40)
    assert (J("trash_purge").soft_s, J("trash_purge").hard_s) == (3600, 3900)


def test_gate_and_manual_publish_pass_the_job_limits(monkeypatch):
    calls = []
    monkeypatch.setattr(
        celery_app, "send_task", lambda name, args=None, **kw: calls.append((args, kw))
    )
    st._publish("firmware_check")("slot")
    assert calls[0][1]["soft_time_limit"] == 300 and calls[0][1]["time_limit"] == 330


def test_lost_run_becomes_due_again_with_capped_attempts():
    t0 = L(2026, 12, 11, 4, 10)
    with sync_session() as s:
        arm(s, "trash_purge", L(2026, 12, 10, 12))
        sent = Sent()
        assert sc.claim(s, SETTINGS, J("trash_purge"), L(2026, 12, 11, 3, 45), sent)
        slot = sent.slots[0]
        hard = J("trash_purge").hard_s
        # still within the job's time limit: not lost
        assert not claim(s, "trash_purge", L(2026, 12, 11, 3, 46))
        late = L(2026, 12, 11, 3, 45) + timedelta(seconds=hard + 120)
        # a held lock means it is still running
        assert not sc.claim(s, SETTINGS, J("trash_purge"), late, sent, lock_held=lambda _id: True)
        assert sc.claim(s, SETTINGS, J("trash_purge"), late, sent, lock_held=lambda _id: False)
        assert sent.slots[-1] == slot  # same slot id, so run_job dedupes real duplicates
        late2 = late + timedelta(seconds=hard + 120)
        assert sc.claim(s, SETTINGS, J("trash_purge"), late2, sent)
        late3 = late2 + timedelta(seconds=hard + 120)
        assert not sc.claim(s, SETTINGS, J("trash_purge"), late3, sent)  # cap reached: gives up
        v = sc.read_row(s, J("trash_purge"))
        assert v["last_status"] == "error" and "lost" in v["last_result"] and v["done_slot"] == slot
        assert t0  # silence unused


def test_finished_run_is_not_reclaimed():
    with sync_session() as s:
        arm(s, "trash_purge", L(2026, 12, 10, 12))
        sent = Sent()
        assert sc.claim(s, SETTINGS, J("trash_purge"), L(2026, 12, 11, 3, 45), sent)
        sc.mark_slot_done(s, J("trash_purge"), sent.slots[0])
        assert not claim(s, "trash_purge", L(2026, 12, 11, 12))


def test_apply_update_commits_once_so_the_row_lock_holds(monkeypatch):
    with sync_session() as s:
        arm(s, "trash_purge", L(2026, 12, 10, 12))
        n = []
        real = s.commit
        monkeypatch.setattr(s, "commit", lambda: (n.append(1), real())[1])
        sc.apply_update(s, SETTINGS, J("trash_purge"), {"extra": {"days": 9}, "enabled": False})
        assert len(n) == 1


def test_two_gates_claim_one_slot_even_with_the_first_held_open():
    started, release = threading.Event(), threading.Event()
    sent, results = [], {}

    def first_publish(slot):
        sent.append(slot)
        started.set()
        assert release.wait(10)  # the first claim stays open (row lock held)

    with sync_session() as a:
        arm(a, "blob_sweep", L(2026, 12, 10, 12))

    def gate_a():
        with sync_session() as s:
            results["a"] = sc.claim(
                s, SETTINGS, J("blob_sweep"), L(2026, 12, 11, 4, 10), first_publish
            )

    def gate_b():
        with sync_session() as s:
            results["b"] = sc.claim(
                s, SETTINGS, J("blob_sweep"), L(2026, 12, 11, 4, 10), sent.append
            )

    ta = threading.Thread(target=gate_a)
    ta.start()
    assert started.wait(10)
    tb = threading.Thread(target=gate_b)
    tb.start()
    tb.join(0.7)
    assert tb.is_alive()  # blocked on the first claim's row lock, not racing past it
    release.set()
    ta.join(10)
    tb.join(10)
    assert results == {"a": True, "b": False} and len(sent) == 1


def test_restore_strips_server_state_and_rearms(monkeypatch):
    import json

    from app.services import backup

    stale = {
        "enabled": True,
        "days": [1],
        "time": "05:00",
        "armed_at": "2020-01-01T00:00:00+00:00",
        "last_slot": "2020-01-01T00:00:00+00:00",
        "done_slot": "x",
        "claimed_at": "x",
        "attempts": 2,
        "running": {"slot": "x"},
        "last_run_at": "x",
        "last_status": "ok",
        "last_result": "removed 9",
    }
    payload = json.dumps({"sched:blob_sweep": stale, "sched:tz": {"timezone": "UTC"}}).encode()

    class FakeBackend:
        def read(self, path):
            return iter([payload])

    monkeypatch.setattr(backup, "resolve_backend_sync", lambda s, st_: FakeBackend())
    run = type("R", (), {"status": "ok", "location": "x"})()
    now_before = datetime.now(UTC)
    with sync_session() as s:
        arm(s, "trash_purge", L(2020, 1, 1))  # an existing row that is not in the file
        assert backup.restore_settings(s, SETTINGS, run) == 2
    with sync_session() as s:
        v = sc.read_row(s, J("blob_sweep"))
        assert (v["days"], v["time"]) == ([1], "05:00")
        for k in (
            "last_slot",
            "done_slot",
            "claimed_at",
            "attempts",
            "running",
            "last_run_at",
            "last_status",
            "last_result",
        ):
            assert k not in v, k
        assert sc._dt(v["armed_at"]) >= now_before
        assert sc._dt(sc.read_row(s, J("trash_purge"))["armed_at"]) >= now_before  # re-armed too
        # a restore never makes a purge immediately due
        assert sc.most_overdue(s, SETTINGS, datetime.now(UTC)) == []


# --- API / settings --------------------------------------------------------------------


async def test_partial_app_settings_put_does_not_clobber_schedule_changes(authenticated_client):
    r = await authenticated_client.put(URL + "/jobs/trash_purge", json={"extra": {"days": 7}})
    assert r.status_code == 200
    r = await authenticated_client.put("/api/settings/app", json={"sensor_history_days": 40})
    assert r.status_code == 200, r.text
    j = (await authenticated_client.get("/api/settings/app")).json()
    assert j["trash_retention_days"] == 7 and j["sensor_history_days"] == 40
    full = {**j, "trash_retention_days": 11}  # existing full-body clients keep working
    assert (await authenticated_client.put("/api/settings/app", json=full)).json()[
        "trash_retention_days"
    ] == 11


async def test_partial_archive_purge_put_keeps_unsent_fields(authenticated_client):
    await authenticated_client.put(URL + "/jobs/archive_purge", json={"extra": {"days": 90}})
    r = await authenticated_client.put("/api/settings/archive_purge", json={"enabled": True})
    assert r.status_code == 200
    j = (await authenticated_client.get("/api/settings/archive_purge")).json()
    assert j["enabled"] is True and j["older_than_days"] == 90


async def test_job_error_and_backup_unit_in_api(authenticated_client):
    with sync_session() as s:
        arm(s, "blob_sweep", L(2026, 12, 1), extra={"keep_hours": 1})
    jobs = {x["id"]: x for x in (await authenticated_client.get(URL)).json()["jobs"]}
    assert "keep_hours" in jobs["blob_sweep"]["error"]
    assert jobs["trash_purge"]["error"] is None
    assert jobs["backups"]["fields"][0]["unit"] == "count"


async def test_purge_stats_reports_the_real_schedule(authenticated_client):
    await authenticated_client.put(
        URL + "/jobs/archive_purge",
        json={"enabled": True, "time": "05:20", "days": [0, 1, 2, 3, 4, 5, 6]},
    )
    j = (await authenticated_client.get("/api/archives/purge/stats")).json()
    assert j["next_run"] and "05:20" in j["next_run"] and "03:30" not in j["next_run"]
    await authenticated_client.put(URL + "/jobs/archive_purge", json={"enabled": False})
    assert (await authenticated_client.get("/api/archives/purge/stats")).json()["next_run"] is None


@pytest.fixture
def held(redis_url):
    from app.services.redis_pool import get_sync_redis

    locks = []

    def hold(job_id):
        lock = get_sync_redis(redis_url).lock(st.lock_key(job_id), timeout=30)
        assert lock.acquire(blocking=False)
        locks.append(lock)

    yield hold
    for lock in locks:
        lock.release()


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_other_manual_paths_take_the_run_lock(authenticated_client, held, monkeypatch):
    held("archive_purge")
    held("blob_sweep")
    held("updates_check")
    held("spoolman_reconcile")
    assert (await authenticated_client.post("/api/archives/purge/run")).status_code == 409
    assert (
        await authenticated_client.post("/api/admin/blobs/leftovers/cleanup")
    ).status_code == 409
    assert (await authenticated_client.post("/api/admin/updates/check")).status_code == 409
    from app.api import spoolman as spoolman_api

    async def active(db):
        return type("C", (), {"active": True})()

    monkeypatch.setattr(spoolman_api.spoolman, "get_config", active)
    assert (await authenticated_client.post("/api/spoolman/sync")).status_code == 409


def test_scheduled_updates_check_skips_when_the_lock_is_held(held):
    from app.tasks.ops import updates_check

    held("updates_check")
    assert updates_check() == {"skipped": "busy"}


# --- weak tests, strengthened -------------------------------------------------------------


def test_quiet_hours_unset_zone_follows_the_app_setting_only_in_auckland():
    from app.services.notify.delivery import in_quiet_hours

    # 12:00 UTC = 07:00 New York (server default) = 01:00 Auckland. The window is
    # quiet only for an Auckland clock, so UTC, New York and Auckland all differ.
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    window = {"start": "00:00", "end": "03:00"}
    assert not in_quiet_hours(window, now)  # unset -> server default (New York)
    with sync_session() as s:
        s.merge(Setting(key=tzmod.TZ_KEY, value={"timezone": "Pacific/Auckland"}))
        s.commit()
    tzmod.reset_cache()
    assert in_quiet_hours(window, now)  # unset -> the app setting (Auckland)
    assert not in_quiet_hours({**window, "tz": "UTC"}, now)  # explicit zone wins


def test_billing_month_boundary_follows_the_app_time_zone(
    make_sync_user, make_cost_center, make_queue_item
):
    from decimal import Decimal

    from app.models import LedgerEntry
    from app.models.enums import LedgerKind
    from app.services import billing

    with sync_session() as s:
        user = make_sync_user(s, "tzuser")
        cc = make_cost_center(s, "tz budget", owner_user_id=user.id, budget_monthly=Decimal("100"))
        item = make_queue_item(s, position=1, cost_center_id=cc.id)
        s.commit()
        # 2026-11-30 12:00 UTC is already December 1st in Auckland, still November 30th in New York.
        s.add(
            LedgerEntry(
                cost_center_id=cc.id,
                kind=LedgerKind.CHARGE,
                amount=Decimal("-9.00"),
                print_queue_id=item.id,
                created_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
            )
        )
        s.commit()
        now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
        assert billing.figures(s, cc, now=now).month_spent == Decimal(
            "0"
        )  # server default: New York
        s.merge(Setting(key=tzmod.TZ_KEY, value={"timezone": "Pacific/Auckland"}))
        s.commit()
        assert billing.figures(s, cc, now=now).month_spent == Decimal("9.00")
