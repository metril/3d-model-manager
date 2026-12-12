"""Scheduler data safety: one strict read for every deleting value, one locked
write for every writer, one re-arm rule (a slot at or before ``armed_at`` never
fires). Each test pins one way a job could delete more than was configured."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.models import BackupRun, Setting
from app.models.library import Blob
from app.services import schedules as sc
from app.services import settings_store as store
from app.services import tz as tzmod
from app.tasks import schedules as st
from app.tasks.base import sync_session
from tests.test_blob_sweep import _blob

S = get_settings()
URL = "/api/admin/schedules"


def J(i):
    return sc.BY_ID[i]


def now():
    return datetime.now(UTC)


@pytest.fixture(autouse=True)
def _tz(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    tzmod.reset_cache()


def put(key, v):
    with sync_session() as s:
        s.merge(Setting(key=key, value=v))
        s.commit()


def arm(job, at, **kw):
    put(sc.row_key(job), {"armed_at": at.isoformat(), **kw})


def overdue(s, at=None):
    return [j.id for _, j in sc.most_overdue(s, S, at or now())]


# --- C: one re-arm rule ---------------------------------------------------------------


async def test_enabling_purge_from_its_own_card_waits_for_the_slot(authenticated_client):
    arm("archive_purge", now() - timedelta(days=5))  # upgraded long ago, purge was off
    r = await authenticated_client.put("/api/settings/archive_purge", json={"enabled": True})
    assert r.status_code == 200
    with sync_session() as s:
        assert "archive_purge" not in overdue(s)


async def test_enabling_update_check_in_ops_settings_waits_for_the_slot(authenticated_client):
    put("ops", {"update_check_enabled": False})
    arm("updates_check", now() - timedelta(days=5))
    r = await authenticated_client.put("/api/settings/ops", json={"update_check_enabled": True})
    assert r.status_code == 200, r.text
    with sync_session() as s:
        assert "updates_check" not in overdue(s)


def _lost_trash(t0):
    arm("trash_purge", t0 - timedelta(days=2))
    with sync_session() as s:
        assert sc.claim(s, S, J("trash_purge"), t0, lambda _x: None)  # then the run was killed


def test_lost_slot_does_not_fire_after_off_and_on():
    t0 = now() - timedelta(days=10)
    _lost_trash(t0)
    with sync_session() as s:
        sc.apply_update(s, S, J("trash_purge"), {"enabled": False}, t0 + timedelta(minutes=5))
        sc.apply_update(s, S, J("trash_purge"), {"enabled": True}, now())
        assert overdue(s) == []


def test_lost_slot_does_not_fire_after_a_time_change():
    t0 = now() - timedelta(hours=3)
    _lost_trash(t0)
    later = (now() + timedelta(hours=2)).strftime("%H:%M")
    with sync_session() as s:
        sc.apply_update(s, S, J("trash_purge"), {"time": later}, now())
        assert overdue(s) == []


def test_lost_slot_does_not_fire_after_rearm_all():
    _lost_trash(now() - timedelta(hours=3))
    with sync_session() as s:
        sc.rearm_all(s)
        s.commit()
        assert overdue(s) == []


def test_lost_slot_does_not_fire_after_a_zone_change():
    _lost_trash(now() - timedelta(hours=3))
    with sync_session() as s:
        tzmod.reset_cache()
        from app.api.schedules import _put_tz

        _put_tz("Pacific/Auckland")
        assert overdue(s) == []


def test_gate_keeps_a_disabled_job_armed():
    t0 = now() - timedelta(days=3)
    arm("trash_purge", t0, enabled=False)
    with sync_session() as s:
        sc.keep_armed(s, S, now())
        v = sc.read_row(s, J("trash_purge"))
        assert datetime.fromisoformat(v["armed_at"]) > t0 + timedelta(days=2)


def test_job_turned_off_and_on_between_two_ticks_does_not_catch_up():
    arm("trash_purge", now() - timedelta(days=3), enabled=True)
    with sync_session() as s:
        sc.apply_update(s, S, J("trash_purge"), {"enabled": False})
        sc.apply_update(s, S, J("trash_purge"), {"enabled": True})
        assert overdue(s) == []


def test_gate_keeps_an_invalid_job_armed():
    t0 = now() - timedelta(days=3)
    arm("trash_purge", t0)
    put("app", {"trash_retention_days": "abc"})
    with sync_session() as s:
        sc.keep_armed(s, S, now())
        v = sc.read_row(s, J("trash_purge"))
        assert datetime.fromisoformat(v["armed_at"]) > t0 + timedelta(days=2)


# --- A: one strict read ----------------------------------------------------------------


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_cleanup_now_with_an_invalid_keep_deletes_nothing(authenticated_client):
    with sync_session() as s:
        h = _blob(s, "keepsafe", old=False)
        s.get(Blob, h).first_seen_at = now() - timedelta(hours=48)
        s.commit()
    arm("blob_sweep", now(), extra={"keep_hours": 2161})
    r = await authenticated_client.post("/api/admin/blobs/leftovers/cleanup")
    assert r.status_code == 409 and "keep_hours" in r.text
    with sync_session() as s:
        assert s.get(Blob, h) is not None
    stats = await authenticated_client.get("/api/admin/blobs/leftovers")
    assert stats.status_code == 200 and "keep_hours" in (stats.json()["error"] or "")


def test_obico_retention_invalid_raises_instead_of_defaulting():
    arm("obico_prune", now(), extra={"days": 0})
    with sync_session() as s, pytest.raises(sc.InvalidSettings):
        sc.retention_days(s, S, "obico_prune")


def test_trash_purge_body_reads_strictly_right_before_deleting():
    from app.services import trash

    put("app", {"trash_retention_days": -3})
    with sync_session() as s, pytest.raises(sc.InvalidSettings):
        trash.auto_purge_sync(s, S)


def test_sensor_prune_body_reads_strictly():
    from app.tasks import sensors

    put("app", {"sensor_history_days": "30"})
    with pytest.raises(sc.InvalidSettings):
        sensors.prune()


def test_archive_purge_body_reads_strictly():
    from app.tasks import archive

    put("archive_purge", {"enabled": True, "older_than_days": 0})
    with pytest.raises(sc.InvalidSettings):
        archive.purge()


def test_archive_purge_keep_flags_are_checked():
    put("archive_purge", {"enabled": True, "keep_failed": "no"})
    with sync_session() as s, pytest.raises(sc.InvalidSettings):
        sc.require(s, S, "archive_purge")


def test_invalid_zone_stops_deleting_jobs(redis_url):
    put("sched:tz", {"timezone": "Mars/Base"})
    assert "not valid" in str(st.run_job("trash_purge", "x1", False))
    with sync_session() as s:
        assert tzmod.problem(s)


async def test_invalid_zone_is_shown(authenticated_client):
    put("sched:tz", {"timezone": "Mars/Base"})
    j = (await authenticated_client.get(URL)).json()
    assert "Mars/Base" in j["timezone"]["error"]
    trash = next(x for x in j["jobs"] if x["id"] == "trash_purge")
    assert "Mars/Base" in trash["error"] and trash["next_run"] is None


def _backup_env(deleted):
    class B:
        def walk(self, p):
            return [type("E", (), {"key": p})]

        def delete(self, k):
            deleted.append(k)

    return B()


def test_prune_refuses_a_keep_below_one():
    from app.services import backup

    deleted: list[str] = []
    with sync_session() as s:
        for i in range(4):
            s.add(BackupRun(kind="scheduled", status="ok", location=f"l{i}"))
        s.commit()
        with pytest.raises(ValueError):
            backup._prune(_backup_env(deleted), s, 0)
    assert deleted == []


def test_backup_with_invalid_keep_is_made_but_not_pruned(monkeypatch):
    from app.services import backup

    put("ops", {"backup_enabled": True, "backup_retention": 0})
    deleted: list[str] = []
    be = _backup_env(deleted)
    monkeypatch.setattr(backup, "resolve_backend_sync", lambda *_a: be)
    monkeypatch.setattr(backup, "dump_database", lambda _s, p: p.write_bytes(b"x"))
    monkeypatch.setattr(be.__class__, "write", lambda self, k, chunks: list(chunks), raising=False)
    with sync_session() as s:
        for i in range(3):
            s.add(BackupRun(kind="scheduled", status="ok", location=f"old{i}"))
        run = backup.new_run(s, "scheduled", None)
        out = backup.run_backup(s, S, run.id)
        assert out.status == "ok"
        assert "not pruned" in (out.error or "")
    assert deleted == []


# --- B: one locked write ----------------------------------------------------------------


def test_job_edit_does_not_overwrite_a_concurrent_app_settings_save(monkeypatch):
    put("app", {"trash_retention_days": 30, "sensor_history_days": 30})
    real = store.patch_value_sync

    def other_writer_first(s, key, patch):
        put("app", {"trash_retention_days": 0, "sensor_history_days": 30})  # PUT /settings/app
        return real(s, key, patch)

    monkeypatch.setattr(store, "patch_value_sync", other_writer_first)
    with sync_session() as s:
        sc.apply_update(s, S, J("sensors_prune"), {"extra": {"days": 60}})
    with sync_session() as s:
        v = store.get_value_sync(s, "app")
        assert v["trash_retention_days"] == 0 and v["sensor_history_days"] == 60


def test_a_stale_session_copy_is_never_written_back():
    arm("blob_sweep", now())
    with sync_session() as s:
        sc.read_row(s, J("blob_sweep"))
        put("sched:blob_sweep", {"armed_at": now().isoformat(), "enabled": False})
        assert sc._locked(s, J("blob_sweep")).value.get("enabled") is False


def test_unrelated_edit_does_not_repair_an_invalid_enabled():
    arm("blob_sweep", now(), enabled="false")
    with sync_session() as s:
        sc.apply_update(s, S, J("blob_sweep"), {"time": "05:00"})
        v = sc.read_row(s, J("blob_sweep"))
        assert v["enabled"] == "false"
        assert sc.parse_cfg(J("blob_sweep"), v, s, S).problems


def test_unrelated_edit_does_not_repair_an_invalid_extra():
    arm("blob_sweep", now(), extra=[720])
    with sync_session() as s:
        sc.apply_update(s, S, J("blob_sweep"), {"time": "05:00"})
        assert sc.parse_cfg(J("blob_sweep"), sc.read_row(s, J("blob_sweep")), s, S).problems


def test_unrelated_edit_leaves_other_raw_values_alone():
    put("app", {"trash_retention_days": "abc", "sensor_history_days": 30})
    with sync_session() as s:
        sc.apply_update(s, S, J("sensors_prune"), {"extra": {"days": 45}})
        v = store.get_value_sync(s, "app")
        assert v == {"trash_retention_days": "abc", "sensor_history_days": 45}


async def test_invalid_retention_can_be_repaired_from_the_page(authenticated_client):
    put("app", {"trash_retention_days": "abc"})
    assert (await authenticated_client.get(URL)).status_code == 200
    r = await authenticated_client.put(URL + "/jobs/trash_purge", json={"extra": {"days": 60}})
    assert r.status_code == 200 and r.json()["error"] is None
    assert (await authenticated_client.get("/api/settings/app")).json()[
        "trash_retention_days"
    ] == 60


async def test_app_settings_save_repairs_an_invalid_value(authenticated_client):
    put("app", {"trash_retention_days": "abc", "currency": "EUR"})
    r = await authenticated_client.put("/api/settings/app", json={"trash_retention_days": 14})
    assert r.status_code == 200 and r.json()["trash_retention_days"] == 14
    with sync_session() as s:
        assert store.get_value_sync(s, "app")["currency"] == "EUR"


async def test_ops_save_keeps_unsent_values(authenticated_client):
    put("ops", {"backup_retention": 9, "backup_interval_hours": 12})
    r = await authenticated_client.put("/api/settings/ops", json={"git_branch": "dev"})
    assert r.status_code == 200
    with sync_session() as s:
        v = store.get_value_sync(s, "ops")
        assert v["backup_retention"] == 9 and v["backup_interval_hours"] == 12


def test_purge_stats_write_keeps_the_settings():
    from app.services import archive_settings as a

    put("archive_purge", {"enabled": True, "older_than_days": "x"})
    with sync_session() as s:
        a.set_purge_stats(s, a.PurgeStats(last_deleted=3))
        v = store.get_value_sync(s, "archive_purge")
        assert v["older_than_days"] == "x" and v["last_deleted"] == 3


# --- smaller rules ----------------------------------------------------------------------


def test_begin_run_refuses_a_slot_older_than_the_last_finished_one():
    with sync_session() as s:
        s.merge(
            Setting(key=sc.row_key("trash_purge"), value={"done_slot": "2026-02-02T03:45:00+00:00"})
        )
        s.commit()
        assert not sc.begin_run(s, J("trash_purge"), "2026-02-01T03:45:00+00:00", now())
        assert sc.begin_run(s, J("trash_purge"), "2026-02-03T03:45:00+00:00", now())


def test_giving_up_on_a_busy_lock_keeps_the_active_runs_marker():
    arm("trash_purge", now(), running={"slot": "a", "started_at": now().isoformat()})
    with sync_session() as s:
        sc.finish_run(
            s,
            J("trash_purge"),
            "b",
            now(),
            "error",
            "still running",
            scheduled=True,
            consume=False,
            clear_running=False,
        )
        assert sc.read_row(s, J("trash_purge"))["running"]["slot"] == "a"


async def test_backup_interval_must_be_whole_hours(authenticated_client):
    r = await authenticated_client.put(URL + "/jobs/backups", json={"every_min": 90})
    assert r.status_code == 422 and "whole" in r.text
    r = await authenticated_client.put(URL + "/jobs/backups", json={"every_min": 120})
    assert r.status_code == 200 and r.json()["every_min"] == 120


async def test_run_now_on_a_turned_off_purge_says_so(authenticated_client):
    put("archive_purge", {"enabled": False})
    r = await authenticated_client.post(URL + "/jobs/archive_purge/run")
    assert r.status_code == 409 and "turned off" in r.text


async def test_run_now_refuses_invalid_settings(authenticated_client):
    put("app", {"trash_retention_days": "abc"})
    r = await authenticated_client.post(URL + "/jobs/trash_purge/run")
    assert r.status_code == 409 and "nothing was run" in r.text


async def test_an_invalid_job_has_no_next_run(authenticated_client):
    put("app", {"trash_retention_days": "abc"})
    j = next(
        x for x in (await authenticated_client.get(URL)).json()["jobs"] if x["id"] == "trash_purge"
    )
    assert j["error"] and j["next_run"] is None


def test_fresh_upgrade_has_nothing_due():
    put("app", {"trash_retention_days": 5})
    put("archive_purge", {"enabled": True, "older_than_days": 10})
    with sync_session() as s:
        sc.ensure_rows(s, now())
        assert overdue(s) == []


async def test_concurrent_saves_through_both_paths_never_deadlock(authenticated_client):
    """Every writer locks the job row before the settings row it adapts."""
    import asyncio

    from starlette.concurrency import run_in_threadpool

    arm("archive_purge", now())

    def job_edit(i: int) -> None:
        with sync_session() as s:
            sc.apply_update(
                s, S, J("archive_purge"), {"enabled": i % 2 == 0, "extra": {"days": 30 + i}}
            )

    def update_edit(i: int) -> None:
        with sync_session() as s:
            sc.apply_update(s, S, J("updates_check"), {"enabled": i % 2 == 1})

    for i in range(6):
        card, job, ops, ops_job = await asyncio.gather(
            authenticated_client.put("/api/settings/archive_purge", json={"enabled": i % 2 == 1}),
            run_in_threadpool(job_edit, i),
            authenticated_client.put(
                "/api/settings/ops", json={"update_check_enabled": i % 2 == 0}
            ),
            run_in_threadpool(update_edit, i),
        )
        assert card.status_code == 200 and ops.status_code == 200


@pytest.mark.parametrize("key", ["ops", "sched:updates_check"])
def test_two_writers_creating_the_same_row_both_succeed(key):
    """The second writer waits for the first one's insert, then patches its row."""
    import threading

    errors: list[BaseException] = []

    def second() -> None:
        try:
            with sync_session() as s2:
                store.patch_value_sync(s2, key, {"b": 2})
                s2.commit()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    with sync_session() as s:
        store.patch_value_sync(s, key, {"a": 1})
        s.flush()  # inserted, not committed
        t = threading.Thread(target=second)
        t.start()
        t.join(1)
        assert t.is_alive()  # waiting on the first writer
        s.commit()
    t.join(10)
    assert not errors
    with sync_session() as s:
        assert store.get_value_sync(s, key) == {"a": 1, "b": 2}


# --- invalid stored values: display, gating and repair ----------------------------------


@pytest.mark.parametrize(
    "ops",
    [
        {"backup_enabled": True, "backup_interval_hours": 0},
        {"backup_enabled": "false"},
        {"backup_enabled": True, "backup_interval_hours": "24"},
    ],
)
def test_no_backup_is_due_on_an_invalid_ops_value(ops):
    from app.services import backup

    put("ops", ops)
    with sync_session() as s:
        s.add(
            BackupRun(
                kind="scheduled",
                status="ok",
                location="x",
                created_at=now() - timedelta(days=30),
            )
        )
        s.commit()
        assert sc.parse_cfg(J("backups"), {}, s, S).problems  # the Schedules error still shows
        assert backup.due(s, S) is False


def test_invalid_keep_count_still_allows_a_backup():
    from app.services import backup

    put("ops", {"backup_enabled": True, "backup_retention": 0})
    with sync_session() as s:
        assert backup.due(s, S) is True


async def test_invalid_purge_enabled_reads_as_off(authenticated_client):
    put("archive_purge", {"enabled": "no", "older_than_days": 90})
    jobs = (await authenticated_client.get(URL)).json()["jobs"]
    assert next(j for j in jobs if j["id"] == "archive_purge")["enabled"] is False


async def test_null_update_check_in_ops_save_is_ignored(authenticated_client):
    r = await authenticated_client.put("/api/settings/ops", json={"update_check_enabled": None})
    assert r.status_code == 200
    with sync_session() as s:
        cfg = sc.parse_cfg(J("updates_check"), {}, s, S)
        assert cfg.enabled and not cfg.problems


async def test_archive_card_loads_and_repairs_invalid_keep_flags(authenticated_client):
    put("archive_purge", {"enabled": True, "older_than_days": 90, "keep_failed": 7})
    assert (await authenticated_client.get("/api/settings/archive_purge")).status_code == 200
    r = await authenticated_client.put("/api/settings/archive_purge", json={"keep_failed": True})
    assert r.status_code == 200 and r.json()["keep_failed"] is True
    with sync_session() as s:
        assert store.get_value_sync(s, "archive_purge")["keep_failed"] is True


def test_deletion_refuses_until_the_keep_flags_are_repaired():
    from app.tasks import archive

    put("archive_purge", {"enabled": True, "older_than_days": 90, "keep_with_verdict": "x"})
    with pytest.raises(sc.InvalidSettings):
        archive.purge()


@pytest.mark.parametrize(
    ("job", "row"),
    [
        ("trash_purge", ("app", {"trash_retention_days": None})),
        ("sensors_prune", ("app", {"sensor_history_days": None})),
        ("archive_purge", ("archive_purge", {"enabled": True, "older_than_days": None})),
    ],
)
def test_null_retention_never_deletes_on_the_default(job, row):
    put(*row)
    with sync_session() as s, pytest.raises(sc.InvalidSettings):
        sc.require(s, S, job)
