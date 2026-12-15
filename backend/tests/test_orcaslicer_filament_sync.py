"""App-assigned spools overlay printer trays (preload spec + proxy AMS report), re-push on
assignment, and the launcher's preload matching/status."""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.inventory import Spool
from app.services import printer_events
from app.services.orcaslicer_filaments import loaded_slots
from app.services.spool_overlay import overlay_state, spool_fields
from app.virtual_printer.filament import FilamentMirror, report_fields
from app.virtual_printer.internal import _STATE_EVENTS, _Runner

APP = Path(__file__).resolve().parents[2] / "docker/orcaslicer/root/app"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, APP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _spool(**kw) -> Spool:
    base = dict(
        material_type="PETG-CF",
        brand="Acme",
        color_hex="#112233",
        label_weight_g=1000,
        weight_used_g=250,
        tray_info_idx="GFG50",
        nozzle_temp_min=240,
        nozzle_temp_max=270,
    )
    return Spool(**{**base, **kw})


def _state(**tray):
    t = {
        "ams_unit": 0,
        "tray": 1,
        "slot": 1,
        "color": "#FFFFFF",
        "material": "PLA",
        "tray_type": "PLA",
        "tray_info_idx": "GFA00",
        "remain_pct": 90,
    }
    return {"ams_units": [{"id": 0, "type": "ams"}], "trays": [{**t, **tray}], "nozzle_mm": 0.4}


def test_spool_fields_mapping():
    f = spool_fields(_spool())
    assert f["material"] == "PETG-CF" and f["color"] == "#112233"
    assert f["tray_info_idx"] == "GFG50" and f["sub_brand"] == "Acme PETG-CF"
    assert (f["nozzle_min"], f["nozzle_max"], f["remain_pct"]) == (240, 270, 75)


def test_overlay_wins_and_printer_is_fallback():
    st = _state()
    out = overlay_state(st, {(0, 1): spool_fields(_spool())})
    t = out["trays"][0]
    assert t["material"] == "PETG-CF" and t["color"] == "#112233" and t["remain_pct"] == 75
    assert st["trays"][0]["material"] == "PLA"  # input untouched
    assert overlay_state(st, {(0, 2): {"material": "ABS"}}) is not None
    assert overlay_state(st, {(0, 2): {"material": "ABS"}})["trays"][0]["material"] == "PLA"
    # no spool idx + a different material: the printer's id no longer applies
    t2 = overlay_state(st, {(0, 1): spool_fields(_spool(tray_info_idx=None))})["trays"][0]
    assert t2["tray_info_idx"] == ""
    # an empty printer tray stays empty
    empty = _state(color=None, material=None, tray_type=None)
    assert overlay_state(empty, {(0, 1): spool_fields(_spool())})["trays"][0].get("color") is None


def test_overlay_reaches_report_and_spec():
    st = overlay_state(_state(), {(0, 1): spool_fields(_spool())})
    tray = report_fields(st)["ams"]["ams"][0]["tray"][1]
    assert tray["tray_info_idx"] == "GFG50" and tray["tray_sub_brands"] == "Acme PETG-CF"
    assert tray["nozzle_temp_max"] == "270" and tray["remain"] == 75
    (slot,) = loaded_slots(st)
    assert slot["tray_info_idx"] == "GFG50" and slot["sub_brand"] == "Acme PETG-CF"
    assert slot["material"] == "PETG-CF"


def test_mirror_repushes_when_overlay_changes():
    m = FilamentMirror()
    assert m.update(_state()) is True
    assert m.update(overlay_state(_state(), {(0, 1): spool_fields(_spool())})) is True


def test_spools_changed_is_a_proxy_event(monkeypatch):
    assert printer_events.SPOOLS_CHANGED == "printer.spools_changed"
    seen = []

    class Svc:
        spec = SimpleNamespace(cfg=SimpleNamespace(target_printer_id=7))

        async def refresh(self, state):
            seen.append(state)

    runner = _Runner(SimpleNamespace(redis_url="x"), lambda s: [], lambda *a: None)
    runner.running = {1: Svc()}

    async def read(pid):
        return _state()

    monkeypatch.setattr(runner, "read_state", read)
    monkeypatch.setattr(runner, "_overlay", lambda pid: {(0, 1): spool_fields(_spool())})
    asyncio.run(runner.refresh_state(7))
    assert seen[0]["trays"][0]["material"] == "PETG-CF"
    assert "printer.status" in _STATE_EVENTS


# -- launcher preload ------------------------------------------------------------------------


@pytest.fixture
def op():
    return _load("orca_preload")


def _profiles(op, tmp_path):
    rows = {
        "Generic PETG @base": dict(filament_id="GFG99", instantiation="false"),
        "Generic PETG": dict(inherits="Generic PETG @base", instantiation="true"),
        "Generic PETG-CF": dict(filament_id="GFG98", instantiation="true"),
        "Bambu PLA Basic @BBL A1M": dict(filament_id="GFA00", instantiation="true"),
        "Mine PETG-CF": dict(instantiation="true"),
    }
    out = {}
    for n, d in rows.items():
        out[n] = {"name": n, "_user": n.startswith("Mine"), **d}
    return out


def test_pick_by_id_then_name_then_generic_keeping_variant(op, tmp_path):
    p = _profiles(op, tmp_path)
    m = "Bambu Lab A1 mini 0.4 nozzle"
    base = {"tray_info_idx": "", "material": "", "color": None, "sub_brand": ""}
    assert op.pick_filament({**base, "tray_info_idx": "GFA00"}, m, p) == "Bambu PLA Basic @BBL A1M"
    assert op.pick_filament({**base, "sub_brand": "bambu pla basic"}, m, p) == (
        "Bambu PLA Basic @BBL A1M"
    )
    assert op.pick_filament({**base, "sub_brand": "Mine PETG-CF"}, m, p) == "Mine PETG-CF"
    assert op.pick_filament({**base, "material": "PETG-CF"}, m, p) == "Generic PETG-CF"
    assert op.pick_filament({**base, "material": "PETG-GF"}, m, p) == "Generic PETG"
    assert op.pick_filament({**base, "material": "XYZ"}, m, p) is None


def test_validate_spec_keeps_sub_brand_and_spaced_material(op):
    spec = op.validate_spec(
        {
            "printer_model": "A1 mini",
            "nozzle_mm": 0.4,
            "slots": [{"slot": 0, "material": "PLA Silk", "sub_brand": "Acme PLA Silk"}],
        }
    )
    s = spec["slots"][0]
    assert s["material"] == "PLA Silk" and s["sub_brand"] == "Acme PLA Silk"


def test_launcher_preload_status_and_handoff_check(monkeypatch, tmp_path):
    import sys

    sys.path.insert(0, str(APP))
    try:
        launcher = _load("launcher")
    finally:
        sys.path.remove(str(APP))
    monkeypatch.setattr(launcher.orca_preload, "apply", lambda conf, spec: False)
    assert launcher.preload({}, {"slots": []}) == "skipped"
    assert launcher.health()["preload"]["status"] == "skipped"
    conf = tmp_path / "c.json"
    conf.write_text(json.dumps({}))
    monkeypatch.setattr(launcher, "CONF", str(conf))
    monkeypatch.setattr(launcher.orca_preload, "apply", lambda conf, spec: True)
    assert launcher.check_preload({"slots": []}) == "applied"
    h = launcher.health()
    assert h["handoff_preload"]["status"] == "applied" and h["handoff_preload"]["mode"] == "handoff"
    assert h["preload"]["status"] == "skipped"  # the launch outcome is not overwritten


def test_material_change_drops_the_printers_other_filament_data():
    st = _state(nozzle_min=190, nozzle_max=230, sub_brand="Bambu PLA Basic", tray_uuid="AB" * 16)
    fields = spool_fields(_spool(nozzle_temp_min=None, nozzle_temp_max=None, brand=None))
    t = overlay_state(st, {(0, 1): fields})["trays"][0]
    for k in ("nozzle_min", "nozzle_max", "sub_brand", "tray_uuid"):
        assert k not in t
    assert report_fields(overlay_state(st, {(0, 1): fields}))["ams"]["tray_is_bbl_bits"] == "0"
    same = overlay_state(
        st,
        {
            (0, 1): spool_fields(
                _spool(
                    material_type="PLA",
                    tray_info_idx=None,
                    nozzle_temp_min=None,
                    nozzle_temp_max=None,
                )
            )
        },
    )
    assert same["trays"][0]["nozzle_min"] == 190 and same["trays"][0]["tray_uuid"]
