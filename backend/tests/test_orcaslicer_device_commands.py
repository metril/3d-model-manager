"""OrcaSlicer Device-tab controls through the proxy: command mapping, guards, acks, gating."""

import asyncio
import json

import pytest

from app.printers import commands as cmds
from app.virtual_printer import device_commands as dc
from app.virtual_printer import filament_commands as fc
from app.virtual_printer.filament import FilamentMirror
from app.virtual_printer.internal import InternalService
from app.virtual_printer.mqtt import MqttBroker


class FakePubSub:
    def __init__(self, r):
        self.r, self.q = r, asyncio.Queue()

    async def subscribe(self, channel):
        self.r.subs[channel] = self.q

    async def get_message(self, ignore_subscribe_messages=False, timeout=0):
        try:
            return {"data": await asyncio.wait_for(self.q.get(), timeout)}
        except TimeoutError:
            return None

    async def aclose(self):
        pass


class FakeRedis:
    """Records published commands; replies on the request's channel with ``results[command]``
    (default ok; None = printerd never answers)."""

    def __init__(self, results=None, receivers=1):
        self.sent: list[dict] = []
        self.results = results or {}
        self.receivers = receivers
        self.subs: dict[str, asyncio.Queue] = {}

    def pubsub(self):
        return FakePubSub(self)

    async def publish(self, _channel, payload):
        msg = json.loads(payload)
        self.sent.append(msg)
        res = self.results.get(msg["command"], {"ok": True})
        if res is not None:
            self.subs[f"reply:{msg['request_id']}"].put_nowait(json.dumps(res))
        return self.receivers

    async def aclose(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    f = FakeRedis()
    monkeypatch.setattr(dc, "get_async_redis", lambda *_a, **_k: f)
    monkeypatch.setattr(dc, "cmd_reply_channel", lambda _pid, rid: f"reply:{rid}")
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
    (
        "print",
        gl("M104 T1 S200\n"),
        [("set_temperature", {"target": "nozzle", "value": 200, "extruder_id": 1})],
    ),
    (
        "print",
        {"command": "ams_change_filament", "ams_id": 0, "target": 255},
        [("unload_filament", {})],
    ),
]


@pytest.mark.parametrize(("section", "body", "steps"), MAPPING)
def test_mapping_table(section, body, steps):
    got = dc.translate(section, body)
    assert [(c, cmds.validate(c, a)) for c, a in got] == steps


@pytest.mark.parametrize(
    ("section", "body"),
    [
        ("print", gl("M600\n")),
        ("print", gl("G1 X10\n")),  # absolute mode
        ("print", gl("G91\nG1 X5\nG90\nG1 X5\n")),
        ("print", gl("M82\nG91\nG1 E5\n")),  # absolute extrusion
        ("print", gl("G28 X\n")),
        ("print", gl("M104\n")),
        ("print", gl("M140 T1\n")),
        ("print", gl("M106 P2\n")),
        ("print", {"command": "print_option", "option": 3}),  # raw gcode is never passed through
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
    assert dc.translate("print", gl("M83\nG1 E500"))[0][1]["mm"] == 100.0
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


def test_gcode_mode_tracking():
    assert dc.translate("print", gl("G91\nG1 Z1\nG1 Z1\n"))[1] == ("jog", {"axis": "Z", "mm": 1.0})
    assert dc.translate("print", gl("G91\nG90\nG91\nG1 Z-1\n"))[0][1]["mm"] == -1.0


# -- mqtt routing --------------------------------------------------------------


async def test_printerd_not_running_is_a_failure(fake):
    fake.receivers = 0
    ack = await dc.handle(settings(), 5, "print", {"command": "pause"})
    assert ack["print"]["reason"] == "printerd is not running"


async def test_stop_bypasses_the_device_lock_and_pending_tasks_are_capped():
    gate = asyncio.Event()
    seen = []

    async def hook(section, body):
        seen.append(body["command"])
        if body["command"] == "gcode_line":
            await gate.wait()
        return dc.ack(section, body, True)

    b = _broker(on_device_command=hook)
    got = []

    async def pub(_w, _s, payload):
        got.append(payload)

    b._publish = pub
    for i in range(10):  # 8 accepted (blocked behind the lock), 2 rejected at once
        b._device(None, "S", {"print": {"command": "gcode_line", "sequence_id": str(i)}})
    b._device(None, "S", {"print": {"command": "stop", "sequence_id": "99"}})
    await asyncio.sleep(0.1)
    rejected = [g for g in got if g["print"]["reason"] == "too many pending commands"]
    assert len(rejected) == 2  # 8 slots; stop/pause/resume are never capped
    assert "stop" in seen
    gate.set()
    await asyncio.gather(*b._print_tasks)


async def test_stop_runs_while_a_jog_holds_the_lock():
    gate = asyncio.Event()

    async def hook(section, body):
        if body["command"] == "gcode_line":
            await gate.wait()
        return dc.ack(section, body, True)

    b = _broker(on_device_command=hook)
    got = []

    async def pub(_w, _s, payload):
        got.append(payload["print"]["command"])

    b._publish = pub
    b._device(None, "S", {"print": {"command": "gcode_line"}})
    b._device(None, "S", {"print": {"command": "stop"}})
    await asyncio.sleep(0.1)
    assert got == ["stop"]
    gate.set()
    await asyncio.gather(*b._print_tasks)
    assert got == ["stop", "gcode_line"]


# -- authz ----------------------------------------------------------------------
def _svc(monkeypatch, allowed, calls):
    svc = InternalService.__new__(InternalService)
    svc.spec = type("Sp", (), {"cfg": type("C", (), {"target_printer_id": 3})()})()
    svc._settings = settings()
    monkeypatch.setattr(svc, "_may_control", lambda pid: allowed)

    async def handle(*a):
        calls.append(a[1:])
        return {"print": {"result": "success"}}

    monkeypatch.setattr("app.virtual_printer.internal.device_commands.handle", handle)
    monkeypatch.setattr("app.virtual_printer.internal.filament_commands.handle", handle)
    return svc


async def test_denied_user_gets_failure_acks_and_nothing_runs(monkeypatch):
    calls = []
    svc = _svc(monkeypatch, False, calls)
    d = await svc._device_command("print", {"command": "pause", "sequence_id": "2"})
    f = await svc._filament_command({"command": "ams_filament_setting", "sequence_id": "3"})
    assert d["print"]["result"] == "fail" and d["print"]["reason"] == "printer access denied"
    assert f["print"]["result"] == "fail" and f["print"]["sequence_id"] == "3"
    assert not calls


async def test_allowed_user_runs_commands(monkeypatch):
    calls = []
    svc = _svc(monkeypatch, True, calls)
    await svc._device_command("print", {"command": "pause"})
    await svc._filament_command({"command": "ams_filament_setting"})
    assert len(calls) == 2


def test_may_control_uses_session_user_and_app_rule(monkeypatch):
    svc = InternalService.__new__(InternalService)
    svc._settings = settings()
    seen = []
    monkeypatch.setattr("app.virtual_printer.internal.read_session", lambda _s: None)
    assert svc._may_control(3) is False  # no OrcaSlicer session

    sess = type("S", (), {"user_id": 7})()
    monkeypatch.setattr("app.virtual_printer.internal.read_session", lambda _s: sess)

    class Ctx:
        def __enter__(self):
            return "db"

        def __exit__(self, *a):
            pass

    monkeypatch.setattr("app.virtual_printer.internal.base.sync_session", lambda: Ctx())

    def can(db, uid, pid):
        seen.append((db, uid, pid))
        return pid == 3

    monkeypatch.setattr("app.virtual_printer.internal.can_control_sync", can)
    assert svc._may_control(3) is True and svc._may_control(4) is False
    assert seen[0] == ("db", 7, 3)


# -- gcode_state follows the real printer ---------------------------------------
def test_gcode_state_follows_the_real_printer():
    m = FilamentMirror()
    m.update({"connected": True, "gcode_state": "RUNNING", "trays": []})
    b = _broker(mirror=m, always_idle=True)
    assert b.status_report()["print"]["gcode_state"] == "RUNNING"
    m.update(None)
    assert _broker(mirror=m, always_idle=True).status_report()["print"]["gcode_state"] == "IDLE"
    assert fc.denied({"command": "x"})["print"]["result"] == "fail"
