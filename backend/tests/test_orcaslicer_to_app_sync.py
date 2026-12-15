"""OrcaSlicer -> app filament sync: ams_filament_setting handling, user presets listing."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import Spool
from app.services.spool_inventory import assign_slot
from app.virtual_printer import filament_commands as fc
from app.virtual_printer.mqtt import MqttBroker

APP = Path(__file__).resolve().parents[2] / "docker/orcaslicer/root/app"
pytestmark = pytest.mark.usefixtures("data_dir")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, APP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cmd(**kw):
    return {
        "command": "ams_filament_setting",
        "sequence_id": "7",
        "ams_id": 0,
        "tray_id": 2,
        "tray_info_idx": "GFG99",
        "tray_color": "FF8800FF",
        "tray_type": "PETG",
        "nozzle_temp_min": 220,
        "nozzle_temp_max": 260,
        "setting_id": "",
        **kw,
    }


def test_parse_maps_to_slot_configure():
    a = fc.parse(_cmd())
    assert a["ams_id"] == 0 and a["tray_id"] == 2 and a["color"] == "FF8800FF"
    assert a["tray_info_idx"] == "GFG99" and (a["nozzle_min"], a["nozzle_max"]) == (220, 260)
    ext = fc.parse(_cmd(ams_id=255, tray_id=0))
    assert (ext["ams_id"], ext["tray_id"]) == (255, 254)
    assert fc.parse(_cmd(tray_type="")) is None
    assert fc.parse(_cmd(ams_id=9)) is None


def test_update_spool_sets_preset_and_temps_keeps_material(seed):
    seed.job()
    sp = Spool(material_type="PLA", label_weight_g=1000)
    seed.s.add(sp)
    seed.s.commit()
    assign_slot(seed.s, seed.printer_id, 0, 2, sp.id)
    assert fc.update_spool(seed.printer_id, fc.parse(_cmd()))
    seed.s.expire_all()
    sp = seed.s.get(Spool, sp.id)
    assert sp.tray_info_idx == "GFG99" and (sp.nozzle_temp_min, sp.nozzle_temp_max) == (220, 260)
    assert sp.material_type == "PLA" and sp.color_hex == "#FF8800"
    # an existing colour is kept
    sp.color_hex = "#112233"
    seed.s.commit()
    fc.update_spool(seed.printer_id, fc.parse(_cmd()))
    seed.s.expire_all()
    assert seed.s.get(Spool, sp.id).color_hex == "#112233"
    assert not fc.update_spool(seed.printer_id, fc.parse(_cmd(tray_id=3)))  # no spool there


async def test_handle_forwards_notifies_and_acks(seed, monkeypatch):
    seed.job()
    sent, notified = [], []

    async def fwd(_s, pid, args):
        sent.append((pid, args))

    async def note(_url, pid):
        notified.append(pid)

    monkeypatch.setattr(fc, "_forward", fwd)
    monkeypatch.setattr(fc.printer_events, "anotify_spools_url", note)
    s = SimpleNamespace(redis_url="x")
    ack = await fc.handle(s, seed.printer_id, _cmd())
    assert ack["print"]["result"] == "success" and ack["print"]["sequence_id"] == "7"
    p = ack["print"]
    assert (p["nozzle_temp_min"], p["nozzle_temp_max"]) == (220, 260)
    assert (p["tray_color"], p["tray_type"], p["tray_info_idx"]) == ("FF8800FF", "PETG", "GFG99")
    assert p["ams_id"] == 0 and p["tray_id"] == 2 and p["slot_id"] == 2
    assert sent[0][1]["tray_type"] == "PETG" and notified == [seed.printer_id]
    bad = await fc.handle(s, seed.printer_id, _cmd(tray_type=""))
    assert bad["print"]["result"] == "fail" and len(sent) == 1


async def test_mqtt_dispatch_publishes_ack():
    b = MqttBroker(
        serial="S", model="N2S", access_code="1", cert_path="", key_path="", bind="", port=0
    )
    got = []

    async def hook(pr):
        return {"print": {"command": pr["command"], "result": "success"}}

    async def pub(_w, _serial, payload):
        got.append(payload)

    b.on_filament_command = hook
    b._publish = pub
    body = json.dumps({"print": _cmd()}).encode()
    topic = b"device/S/request"
    await b._publish_in(None, 0, len(topic).to_bytes(2, "big") + topic + body)
    assert got and got[0]["print"]["result"] == "success"


def test_user_filaments_and_roundtrip(tmp_path):
    op = _load("orca_preload")
    sysd, user = tmp_path / "BBL" / "filament", tmp_path / "user" / "filament"
    sysd.mkdir(parents=True)
    user.mkdir(parents=True)
    (sysd / "base.json").write_text(
        json.dumps({"name": "Generic PLA @base", "filament_id": "GFL99", "filament_type": ["PLA"]})
    )
    for n, col in (("My Silk", "#FF0000"), ("My Silk 2", "#00FF00")):
        (user / f"{n}.json").write_text(
            json.dumps(
                {
                    "name": n,
                    "inherits": "Generic PLA @base",
                    "setting_id": "S1",
                    "default_filament_colour": [col],
                    "nozzle_temperature_range_low": ["200"],
                    "nozzle_temperature_range_high": ["235"],
                }
            )
        )
    (user / "noid.json").write_text(json.dumps({"name": "Orphan"}))
    rows = op.user_filaments(str(tmp_path / "user"), str(tmp_path / "BBL"))
    assert [r["name"] for r in rows] == ["My Silk", "My Silk 2"]  # user only, no system/orphan
    mine = rows[0]
    assert mine["filament_id"] == "GFL99" and mine["filament_type"] == "PLA"
    assert mine["colour"] == "#FF0000" and (mine["nozzle_min"], mine["nozzle_max"]) == (200, 235)
    profiles = op._scan(str(sysd), False)
    profiles.update(op._scan(str(user), True))
    base = {"tray_info_idx": "GFL99", "material": "PLA", "sub_brand": ""}
    # exact preset name wins over the shared filament id; id alone still resolves a user preset
    assert op.pick_filament({**base, "orca_preset": "My Silk 2"}, "M", profiles) == "My Silk 2"
    assert op.pick_filament({**base, "orca_preset": "Gone"}, "M", profiles) == "My Silk"
    assert op.pick_filament(base, "M", profiles) == "My Silk"
    spec = op.validate_spec(
        {
            "printer_model": "A1 mini",
            "nozzle_mm": 0.4,
            "slots": [{**base, "slot": 0, "color": None, "orca_preset": "My Silk 2"}],
        }
    )
    assert spec["slots"][0]["orca_preset"] == "My Silk 2"


async def test_filaments_endpoint_offline(authenticated_client):
    r = await authenticated_client.get("/api/orcaslicer/filaments")
    assert r.status_code == 200 and r.json() == {"online": False, "filaments": []}


def test_orca_preset_flows_overlay_to_spec():
    from app.models.inventory import Spool
    from app.services.orcaslicer_filaments import loaded_slots
    from app.services.spool_overlay import overlay_state, spool_fields

    sp = Spool(
        material_type="PLA",
        tray_info_idx="GFL99",
        orca_preset="My Silk",
        weight_used_g=0,
        label_weight_g=1000,
    )
    state = {
        "trays": [{"ams_unit": 0, "tray": 0, "slot": 0, "color": "#FFFFFF", "material": "PLA"}]
    }
    out = overlay_state(state, {(0, 0): spool_fields(sp)})
    assert loaded_slots(out)[0]["orca_preset"] == "My Silk"
