"""Live status relay: real printer state in the proxy's push_status, stub only offline."""

from __future__ import annotations

import asyncio

import pytest

from app.virtual_printer import internal as vp_internal
from app.virtual_printer.filament import FilamentMirror, live_fields
from app.virtual_printer.mqtt import MqttBroker

STATE = {
    "connected": True,
    "gcode_state": "RUNNING",
    "mc_percent": 42,
    "mc_remaining_time": 17,
    "layer_num": 5,
    "total_layer_num": 90,
    "nozzle_temper": 215.5,
    "nozzle_target": 220.0,
    "bed_temper": 60.0,
    "bed_target": 60.0,
    "chamber_temper": 30.0,
    "fan_part_pct": 100,
    "fan_aux_pct": 0,
    "light_on": False,
    "speed_level": 3,
    "stage": "Printing",
    "subtask_name": "benchy",
    "trays": [],
}


def broker(mirror: FilamentMirror | None) -> MqttBroker:
    return MqttBroker(
        serial="S",
        model="N1",
        access_code="1",
        cert_path="",
        key_path="",
        bind="127.0.0.1",
        port=0,
        mirror=mirror,
        always_idle=True,
    )


def test_live_fields_mapped():
    f = live_fields(STATE)
    assert f["gcode_state"] == "RUNNING" and f["mc_percent"] == 42
    assert f["nozzle_temper"] == 215.5 and f["nozzle_target_temper"] == 220.0
    assert f["layer_num"] == 5 and f["total_layer_num"] == 90 and f["spd_lvl"] == 3
    assert f["cooling_fan_speed"] == "15" and f["big_fan1_speed"] == "0"
    assert f["lights_report"] == [{"node": "chamber_light", "mode": "off"}]
    assert f["subtask_name"] == "benchy"
    assert isinstance(f["stg_cur"], int)


def test_report_uses_live_state_and_falls_back_offline():
    m = FilamentMirror()
    b = broker(m)
    assert b.status_report()["print"]["nozzle_temper"] == 25.0  # nothing reported yet: stub
    m.update(STATE)
    p = b.status_report()["print"]
    assert p["gcode_state"] == "IDLE" and p["mc_percent"] == 42 and p["nozzle_temper"] == 215.5
    assert p["mc_print_stage"] == ""
    b.always_idle = False
    assert b.status_report()["print"]["gcode_state"] == "RUNNING"
    b.always_idle = True
    assert "ams" in p  # filament fields still merged
    m.update(None)  # printer offline: stub again, trays kept
    p = b.status_report()["print"]
    assert p["gcode_state"] == "IDLE" and p["nozzle_temper"] == 25.0


def test_disconnected_state_is_offline():
    assert live_fields({**STATE, "connected": False}) is None
    assert live_fields({**STATE, "gcode_state": None}) is None


def test_ack_stays_prepare_while_report_is_live():
    m = FilamentMirror()
    m.update(STATE)
    b = broker(m)
    b.set_state("PREPARE", "x.3mf")  # ignored for proxies: ack carries PREPARE itself
    assert b.status_report()["print"]["gcode_state"] == "IDLE"  # never blocks Send


@pytest.mark.asyncio
async def test_control_commands_are_logged_not_applied(caplog):
    b = broker(FilamentMirror())
    with caplog.at_level("INFO", logger="virtual_printer.mqtt"):
        b._log_ignored({"print": {"command": "stop"}, "system": {"command": "ledctrl"}})
    assert "ignored print command from slicer: stop" in caplog.text
    assert "ignored system command" in caplog.text


@pytest.mark.asyncio
async def test_live_push_is_debounced(monkeypatch):
    monkeypatch.setattr(vp_internal, "LIVE_DEBOUNCE_S", 0.05)
    pushes: list[int] = []

    class Svc:
        class mqtt:  # noqa: N801
            @staticmethod
            async def push_all():
                pushes.append(1)

    svc = vp_internal.InternalService.__new__(vp_internal.InternalService)
    svc.mirror = FilamentMirror()
    svc._live_task = None
    svc._counts = {"primary": 1}
    svc.services = [Svc()]
    await svc.refresh(STATE)  # first state changes the filament signature: immediate push
    base = len(pushes)
    for t in (210.0, 211.0, 212.0):
        await svc.refresh({**STATE, "nozzle_temper": t})
    assert len(pushes) == base
    await asyncio.sleep(0.2)
    assert len(pushes) == base + 1


def _pub(body: dict) -> bytes:
    import json

    t = b"device/S/request"
    return len(t).to_bytes(2, "big") + t + json.dumps(body).encode()


@pytest.mark.asyncio
async def test_filament_commands_use_the_hook_not_the_reject_log(caplog):
    got: list[dict] = []

    async def hook(p):
        got.append(p)

    b = MqttBroker(
        serial="S",
        model="N1",
        access_code="1",
        cert_path="",
        key_path="",
        bind="127.0.0.1",
        port=0,
        on_filament_command=hook,
    )
    cmd = {"command": "ams_filament_setting", "ams_id": 0}
    with caplog.at_level("INFO", logger="virtual_printer.mqtt"):
        await b._publish_in(None, 0, _pub({"print": cmd}))
    assert got == [cmd] and "ignored" not in caplog.text
    await broker(None)._publish_in(None, 0, _pub({"print": cmd}))  # default: no-op
