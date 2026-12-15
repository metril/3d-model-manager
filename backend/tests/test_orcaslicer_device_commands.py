"""OrcaSlicer Device-tab controls through the proxy: command mapping, guards, acks, gating."""

import asyncio
import json

import pytest

from app.models import PrintJob, PrintQueueEntry
from app.models.enums import PrintJobState
from app.printers import commands as cmds
from app.virtual_printer import device_commands as dc
from app.virtual_printer.filament import FilamentMirror
from app.virtual_printer.internal import InternalService, orca_job_running
from app.virtual_printer.mqtt import MqttBroker


class FakeRedis:
    """Records published commands; answers each with ``results[command]`` (default ok)."""

    def __init__(self, results=None):
        self.sent: list[dict] = []
        self.results = results or {}
        self._by_key: dict[str, str] = {}

    async def publish(self, _channel, payload):
        msg = json.loads(payload)
        self.sent.append(msg)
        res = self.results.get(msg["command"], {"ok": True})
        if res is not None:
            self._by_key[msg["request_id"]] = json.dumps(res)

    async def get(self, key):
        return self._by_key.get(key.rsplit(":", 1)[-1])

    async def aclose(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    f = FakeRedis()
    monkeypatch.setattr(dc, "get_async_redis", lambda *_a, **_k: f)
    monkeypatch.setattr(dc, "cmd_result_key", lambda _pid, rid: f"k:{rid}")
    monkeypatch.setattr(dc, "REPLY_TIMEOUT_S", 0.3)
    return f


def settings():
    return type("S", (), {"redis_url": "redis://x"})()


def gl(param, **kw):
    return {"command": "gcode_line", "sequence_id": "9", "param": param, **kw}


# command -> [(app command, validated args)]; every row goes through cmds.validate
MAPPING = [
    ("print", {"command": "pause"}, [("pause", {})]),
    ("print", {"command": "resume"}, [("resume", {})]),
    ("print", {"command": "stop", "job_id": "1"}, [("stop", {})]),
    ("print", {"command": "print_speed", "param": "3"}, [("set_speed", {"level": 3})]),
    ("print", {"command": "back_to_center"}, [("home", {})]),
    (
        "print",
        {"command": "set_bed_temp", "temp": 60},
        [("set_temperature", {"target": "bed", "value": 60})],
    ),
    (
        "print",
        {"command": "set_nozzle_temp", "extruder_index": 1, "target_temp": 210},
        [("set_temperature", {"target": "nozzle", "value": 210, "extruder_id": 1})],
    ),
    (
        "print",
        {"command": "set_ctt", "ctt_val": 40},
        [("set_temperature", {"target": "chamber", "value": 40})],
    ),
    (
        "print",
        {"command": "set_fan", "fan_index": 2, "speed": 50},
        [("set_fan", {"fan": "aux", "pct": 50})],
    ),
    ("print", {"command": "set_airduct", "modeId": 1}, [("set_airduct", {"mode": "heating"})]),
    (
        "print",
        {"command": "xyz_ctrl", "axis": "Z", "dir": -1, "mode": 1},
        [("jog", {"axis": "Z", "mm": -10.0})],
    ),
    ("print", {"command": "set_extrusion_length", "length": -10}, [("extrude", {"mm": -10.0})]),
    (
        "print",
        {"command": "select_extruder", "extruder_index": 1},
        [("select_extruder", {"extruder_id": 1})],
    ),
    (
        "print",
        {"command": "ams_change_filament", "ams_id": 0, "target": 2, "slot_id": 2},
        [("load_filament", {"tray": 2})],
    ),
    (
        "print",
        {"command": "ams_change_filament", "ams_id": 0, "target": 255, "slot_id": 255},
        [("unload_filament", {})],
    ),
    (
        "print",
        {"command": "calibration", "option": 0b1110},
        [("calibrate", {"bed_leveling": True, "vibration": True, "motor_noise": True})],
    ),
    (
        "print",
        {"command": "print_option", "auto_recovery": True},
        [("set_print_option", {"option": "auto_recovery", "value": True})],
    ),
    (
        "print",
        {"command": "skip_objects", "obj_list": [3, 1]},
        [("skip_objects", {"object_ids": [1, 3]})],
    ),
    (
        "system",
        {"command": "ledctrl", "led_node": "chamber_light", "led_mode": "on"},
        [("set_light", {"on": True})],
    ),
    ("system", {"command": "ledctrl", "led_node": "chamber_light2", "led_mode": "on"}, []),
    (
        "xcam",
        {
            "command": "xcam_control_set",
            "module_name": "spaghetti_detector",
            "control": True,
            "halt_print_sensitivity": "high",
        },
        [("set_xcam", {"module": "spaghetti_detector", "enable": True, "sensitivity": "high"})],
    ),
    # gcode_line (Orca's old protocol / jog sequences)
    ("print", gl("G28 \n"), [("home", {})]),
    ("print", gl("M140 S60\n"), [("set_temperature", {"target": "bed", "value": 60})]),
    ("print", gl("M104 S215\n"), [("set_temperature", {"target": "nozzle", "value": 215})]),
    ("print", gl("M106 P2 S255 \n"), [("set_fan", {"fan": "aux", "pct": 100})]),
    (
        "print",
        gl(
            "M211 S \nM211 X1 Y1 Z1\nM1002 push_ref_mode\nG91 \n"
            "G1 X10.0 F3000\nM1002 pop_ref_mode\nM211 R\n"
        ),
        [("jog", {"axis": "X", "mm": 10.0})],
    ),
    ("print", gl("M83 \nG0 E-10.0 F900\n"), [("extrude", {"mm": -10.0})]),
    ("print", gl("G90 \n"), []),
]


@pytest.mark.parametrize(("section", "body", "steps"), MAPPING)
def test_mapping_table(section, body, steps):
    got = dc.translate(section, body)
    assert [(c, cmds.validate(c, a)) for c, a in got] == steps


@pytest.mark.parametrize(
    ("section", "body"),
    [
        ("print", gl("M600\n")),  # raw gcode is never passed through
        ("print", gl("G1 X10 Y10\n")),
        ("print", {"command": "ams_control", "param": "resume"}),
        ("print", {"command": "extrusion_cali_sel"}),
        ("print", {"command": "calibration", "option": 1}),
        ("system", {"command": "ledctrl", "led_node": "chamber_light", "led_mode": "flashing"}),
        ("system", {"command": "get_access_code"}),
        ("camera", {"command": "ipcam_record_set", "control": "enable"}),
        ("print", {"command": "set_fan", "fan_index": 9, "speed": 5}),
    ],
)
def test_unsupported_commands_raise(section, body):
    with pytest.raises(dc.Unsupported):
        dc.translate(section, body)


def test_values_are_clamped_to_app_limits():
    assert dc.translate("print", {"command": "set_bed_temp", "temp": 999})[0][1]["value"] == 120
    assert dc.translate("print", gl("M104 S999"))[0][1]["value"] == 350
    assert (
        dc.translate("print", {"command": "set_nozzle_temp", "target_temp": -5})[0][1]["value"] == 0
    )
    assert (
        dc.translate("print", {"command": "set_fan", "fan_index": 1, "speed": 400})[0][1]["pct"]
        == 100
    )
    assert dc.translate("print", {"command": "print_speed", "param": "9"})[0][1]["level"] == 4
    assert dc.translate("print", gl("G1 E500"))[0][1]["mm"] == 100.0
    assert dc.translate("print", gl("M106 P1 S128"))[0][1]["pct"] == 50


async def test_success_ack_shape_and_published_commands(fake):
    ack = await dc.handle(settings(), 5, "print", gl("G91 \nG1 Y1.0 F3000\n"))
    assert ack == {
        "print": {
            "command": "gcode_line",
            "param": "G91 \nG1 Y1.0 F3000\n",
            "sequence_id": "9",
            "result": "success",
            "reason": "success",
        }
    }
    assert [(m["command"], m["args"]) for m in fake.sent] == [("jog", {"axis": "Y", "mm": 1.0})]


async def test_refused_while_printing_reports_printerd_reason(fake):
    fake.results["home"] = {
        "ok": False,
        "code": "printing",
        "message": "home refused while printing",
    }
    ack = await dc.handle(settings(), 5, "print", {"command": "back_to_center", "sequence_id": "4"})
    assert ack["print"]["result"] == "fail" and "refused while printing" in ack["print"]["reason"]
    assert ack["print"]["sequence_id"] == "4"


async def test_multi_step_stops_at_first_failure(fake):
    fake.results["set_temperature"] = {"ok": False, "code": "invalid", "message": "nope"}
    ack = await dc.handle(settings(), 5, "print", gl("M140 S50\nM104 S200\n"))
    assert ack["print"]["result"] == "fail" and len(fake.sent) == 1


async def test_pause_resume_stop_use_job_control_commands(fake):
    for c in ("pause", "resume", "stop"):
        ack = await dc.handle(settings(), 5, "print", {"command": c, "sequence_id": "1"})
        assert ack["print"]["result"] == "success"
    assert [m["command"] for m in fake.sent] == ["pause", "resume", "stop"]


async def test_unsupported_and_timeout_get_failure_acks(fake):
    bad = await dc.handle(settings(), 5, "print", gl("M600"))
    assert bad["print"]["result"] == "fail" and not fake.sent
    fake.results["pause"] = None  # printerd never answers
    slow = await dc.handle(settings(), 5, "print", {"command": "pause"})
    assert slow["print"]["reason"] == "the printer did not answer"


# -- mqtt routing --------------------------------------------------------------
def _broker(**kw):
    return MqttBroker(
        serial="S", model="N2S", access_code="1", cert_path="", key_path="", bind="", port=0, **kw
    )


async def _send(b, data):
    got = []

    async def pub(_w, _serial, payload):
        got.append(payload)

    b._publish = pub
    topic = b"device/S/request"
    await b._publish_in(None, 0, len(topic).to_bytes(2, "big") + topic + json.dumps(data).encode())
    await asyncio.gather(*b._print_tasks)
    return got


async def test_mqtt_routes_device_commands_to_hook():
    seen = []

    async def hook(section, body):
        seen.append((section, body["command"]))
        return dc.ack(section, body, True)

    b = _broker(on_device_command=hook)
    got = await _send(b, {"system": {"command": "ledctrl", "sequence_id": "3"}})
    assert seen == [("system", "ledctrl")] and got[0]["system"]["result"] == "success"


async def test_mqtt_without_hook_or_unhandled_gets_fail_ack():
    got = await _send(_broker(), {"print": {"command": "pause", "sequence_id": "8"}})
    assert got[0]["print"]["result"] == "fail" and got[0]["print"]["sequence_id"] == "8"

    async def none_hook(_s, _b):
        return None

    got = await _send(_broker(on_device_command=none_hook), {"xcam": {"command": "x"}})
    assert got[0]["xcam"]["result"] == "fail"


async def test_mqtt_ams_filament_setting_still_goes_to_filament_hook():
    calls = []

    async def fhook(pr):
        calls.append(pr["command"])
        return {"print": {"result": "success"}}

    async def dhook(*_):
        raise AssertionError("not a device command")

    b = _broker(on_filament_command=fhook, on_device_command=dhook)
    await _send(b, {"print": {"command": "ams_filament_setting"}})
    assert calls == ["ams_filament_setting"]


# -- gcode_state gating -------------------------------------------------------
STATE = {"connected": True, "gcode_state": "RUNNING", "nozzle_temper": 200, "trays": []}


def _report(orca_job):
    m = FilamentMirror()
    m.update(STATE)
    m.orca_job = orca_job
    b = _broker(mirror=m, always_idle=True)
    return b.status_report()["print"]["gcode_state"]


def test_gcode_state_idle_unless_the_running_job_came_from_orca():
    assert _report(False) == "IDLE"  # Send stays enabled for other prints
    assert _report(True) == "RUNNING"  # Pause/Stop enabled for an Orca print


@pytest.mark.usefixtures("data_dir")
def test_orca_job_running_needs_active_orca_sourced_job(seed):
    jid = seed.job()
    mid = seed.model("m")
    assert not orca_job_running(seed.printer_id)
    seed.s.add(PrintQueueEntry(model_id=mid, position=1, print_job_id=jid, source="orcaslicer"))
    seed.s.commit()
    assert not orca_job_running(seed.printer_id)  # job finished
    seed.s.get(PrintJob, jid).state = PrintJobState.PRINTING
    seed.s.commit()
    assert orca_job_running(seed.printer_id)
    assert not orca_job_running(seed.printer_id + 1)


async def test_internal_service_flags_orca_job(monkeypatch):
    svc = InternalService.__new__(InternalService)
    svc.spec = type("Sp", (), {"cfg": type("C", (), {"target_printer_id": 3})()})()
    svc.mirror = FilamentMirror()
    svc._orca_job_at = 0.0
    monkeypatch.setattr("app.virtual_printer.internal.orca_job_running", lambda pid: pid == 3)
    assert await svc._track_orca_job({"gcode_state": "RUNNING"}) is True
    assert svc.mirror.orca_job
    assert await svc._track_orca_job({"gcode_state": "RUNNING"}) is False  # throttled
    assert await svc._track_orca_job({"gcode_state": "IDLE"}) is True
    assert not svc.mirror.orca_job
