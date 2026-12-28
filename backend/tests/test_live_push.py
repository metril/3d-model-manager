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
from app.printers.bambu import BambuLanAdapter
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
        # Nothing polls here, so only the signal can cause the write. How fast it
        # comes depends on how busy the machine is.
        deadline = time.monotonic() + 10
        adapter._signal_push()  # what the MQTT callback does on a report
        while not client.get(state_key(pid)) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert json.loads(client.get(state_key(pid)))["gcode_state"] == "RUNNING"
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
            event = json.loads(m["data"])
            # An earlier test's threads may still publish for their own printer.
            if event.get("printer_id") == pid:
                got.append(event["type"])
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


def _push(a, **print_fields):
    """Deliver one push_status through the real tap."""
    msg = SimpleNamespace(topic="device/x/report", payload=json.dumps({"print": print_fields}))
    a._tap_message(None, None, None, msg)


def _light_rep(mode):
    return [{"node": "chamber_light", "mode": mode}]


def test_light_prod_sequence_never_shows_stale_releases_at_report_3(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    assert a._snapshot()["light_on"] is True
    for n, mode in enumerate(("on", "off", "on"), start=1):  # match, stale, real
        stub.light = mode
        _push(a, lights_report=_light_rep(mode))
        if n < 3:
            assert "light_on" in a._ctl and a._snapshot()["light_on"] is True
    assert "light_on" not in a._ctl
    assert a._snapshot()["light_on"] is True  # real value, now matching


def test_rejected_command_reverts_after_five_reports(monkeypatch):
    a, stub = _light_adapter(monkeypatch)
    a.set_light(True)
    stub.light = "off"
    for _ in range(bambu.HOLD_REPORTS - 1):
        _push(a, lights_report=_light_rep("off"))
        assert a._snapshot()["light_on"] is True
    _push(a, lights_report=_light_rep("off"))
    assert a._snapshot()["light_on"] is False


def test_reports_without_the_field_do_not_age_the_hold(monkeypatch):
    a, _ = _light_adapter(monkeypatch)
    a.set_light(True)
    for _ in range(10):
        _push(a, mc_percent=5)
    assert a._ctl["light_on"][1] == bambu.HOLD_REPORTS


def test_non_fan_match_is_exact_and_needs_two_reports(monkeypatch):
    a, _ = _light_adapter(monkeypatch)
    a._hold("bed_target", 60.0)
    _push(a, bed_target_temper=60.0)  # match at report 1: too early
    assert "bed_target" in a._ctl
    _push(a, bed_target_temper=59.0)  # near is not a match
    assert "bed_target" in a._ctl
    _push(a, bed_target_temper=60.0)
    assert "bed_target" not in a._ctl


def _fan_adapter(monkeypatch, pct):
    class _FanStub(StubPrinter):
        def set_part_fan_speed(self, raw):
            return True

        set_aux_fan_speed = set_chamber_fan_speed = set_part_fan_speed

        def __init__(self):
            super().__init__()
            self.dump = {}

        def mqtt_dump(self):
            return self.dump

    stub = _FanStub()
    monkeypatch.setattr(bambu, "_build_printer", lambda conn: stub)
    a = BambuLanAdapter(CONN)
    a.set_fan("part", pct)
    return a


def test_fan_off_prod_sequence_shows_zero_throughout(monkeypatch):
    a = _fan_adapter(monkeypatch, 0)
    for gear in (14, 7, 0):  # 93%, 47%, 0
        snap = {"fan_part_pct": round(gear * 100 / 15)}
        _push(a, cooling_fan_speed=str(gear))
        assert a._apply_ctl(snap)["fan_part_pct"] == 0


def test_fan_60_jitter_is_steady_after_release(monkeypatch):
    a = _fan_adapter(monkeypatch, 60)
    for gear in (9, 8, 9):
        _push(a, cooling_fan_speed=str(gear))
    assert "fan_part_pct" not in a._ctl  # released on the match at report 3
    for gear in (9, 8, 9, 8):
        assert a._apply_ctl({"fan_part_pct": round(gear * 100 / 15)})["fan_part_pct"] == 60


def test_fan_external_change_beyond_one_gear_shows_real_value(monkeypatch):
    a = _fan_adapter(monkeypatch, 60)
    for gear in (9, 9):
        _push(a, cooling_fan_speed=str(gear))
    assert a._apply_ctl({"fan_part_pct": 20})["fan_part_pct"] == 20  # 3 gears
    assert "fan_part_pct" not in a._fan_set
    assert a._apply_ctl({"fan_part_pct": 53})["fan_part_pct"] == 53


def test_disconnect_clears_holds_and_sticky(monkeypatch):
    a = _fan_adapter(monkeypatch, 60)
    a._on_link_down()
    assert a._ctl == {} and a._fan_set == {}


def test_actual_fan_fields_are_always_raw(monkeypatch):
    a = _fan_adapter(monkeypatch, 100)
    a._hold("fan_aux_pct", 100)
    a._printer.dump = {
        "print": {"cooling_fan_speed": "7", "big_fan1_speed": "3", "big_fan2_speed": "0"}
    }
    monkeypatch.setattr(a, "_link_ready", lambda p: True)
    snap = a._snapshot()
    assert snap["fan_part_pct"] == 100 and snap["fan_aux_pct"] == 100  # held
    assert (snap["fan_part_actual_pct"], snap["fan_aux_actual_pct"]) == (47, 20)
    assert snap["fan_chamber_actual_pct"] == 0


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


def test_a_skip_list_is_handed_over_only_with_the_message_that_carried_it(monkeypatch):
    stub = StubPrinter()
    monkeypatch.setattr(bambu, "_build_printer", lambda conn: stub)
    a = BambuLanAdapter(CONN)
    got: list[dict] = []
    a.set_report_handler(got.append)
    monkeypatch.setattr(a, "_snapshot", lambda: {"connected": True})

    def push(**fields) -> None:
        body = {"print": {"command": "push_status", **fields}}
        a._tap_message(None, None, None, SimpleNamespace(topic="t", payload=json.dumps(body)))
        a.request_full_status()

    push(gcode_state="RUNNING", s_obj=[])  # as in the recorded full statuses
    push(mc_percent=50)
    push(s_obj=[458, 480])
    assert [r.get("s_obj") for r in got] == [[], None, [458, 480]]
