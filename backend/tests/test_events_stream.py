"""``GET /api/events`` with API keys + ``printer.status`` / ``printer.delta``."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import redis as redis_lib

from app.printers.base import state_key
from app.schemas.printers import AmsTrayOut, HmsEntryOut, PrinterStatusOut
from app.services import printer_stream
from app.services.events import CHANNEL
from app.services.printer_status import normalize_status
from tests.test_events_sse import live_client  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")

CREATE = {
    "name": "A1 mini",
    "model": "A1 mini",
    "host": "192.168.1.50",
    "serial": "0309ABC",
    "access_code": "12345678",
}


# -- unit ---------------------------------------------------------------------


def test_normalize_sorts_and_rounds():
    out = PrinterStatusOut(
        online=True,
        nozzle_temper=200.04,
        bed_temper=59.96,
        mc_remaining_time=12,
        wifi_signal="-52dBm",
        trays=[
            AmsTrayOut(slot=5, ams_unit=1),
            AmsTrayOut(slot=1, ams_unit=0),
            AmsTrayOut(slot=0, ams_unit=0),
        ],
        hms=[HmsEntryOut(attr=2, code=1), HmsEntryOut(attr=1, code=9)],
    )
    normalize_status(out)
    assert out.wifi_signal == -52
    assert (out.nozzle_temper, out.bed_temper) == (200.0, 60.0)
    assert [t.slot for t in out.trays] == [0, 1, 5]
    assert [h.attr for h in out.hms] == [1, 2]
    assert PrinterStatusOut(online=True, wifi_signal=None).wifi_signal is None


def test_merge_patch_roundtrip():
    a = {"a": 1, "b": {"c": 2, "d": 3}, "l": [1, 2], "gone": 5}
    b = {"a": 1, "b": {"c": 9}, "l": [2], "new": {"x": 1}}
    patch = printer_stream.merge_patch_diff(a, b)
    assert patch == {"b": {"c": 9, "d": None}, "l": [2], "gone": None, "new": {"x": 1}}
    assert printer_stream.apply_merge_patch(a, patch) == b
    assert printer_stream.merge_patch_diff(b, b) == {}


def test_comparable_drops_volatile_and_nulls():
    assert printer_stream.comparable(
        {"last_report_at": "t", "x": None, "y": {"z": None, "w": 1}}
    ) == {"y": {"w": 1}}


# -- SSE ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fast(monkeypatch, redis_url):
    from app.api import events

    async def _hb(_db):
        return 0.2

    monkeypatch.setattr(events, "_heartbeat_s", _hb)
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


@pytest.fixture
def publisher(fast):
    """printerd's StatusPublisher, running against the test DB/Redis."""
    from app.config import get_settings
    from app.services.status_publisher import StatusPublisher

    pub = StatusPublisher(get_settings())
    pub.start()
    yield pub
    pub.stop()


async def _settle(rds, pid, pred=lambda doc: True, timeout=10.0):
    """Wait until the publisher stored a status doc satisfying ``pred``."""
    from app.printers.base import status_doc_key

    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        raw = rds.get(status_doc_key(pid))
        if raw and pred(json.loads(raw)):
            return json.loads(raw)
        await asyncio.sleep(0.02)
    raise AssertionError("status doc never settled")


async def _push_state(rds, pid, pred=lambda doc: True, **state):
    """What printerd does on a report: write state, wake the publisher."""
    from app.services import printer_events

    _set(rds, pid, **state)
    printer_events.notify(rds, pid)
    return await _settle(rds, pid, pred)


async def _mk_printer(client, serial: str) -> int:
    r = await client.post("/api/printers", json={**CREATE, "serial": serial, "name": serial})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _mint(client, **body) -> str:
    body.setdefault("label", "k")
    body.setdefault("scopes", ["read"])
    r = await client.post("/api/settings/api-keys", json=body)
    assert r.status_code == 201, r.text
    return r.json()["key"]


async def _events(client, headers=None, params=None, *, until, timeout=10):
    """Collect (events, ping_count) until ``until(events)``."""
    evs: list[dict] = []
    pings = 0

    async def run():
        nonlocal pings
        async with client.stream("GET", "/api/events", headers=headers, params=params) as r:
            assert r.status_code == 200, r.status_code
            async for line in r.aiter_lines():
                if line.startswith(":"):
                    pings += 1
                elif line.startswith("data:"):
                    evs.append(json.loads(line[5:]))
                if until(evs, pings):
                    return

    await asyncio.wait_for(run(), timeout)
    return evs, pings


async def _wait_subscriber(rds, timeout: float = 10.0) -> None:
    """Block until the SSE handler has subscribed to the events channel, so a
    publish isn't lost under CPU contention (a fixed sleep raced)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if rds.pubsub_numsub(CHANNEL)[0][1] > 0:
            await asyncio.sleep(0.1)
            return
        await asyncio.sleep(0.05)


def _set(rds, pid, **state):
    rds.set(state_key(pid), json.dumps(state))


async def test_bad_key_401_and_session_still_works(live_client):  # noqa: F811
    bare = httpx.AsyncClient(base_url=str(live_client.base_url))
    async with bare:
        r = await bare.get("/api/events", headers={"X-API-Key": "tdmm_nope"})
        assert r.status_code == 401
        r = await bare.get("/api/events")
        assert r.status_code == 401
    await _mk_printer(live_client, "SERS1XYZ")
    await _events(live_client, until=lambda e, p: p >= 1)  # session, no printer.*


async def test_write_only_scope_forbidden(live_client):  # noqa: F811
    key = await _mint(live_client, scopes=["queue"])
    r = await live_client.get("/api/events", headers={"X-API-Key": key})
    assert r.status_code == 403


async def test_initial_status_allowlist_and_printer_ids(live_client, fast, publisher):  # noqa: F811
    p1 = await _mk_printer(live_client, "SERA1XYZ")
    p2 = await _mk_printer(live_client, "SERA2XYZ")
    p3 = await _mk_printer(live_client, "SERA3XYZ")
    for p in (p1, p2, p3):
        await _push_state(fast, p, gcode_state="IDLE", nozzle_temper=21.0, wifi_signal="-52dBm")
    key = await _mint(live_client, printer_ids=[p1, p2])
    h = {"X-API-Key": key}
    evs, _ = await _events(live_client, h, until=lambda e, p: len(e) >= 2)
    assert {e["printer_id"] for e in evs} == {p1, p2}
    assert all(e["type"] == "printer.status" for e in evs)
    assert evs[0]["status"]["wifi_signal"] == -52 and evs[0]["status"]["online"] is True
    # printer_ids narrows; ids outside the allowlist are ignored
    evs, _ = await _events(
        live_client, h, {"printer_ids": f"{p2},{p3}"}, until=lambda e, p: len(e) >= 1 and p >= 1
    )
    assert [e["printer_id"] for e in evs] == [p2]
    # bearer works too
    evs, _ = await _events(
        live_client, {"Authorization": f"Bearer {key}"}, until=lambda e, p: len(e) >= 2
    )
    assert len(evs) == 2


async def test_session_gets_printer_events_only_when_asked(live_client, fast, publisher):  # noqa: F811
    p1 = await _mk_printer(live_client, "SERB1XYZ")
    await _push_state(fast, p1, gcode_state="IDLE")
    evs, _ = await _events(
        live_client, params={"printer_ids": str(p1)}, until=lambda e, p: len(e) >= 1
    )
    assert evs[0]["type"] == "printer.status"


async def test_delta_only_on_real_change(live_client, fast, publisher):  # noqa: F811
    pid = await _mk_printer(live_client, "SERD1XYZ")
    trays = [{"slot": 0, "ams_unit": 0}, {"slot": 1, "ams_unit": 0}]
    await _push_state(
        fast, pid, gcode_state="IDLE", nozzle_temper=200.0, trays=trays, last_report_at="t0"
    )
    key = await _mint(live_client)
    h = {"X-API-Key": key}

    async def mutate():
        await _wait_subscriber(fast)
        # volatile-only, jitter below 0.1, tray reorder: none may emit
        await _push_state(
            fast, pid, gcode_state="IDLE", nozzle_temper=200.02, trays=trays[::-1],
            last_report_at="t1",
        )  # fmt: skip
        await _push_state(
            fast, pid, lambda d: d["gcode_state"] == "RUNNING",
            gcode_state="RUNNING", nozzle_temper=200.02, trays=trays, last_report_at="t2",
        )  # fmt: skip

    task = asyncio.create_task(mutate())
    evs, _ = await _events(live_client, h, until=lambda e, p: len(e) >= 2)
    await task
    assert evs[0]["type"] == "printer.status"
    assert evs[1] == {
        "type": "printer.delta",
        "printer_id": pid,
        "patch": {"gcode_state": "RUNNING"},
    }


async def test_print_job_event_filtered_by_allowlist(live_client, fast, redis_url):  # noqa: F811
    p1 = await _mk_printer(live_client, "SERE1XYZ")
    p2 = await _mk_printer(live_client, "SERE2XYZ")
    key = await _mint(live_client, printer_ids=[p1])
    h = {"X-API-Key": key}

    async def publish():
        await _wait_subscriber(fast)
        for pid, jid in ((p2, 1), (p1, 2)):
            fast.publish(
                CHANNEL,
                json.dumps(
                    {
                        "type": "print_job.updated",
                        "print_job_id": jid,
                        "printer_id": pid,
                        "state": "printing",
                    }
                ),
            )
        fast.publish(CHANNEL, json.dumps({"type": "job.updated", "job_id": "x"}))

    task = asyncio.create_task(publish())
    evs, _ = await _events(
        live_client, h, until=lambda e, p: any(x["type"] == "print_job.updated" for x in e)
    )
    await task
    pj = [e for e in evs if e["type"] == "print_job.updated"]
    assert pj == [
        {"type": "print_job.updated", "print_job_id": 2, "printer_id": p1, "state": "printing"}
    ]
    assert all(e["type"] in ("printer.status", "print_job.updated") for e in evs)


async def test_ping_interval(live_client, fast):  # noqa: F811
    key = await _mint(live_client)
    _, pings = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: p >= 2)
    assert pings >= 2


async def test_session_with_printer_ids_drops_foreign_print_job(live_client, fast):  # noqa: F811
    p1 = await _mk_printer(live_client, "SERF1XYZ")
    p2 = await _mk_printer(live_client, "SERF2XYZ")

    async def publish():
        await _wait_subscriber(fast)
        for pid, jid in ((p2, 1), (p1, 2)):
            ev = {"type": "print_job.updated", "print_job_id": jid, "printer_id": pid, "state": "x"}
            fast.publish(CHANNEL, json.dumps(ev))

    task = asyncio.create_task(publish())
    evs, _ = await _events(
        live_client,
        params={"printer_ids": str(p1)},
        until=lambda e, p: any(x["type"] == "print_job.updated" for x in e),
    )
    await task
    assert [e["print_job_id"] for e in evs if e["type"] == "print_job.updated"] == [2]


async def test_revoked_key_ends_stream_and_ratelimit_headers(live_client, monkeypatch):  # noqa: F811
    from app.api import events

    monkeypatch.setattr(events, "RECHECK_S", 0.2)
    await _mk_printer(live_client, "SERR1XYZ")
    r = await live_client.post("/api/settings/api-keys", json={"label": "rv", "scopes": ["read"]})
    key, kid = r.json()["key"], r.json()["id"]
    async with live_client.stream("GET", "/api/events", headers={"X-API-Key": key}) as resp:
        assert resp.status_code == 200
        assert "x-ratelimit-limit" in resp.headers
        d = await live_client.delete(f"/api/settings/api-keys/{kid}")
        assert d.status_code in (200, 204), d.text

        async def drain():
            async for _ in resp.aiter_lines():
                pass

        await asyncio.wait_for(drain(), 10)  # stream ends on its own


async def test_delta_carries_camera_state_change(live_client, fast, publisher):  # noqa: F811
    from app.services import camera_state as cs

    pid = await _mk_printer(live_client, "SERCAM1X")
    await _push_state(fast, pid, gcode_state="IDLE", last_report_at="t0")
    key = await _mint(live_client)

    async def mutate():
        await _wait_subscriber(fast)
        cs.set_status(fast, pid, "connecting")  # notifies the publisher

    task = asyncio.create_task(mutate())
    evs, _ = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: len(e) >= 2)
    await task
    assert evs[0]["status"]["camera_state"] == "off"
    assert evs[1] == {
        "type": "printer.delta",
        "printer_id": pid,
        "patch": {"camera_state": "warming"},
    }


async def _mk_job(pid: int, state):
    from app.db import get_sessionmaker
    from app.models.printing import PrintJob

    async with get_sessionmaker()() as db:
        job = PrintJob(printer_id=pid, origin="external", subtask_name="j", state=state)
        db.add(job)
        await db.commit()
        return job.id


async def _commit_pause(job_id: int, state=None):
    from datetime import UTC, datetime

    from app.db import get_sessionmaker
    from app.models.printing import PrintJob

    async with get_sessionmaker()() as db:
        job = await db.get(PrintJob, job_id)
        job.paused_at = datetime.now(UTC)
        if state is not None:
            job.state = state
        await db.commit()


async def test_pause_delivers_gcode_state_and_paused_at_in_one_delta(
    live_client,  # noqa: F811
    fast,
    publisher,
):
    from app.models.printing import PrintJobState

    pid = await _mk_printer(live_client, "SERPAUS1")
    job_id = await _mk_job(pid, PrintJobState.PRINTING)
    await _push_state(fast, pid, gcode_state="RUNNING", last_report_at="t0")
    key = await _mint(live_client)

    async def pause():
        await _wait_subscriber(fast)
        # printerd order: DB transition first, then the state write.
        await _commit_pause(job_id, PrintJobState.PAUSED)
        await _push_state(fast, pid, lambda d: d["gcode_state"] == "PAUSE",
                          gcode_state="PAUSE", last_report_at="t1")  # fmt: skip

    task = asyncio.create_task(pause())
    evs, _ = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: len(e) >= 2)
    await task
    patch = evs[1]["patch"]
    assert evs[1]["type"] == "printer.delta"
    assert patch["gcode_state"] == "PAUSE" and patch["paused_at"] is not None


async def test_resume_with_stale_paused_row_hides_paused_at(live_client, fast, publisher):  # noqa: F811
    from app.models.printing import PrintJobState

    pid = await _mk_printer(live_client, "SERPAUS2")
    job_id = await _mk_job(pid, PrintJobState.PAUSED)
    await _commit_pause(job_id, PrintJobState.PAUSED)
    doc = await _push_state(fast, pid, gcode_state="RUNNING", last_report_at="t0")
    assert doc["paused_at"] is None
    doc = await _push_state(
        fast, pid, lambda d: d["gcode_state"] == "PAUSE", gcode_state="PAUSE", last_report_at="t1"
    )
    assert doc["paused_at"] is not None


async def test_two_clients_one_build_per_change(live_client, fast, publisher):  # noqa: F811
    pid = await _mk_printer(live_client, "SERONCE1")
    await _push_state(fast, pid, gcode_state="IDLE", last_report_at="t0")
    key = await _mint(live_client)
    h = {"X-API-Key": key}

    async def change():
        await _wait_subscriber(fast)
        await asyncio.sleep(0.3)  # let both clients subscribe
        before = publisher.builds
        await _push_state(fast, pid, lambda d: d["gcode_state"] == "RUNNING", gcode_state="RUNNING")
        assert publisher.builds - before == 1  # N clients, one DB build

    task = asyncio.create_task(change())
    r1, r2 = await asyncio.gather(
        _events(live_client, h, until=lambda e, p: len(e) >= 2),
        _events(live_client, h, until=lambda e, p: len(e) >= 2),
    )
    await task
    assert (
        r1[0][1]
        == r2[0][1]
        == {
            "type": "printer.delta",
            "printer_id": pid,
            "patch": {"gcode_state": "RUNNING"},
        }
    )


async def test_snapshot_served_from_redis_without_building(live_client, fast):  # noqa: F811
    """No publisher running: the stored doc is relayed as-is (no DB build)."""
    from app.printers.base import status_doc_key

    pid = await _mk_printer(live_client, "SERSNAP1")
    _set(fast, pid, gcode_state="IDLE", last_report_at="live-t")
    doc = PrinterStatusOut(online=True, gcode_state="IDLE", wifi_signal=-40).model_dump(mode="json")
    fast.set(status_doc_key(pid), json.dumps(doc))
    key = await _mint(live_client)
    evs, _ = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: len(e) >= 1)
    assert evs[0]["status"]["wifi_signal"] == -40
    assert evs[0]["status"]["last_report_at"] == "live-t"  # overlaid from live state
    from app.printers.bambu import ECHO_HOLD_S

    assert evs[0]["echo_hold_s"] == ECHO_HOLD_S


async def test_published_delta_forwarded_unchanged_and_state_changed_hidden(
    live_client,  # noqa: F811
    fast,
):
    pid = await _mk_printer(live_client, "SERFWD1X")
    key = await _mint(live_client)
    delta = {"type": "printer.delta", "printer_id": pid, "patch": {"gcode_state": "RUNNING"}}

    async def publish():
        await _wait_subscriber(fast)
        fast.publish(CHANNEL, json.dumps({"type": "printer.state_changed", "printer_id": pid}))
        fast.publish(CHANNEL, json.dumps(delta, separators=(",", ":")))

    task = asyncio.create_task(publish())
    evs, _ = await _events(
        live_client,
        {"X-API-Key": key},
        until=lambda e, p: any(x["type"] == "printer.delta" for x in e),
    )
    await task
    assert delta in evs
    assert all(e["type"] != "printer.state_changed" for e in evs)


async def test_session_without_printer_ids_gets_no_printer_events(live_client, fast):  # noqa: F811
    pid = await _mk_printer(live_client, "SERNOPR1")

    async def publish():
        await _wait_subscriber(fast)
        fast.publish(
            CHANNEL, json.dumps({"type": "printer.delta", "printer_id": pid, "patch": {"a": 1}})
        )

    task = asyncio.create_task(publish())
    evs, pings = await _events(live_client, until=lambda e, p: p >= 2)
    await task
    assert evs == []


async def test_snapshot_with_stored_doc_but_no_state_is_offline_not_bare(live_client, fast):  # noqa: F811
    from app.printers.base import status_doc_key

    pid = await _mk_printer(live_client, "SEROFF01")
    doc = PrinterStatusOut(online=True, gcode_state="RUNNING", mc_percent=42).model_dump(
        mode="json"
    )
    fast.set(status_doc_key(pid), json.dumps(doc))  # no state key: lease lapsed
    key = await _mint(live_client)
    evs, _ = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: len(e) >= 1)
    st = evs[0]["status"]
    assert st["online"] is False and st["mc_percent"] == 42 and st["gcode_state"] == "RUNNING"


async def test_first_build_publishes_full_status_not_silence(live_client, fast, publisher):  # noqa: F811
    from app.printers.bambu import ECHO_HOLD_S

    pid = await _mk_printer(live_client, "SERFIRST")
    key = await _mint(live_client)

    async def push():
        await _wait_subscriber(fast)
        await _push_state(fast, pid, gcode_state="IDLE", last_report_at="t0")

    task = asyncio.create_task(push())
    evs, _ = await _events(live_client, {"X-API-Key": key}, until=lambda e, p: len(e) >= 2)
    await task
    assert evs[0]["status"]["online"] is False  # bare snapshot, nothing built yet
    assert evs[1]["type"] == "printer.status" and evs[1]["status"]["gcode_state"] == "IDLE"
    assert evs[1]["echo_hold_s"] == ECHO_HOLD_S


async def test_publisher_retries_a_failed_build_once(live_client, fast, publisher, monkeypatch):  # noqa: F811
    from app.services import status_publisher as sp

    pid = await _mk_printer(live_client, "SERRETRY")
    monkeypatch.setattr(sp, "RESUBSCRIBE_BACKOFF_S", 0.1)
    real = sp.build_status
    calls = {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db blip")
        return await real(*a, **k)

    monkeypatch.setattr(sp, "build_status", flaky)
    await _push_state(fast, pid, lambda d: d["gcode_state"] == "IDLE", gcode_state="IDLE")
    assert calls["n"] >= 2


async def test_camera_expiry_pushes_without_any_event(live_client, fast, publisher):  # noqa: F811
    """Time-based change (status key lapsing) is a one-shot deadline, not a poll."""
    from app.services import camera_state as cs

    pid = await _mk_printer(live_client, "SERDEAD1")
    await _push_state(fast, pid, gcode_state="IDLE", last_report_at="t0")
    fast.set(cs.status_key(pid), "connecting", px=400)
    from app.services import printer_events

    printer_events.notify(fast, pid)
    await _settle(fast, pid, lambda d: d["camera_state"] == "warming")
    assert pid in publisher._timers
    await _settle(fast, pid, lambda d: d["camera_state"] == "off", timeout=5)  # no notify sent


async def test_offline_watcher_marks_doc_offline_and_publishes_delta(
    live_client,  # noqa: F811
    fast,
    redis_url,
):  # noqa: F811
    from app.printers.base import status_doc_key
    from app.services import offline_watcher
    from app.services.redis_pool import get_async_redis

    pid = await _mk_printer(live_client, "SEROFF02")
    doc = PrinterStatusOut(online=True, gcode_state="RUNNING").model_dump(mode="json")
    fast.set(status_doc_key(pid), json.dumps(doc))
    ps = fast.pubsub()
    ps.subscribe(CHANNEL)
    ps.get_message(timeout=1)
    r = get_async_redis(redis_url)
    try:
        assert await offline_watcher.mark_offline(r, pid) is True  # state key absent
    finally:
        await r.aclose()
    assert json.loads(fast.get(status_doc_key(pid)))["online"] is False
    msgs = []
    while (m := ps.get_message(ignore_subscribe_messages=True, timeout=0.5)) is not None:
        msgs.append(json.loads(m["data"]))
    assert {"type": "printer.delta", "printer_id": pid, "patch": {"online": False}} in msgs


async def test_reconnect_sends_one_status_per_printer_before_any_delta(live_client, fast):  # noqa: F811
    """HA has no /status fallback: every (re)connect gets exactly one
    ``printer.status`` (with echo_hold_s) per configured printer, first."""
    from app.printers.bambu import ECHO_HOLD_S
    from app.printers.base import status_doc_key

    live = await _mk_printer(live_client, "SERMIX01")  # doc + state key
    lapsed = await _mk_printer(live_client, "SERMIX02")  # doc, state key expired
    never = await _mk_printer(live_client, "SERMIX03")  # no doc, no state
    doc = PrinterStatusOut(online=True, gcode_state="IDLE").model_dump(mode="json")
    for p in (live, lapsed):
        fast.set(status_doc_key(p), json.dumps(doc))
    _set(fast, live, gcode_state="IDLE", last_report_at="t0")
    key = await _mint(live_client)

    async def publish_delta():  # a delta racing the snapshot must still come after it
        await _wait_subscriber(fast)
        fast.publish(
            CHANNEL,
            json.dumps({"type": "printer.delta", "printer_id": live, "patch": {"mc_percent": 1}}),
        )

    task = asyncio.create_task(publish_delta())
    for _ in range(2):  # two reconnects behave identically
        evs, _ = await _events(
            live_client,
            {"X-API-Key": key},
            until=lambda e, p: len([x for x in e if x["type"] == "printer.status"]) >= 3,
        )
        first3 = evs[:3]
        assert [e["type"] for e in first3] == ["printer.status"] * 3
        assert sorted(e["printer_id"] for e in first3) == sorted([live, lapsed, never])
        assert all(e["echo_hold_s"] == ECHO_HOLD_S for e in first3)
        by = {e["printer_id"]: e["status"] for e in first3}
        assert by[live]["online"] is True
        assert by[lapsed]["online"] is False and by[lapsed]["gcode_state"] == "IDLE"
        assert by[never]["online"] is False and by[never]["gcode_state"] is None
    await task
