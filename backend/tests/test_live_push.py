"""Push-driven live state: write on arrival, no polling on the state/command path."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import redis as redis_lib

from app.printers import bambu
from app.printers.bambu import ECHO_HOLD_MAX_S, ECHO_HOLD_S, BambuLanAdapter, apply_control_holds
from app.printers.base import cmd_reply_channel, state_key
from tests.cassettes import bambu_snapshots as cass
from tests.test_bambu_adapter import CONN, StubPrinter
from tests.test_printerd import worker  # noqa: F401  (fixture)

APP = Path(__file__).resolve().parents[1] / "app"


# -- arrival -> Redis write ------------------------------------------------------


def test_report_arrival_writes_redis_without_waiting_for_a_poll(worker):  # noqa: F811
    w, adapter, pid, client = worker
    adapter.request_full_status = lambda: w.handle_report(cass.SNAPSHOT_PRINTING)
    w.start_push()
    try:
        t0 = time.monotonic()
        adapter._signal_push()  # what the MQTT callback does on a report
        while not client.get(state_key(pid)) and time.monotonic() - t0 < 2:
            time.sleep(0.005)
        elapsed = time.monotonic() - t0
        assert json.loads(client.get(state_key(pid)))["gcode_state"] == "RUNNING"
        assert elapsed < 0.2
    finally:
        w.stop_push()


def test_burst_of_reports_coalesces(worker):  # noqa: F811
    w, adapter, _pid, _client = worker
    calls = []
    adapter.request_full_status = lambda: calls.append(1)
    w.start_push()
    try:
        for _ in range(50):
            adapter._signal_push()
        time.sleep(0.35)
        assert 1 <= len(calls) <= 4
    finally:
        w.stop_push()


def test_tap_message_and_link_down_signal_push(monkeypatch):
    stub = StubPrinter()
    monkeypatch.setattr(bambu, "_build_printer", lambda conn: stub)
    a = BambuLanAdapter(CONN)
    hits: list[int] = []
    a.set_push_signal(lambda: hits.append(1))
    msg = SimpleNamespace(topic="t", payload=json.dumps({"print": {"gcode_state": "RUNNING"}}))
    a._tap_message(None, None, None, msg)
    assert hits == [1]
    a._on_link_down(None, None, None, None, None, None)
    assert hits == [1, 1]


def test_changed_state_notifies_publisher_once(worker):  # noqa: F811
    from app.services.events import CHANNEL

    w, _adapter, pid, client = worker
    ps = client.pubsub()
    ps.subscribe(CHANNEL)
    while ps.get_message(timeout=0.1):
        pass
    for snap in (cass.SNAPSHOT_IDLE, cass.SNAPSHOT_IDLE, cass.SNAPSHOT_PRINTING):
        w.handle_report(snap)
    got = []
    while (m := ps.get_message(ignore_subscribe_messages=True, timeout=0.3)) is not None:
        if m["type"] == "message":
            got.append(json.loads(m["data"])["type"])
    assert got.count("printer.state_changed") == 2  # IDLE once (repeat is a no-op), then RUNNING


# -- command result over pubsub --------------------------------------------------


def test_command_result_published_on_reply_channel(worker):  # noqa: F811
    w, _adapter, pid, client = worker
    ps = client.pubsub()
    ps.subscribe(cmd_reply_channel(pid, "rid-1"))
    ps.get_message(timeout=1)
    w.handle_command("set_light", {"on": True}, "rid-1")
    msg = None
    end = time.monotonic() + 3
    while msg is None and time.monotonic() < end:
        msg = ps.get_message(ignore_subscribe_messages=True, timeout=0.2)
    assert msg is not None and json.loads(msg["data"])["ok"] is True


# -- echo hold on every control setpoint ----------------------------------------


class _LightStub(StubPrinter):
    def __init__(self):
        super().__init__()
        self.light = "off"

    def get_light_state(self):
        return self.light

    def turn_light_on(self):
        return True

    def turn_light_off(self):
        return True


def _light_adapter(monkeypatch):
    stub = _LightStub()
    monkeypatch.setattr(bambu, "_build_printer", lambda conn: stub)
    return BambuLanAdapter(CONN), stub


def test_stale_off_report_after_light_on_keeps_it_on(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    stub.light = "off"  # stale report still carrying the old value
    assert a._snapshot()["light_on"] is True


def test_match_then_stale_then_real_keeps_commanded_value(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    for reported in ("on", "off"):  # matching, stale: inside the min, still masked
        stub.light = reported
        assert a._snapshot()["light_on"] is True
        assert ("ctl", "light_on") in a._opt_holds  # a match inside the min keeps the hold
    val, at = a._opt_holds[("ctl", "light_on")]
    a._opt_holds[("ctl", "light_on")] = (val, at - ECHO_HOLD_S - 0.1)
    stub.light = "off"
    assert a._snapshot()["light_on"] is True  # past the min, no match: still held
    stub.light = "on"
    assert a._snapshot()["light_on"] is True
    assert ("ctl", "light_on") not in a._opt_holds  # real report after the min releases


def test_hold_expires_and_real_value_wins(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    val, at = a._opt_holds[("ctl", "light_on")]
    a._opt_holds[("ctl", "light_on")] = (val, at - ECHO_HOLD_MAX_S - 1)
    stub.light = "off"
    assert a._snapshot()["light_on"] is False


def test_apply_control_holds_covers_speed_fans_targets():
    now = time.monotonic()
    holds = {
        ("ctl", "speed_level"): (4, now),
        ("ctl", "fan_part_pct"): (100, now),
        ("ctl", "bed_target"): (60.0, now),
    }
    snap = {"speed_level": 2, "fan_part_pct": 40, "bed_target": 0.0}
    out = apply_control_holds(snap, holds, now)
    assert out == {"speed_level": 4, "fan_part_pct": 100, "bed_target": 60.0}
    out = apply_control_holds(
        {"speed_level": 4, "fan_part_pct": 97, "bed_target": 60.0}, holds, now
    )
    assert out["fan_part_pct"] == 97  # a matching reading is kept inside the min
    assert len(holds) == 3
    out = apply_control_holds({"speed_level": 2, "fan_part_pct": 40, "bed_target": 0.0}, holds, now)
    assert out == {"speed_level": 4, "fan_part_pct": 100, "bed_target": 60.0}  # stale still masked
    out = apply_control_holds({"speed_level": 2}, holds, now + ECHO_HOLD_MAX_S + 1)
    assert holds == {} and out["speed_level"] == 2  # expiry reverts to the real value


# -- stop_printer / lease / keyspace events -----------------------------------------


def test_stop_printer_drops_state_and_notifies(worker):  # noqa: F811
    from app.config import get_settings
    from app.printerd import PrinterDaemon
    from app.services.events import CHANNEL

    w, _adapter, pid, client = worker
    w.handle_report(cass.SNAPSHOT_IDLE)
    daemon = PrinterDaemon(get_settings())
    daemon._workers[pid] = w
    ps = client.pubsub()
    ps.subscribe(CHANNEL)
    ps.get_message(timeout=1)
    daemon.stop_printer(pid)
    assert client.get(state_key(pid)) is None
    seen = []
    while (m := ps.get_message(ignore_subscribe_messages=True, timeout=0.5)) is not None:
        seen.append(json.loads(m["data"])["type"])
    assert "printer.state_changed" in seen


def test_housekeeping_renews_the_state_lease(worker, monkeypatch):  # noqa: F811
    from app import printerd as printerd_module
    from app.config import get_settings
    from app.printerd import PrinterDaemon

    w, _adapter, pid, client = worker
    client.set(state_key(pid), "{}", ex=5)
    monkeypatch.setattr(printerd_module, "_HOUSEKEEPING_S", 0.05)
    daemon = PrinterDaemon(get_settings())
    monkeypatch.setattr(daemon, "reconcile", lambda: None)
    daemon._workers[pid] = w
    t = threading.Thread(target=daemon.run, daemon=True)
    t.start()
    try:
        end = time.monotonic() + 3
        while client.ttl(state_key(pid)) <= 5 and time.monotonic() < end:
            time.sleep(0.02)
        assert client.ttl(state_key(pid)) > 5
    finally:
        daemon._workers.pop(pid, None)
        daemon.stop()
        t.join(timeout=3)


def test_expiry_events_enabled_and_refusal_is_logged(worker, caplog):  # noqa: F811
    import logging

    from app.config import get_settings
    from app.printerd import PrinterDaemon

    _w, _a, _pid, client = worker
    daemon = PrinterDaemon(get_settings())
    daemon._enable_expiry_events()
    flags = client.config_get("notify-keyspace-events")["notify-keyspace-events"]
    assert "E" in flags and ("x" in flags or "A" in flags)

    class _Refuse:
        def config_get(self, *_):
            raise redis_lib.ResponseError("CONFIG disabled")

    daemon.redis = _Refuse()
    with caplog.at_level(logging.WARNING, logger="printerd"):
        daemon._enable_expiry_events()
    assert "cannot enable redis expiry notifications" in caplog.text


# -- hold deadline -----------------------------------------------------------------


def test_hold_deadline_reverts_a_silent_rejection_and_match_keeps_it_to_expiry(monkeypatch):
    monkeypatch.setattr(bambu, "ECHO_HOLD_S", 0.1)
    monkeypatch.setattr(bambu, "ECHO_HOLD_MAX_S", 0.3)
    a, stub = _light_adapter(monkeypatch)
    hits: list[int] = []
    a.set_push_signal(lambda: hits.append(1))
    a.set_light(True)
    n = len(hits)
    time.sleep(0.4)  # printer stays silent: the deadline itself wakes printerd
    assert len(hits) > n
    assert a._snapshot()["light_on"] is False  # expired: real value wins
    assert a._hold_timers == {}
    stub.light = "on"
    a.set_light(True)
    stub.light = "on"
    a._snapshot()  # a matching report inside the min keeps the hold ...
    assert ("ctl", "light_on") in a._opt_holds and "light_on" in a._hold_timers
    time.sleep(0.4)  # ... the timer wakes at the min; the matched hold releases on that push
    a._snapshot()
    assert a._opt_holds == {} and a._hold_timers == {}


def test_timer_releases_matched_hold_at_min_without_new_report(monkeypatch):
    monkeypatch.setattr(bambu, "ECHO_HOLD_S", 0.1)
    monkeypatch.setattr(bambu, "ECHO_HOLD_MAX_S", 5.0)
    a, stub = _light_adapter(monkeypatch)
    snaps: list[dict] = []
    a.set_push_signal(lambda: snaps.append(a._snapshot()))
    a.set_light(True)
    stub.light = "on"  # matched; no further report arrives
    time.sleep(0.4)
    assert ("ctl", "light_on") not in a._opt_holds
    assert snaps[-1]["light_on"] is True


def test_fan_ramp_masks_until_matching_report_after_min():
    now = time.monotonic()
    holds = {("ctl", "fan_part_pct"): (100, now)}
    for ramp in (0, 27, 80, 93, 100):  # 100 is a match but inside the min
        out = apply_control_holds({"fan_part_pct": ramp}, holds, now + 1)
        assert out["fan_part_pct"] == 100 and holds
    out = apply_control_holds({"fan_part_pct": 93}, holds, now + ECHO_HOLD_S + 0.1)
    assert out["fan_part_pct"] == 100 and holds  # past the min, 93 not within tolerance
    out = apply_control_holds({"fan_part_pct": 100}, holds, now + ECHO_HOLD_S + 0.2)
    assert out["fan_part_pct"] == 100 and not holds


def test_fan_gear_quantised_match_and_no_match_max_release():
    now = time.monotonic()
    holds = {("ctl", "fan_part_pct"): (50, now)}
    out = apply_control_holds({"fan_part_pct": 53}, holds, now + ECHO_HOLD_S + 0.1)
    assert out["fan_part_pct"] == 53 and not holds  # gear 8 = 53%
    holds = {("ctl", "fan_part_pct"): (50, now)}
    out = apply_control_holds({"fan_part_pct": 0}, holds, now + ECHO_HOLD_MAX_S - 0.1)
    assert out["fan_part_pct"] == 50 and holds
    out = apply_control_holds({"fan_part_pct": 0}, holds, now + ECHO_HOLD_MAX_S + 0.1)
    assert out["fan_part_pct"] == 0 and not holds


# -- no polling guard -------------------------------------------------------------


def test_no_polling_constructs_on_the_state_command_path():
    files = [
        APP / "printerd.py",
        APP / "services/printer_stream.py",
        APP / "services/status_publisher.py",
        APP / "api/events.py",
        APP / "api/printer_control.py",
    ]
    banned = re.compile(r"_POLL_INTERVAL_S|\bTICK_S\b|\b_POLL_S\b|asyncio\.sleep|\btime\.sleep")
    for f in files:
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            assert not banned.search(line), f"{f.name}:{n} reintroduces polling: {line.strip()}"
    # the run loop no longer asks adapters for a status on a timer
    run = (APP / "printerd.py").read_text().split("def run(self)")[1].split("def stop(self)")[0]
    assert "request_full_status" not in run


# -- sticky fan setpoint -----------------------------------------------------------


def _fan_adapter(monkeypatch, pct):
    class _FanStub(StubPrinter):
        fan = 0

        def set_part_fan_speed(self, raw):
            return True

        set_aux_fan_speed = set_chamber_fan_speed = set_part_fan_speed

    stub = _FanStub()
    monkeypatch.setattr(bambu, "_build_printer", lambda conn: stub)
    a = BambuLanAdapter(CONN)
    a.set_fan("part", pct)
    del a._opt_holds[("ctl", "fan_part_pct")]  # hold already released
    return a


def test_sticky_fan_setpoint_hides_gear_jitter(monkeypatch):
    a = _fan_adapter(monkeypatch, 60)
    for reported in (60, 53, 60, 53):  # gears 9/8/9/8
        snap = {"fan_part_pct": reported}
        assert a._apply_sticky(snap)["fan_part_pct"] == 60


def test_sticky_fan_setpoint_dropped_on_external_change(monkeypatch):
    a = _fan_adapter(monkeypatch, 60)
    assert a._apply_sticky({"fan_part_pct": 20})["fan_part_pct"] == 20
    assert "fan_part_pct" not in a._fan_set
    assert a._apply_sticky({"fan_part_pct": 53})["fan_part_pct"] == 53  # no longer sticky
