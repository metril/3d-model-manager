"""Push-driven live state: write on arrival, no polling on the state/command path."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

from app.printers import bambu
from app.printers.bambu import ECHO_HOLD_S, BambuLanAdapter, apply_control_holds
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


def test_matching_report_clears_hold(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    stub.light = "on"
    assert a._snapshot()["light_on"] is True
    assert ("ctl", "light_on") not in a._opt_holds
    stub.light = "off"  # a genuine later change is no longer masked
    assert a._snapshot()["light_on"] is False


def test_hold_expires_and_real_value_wins(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    val, at = a._opt_holds[("ctl", "light_on")]
    a._opt_holds[("ctl", "light_on")] = (val, at - ECHO_HOLD_S - 1)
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
    assert holds == {} and out["fan_part_pct"] == 97  # reported values win once matched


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
