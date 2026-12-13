"""``virtual_printer.filament``: printerd state -> the report OrcaSlicer's DevFilaSystem parses."""

from __future__ import annotations

from app.virtual_printer.filament import FilamentMirror, report_fields, signature, version_modules


def tray(unit: int, num: int, color: str | None, material: str | None = "PLA", **kw) -> dict:
    return {
        "slot": unit * 4 + num if unit != 255 else 254,
        "ams_unit": unit,
        "tray": num,
        "color": color,
        "material": material if color else None,
        "tray_type": material if color else None,
        "tray_uuid": kw.get("uuid"),
        "remain_pct": kw.get("remain"),
        "tray_info_idx": kw.get("idx", "GFL99") if color else None,
        "sub_brand": None,
        "nozzle_min": None,
        "nozzle_max": None,
    }


def unit(uid: int, kind: str | None) -> dict:
    return {"id": uid, "type": kind}


LITE = {
    "ams_units": [unit(0, "ams_lite")],
    "trays": [
        tray(0, 0, "#161616"),
        tray(0, 1, "#FFFFFF"),
        tray(0, 2, None),
        tray(0, 3, None),
        tray(255, 254, "#FF0000", "PETG"),
    ],
    "nozzle_mm": 0.4,
}


def test_ams_lite_report_shape():
    f = report_fields(LITE)
    ams = f["ams"]
    assert ams["ams_exist_bits"] == "1"
    assert ams["tray_exist_bits"] == "3"  # slots 0 and 1 loaded
    (u,) = ams["ams"]
    assert u["id"] == "0" and u["info"] == "2"  # AMS Lite
    assert [t["id"] for t in u["tray"]] == ["0", "1", "2", "3"]
    assert u["tray"][0]["tray_color"] == "161616FF" and u["tray"][0]["tray_type"] == "PLA"
    assert u["tray"][2] == {"id": "2", "remain": 0, "k": 0.0, "n": 0.0, "cali_idx": -1}
    assert f["vt_tray"]["id"] == "254" and f["vt_tray"]["tray_type"] == "PETG"
    assert f["vt_tray"]["tray_color"] == "FF0000FF"
    assert f["nozzle_diameter"] == "0.4"


def test_empty_external_spool_and_no_state():
    f = report_fields(None)
    assert f["ams"]["ams"] == [] and f["ams"]["ams_exist_bits"] == "0"
    assert f["vt_tray"]["tray_type"] == "" and f["vt_tray"]["tray_color"] == "00000000"
    assert "nozzle_diameter" not in f


def test_multi_ams_and_ht_bits():
    state = {
        "ams_units": [unit(0, "ams"), unit(1, "ams_2_pro"), unit(128, "ams_ht")],
        "trays": [
            tray(0, 3, "#111111"),
            tray(1, 0, "#222222", uuid="A" * 32),
            tray(128, 0, "#333333"),
        ],
    }
    ams = report_fields(state)["ams"]
    assert [u["id"] for u in ams["ams"]] == ["0", "1", "128"]
    assert [u["info"] for u in ams["ams"]] == ["1", "3", "4"]
    assert len(ams["ams"][2]["tray"]) == 1  # AMS HT holds one spool
    assert ams["ams_exist_bits"] == format(0b11 | 1 << 4, "x")
    # unit 0 tray 3 -> bit 3; unit 1 tray 0 -> bit 4; HT 128 -> bit 16
    assert ams["tray_exist_bits"] == format(1 << 3 | 1 << 4 | 1 << 16, "x")
    assert ams["tray_is_bbl_bits"] == format(1 << 4, "x")  # only the RFID-tagged spool


def test_version_modules_per_ams_type():
    state = {
        "ams_units": [
            unit(0, "ams"),
            unit(1, "ams_lite"),
            unit(2, "ams_2_pro"),
            unit(128, "ams_ht"),
        ],
        "trays": [],
    }
    names = {n: pn for n, _sw, _hw, pn in version_modules(state)}
    assert names == {
        "ams/0": "AMS",
        "ams_f1/1": "AMS Lite",
        "n3f/2": "AMS 2 Pro",
        "n3s/128": "AMS HT",
    }


def test_unknown_unit_type_falls_back():
    state = {"ams_units": [unit(0, None), unit(129, None)], "trays": []}
    assert [u["info"] for u in report_fields(state)["ams"]["ams"]] == ["1", "4"]


def test_mirror_changes_only_when_trays_or_nozzle_change():
    m = FilamentMirror()
    assert m.update(LITE) is True
    noisy = {**LITE, "gcode_state": "RUNNING", "mc_percent": 50, "nozzle_temper": 210}
    assert m.update(noisy) is False  # unrelated telemetry
    changed = {**LITE, "trays": [tray(0, 0, "#00FF00"), *LITE["trays"][1:]]}
    assert m.update(changed) is True
    assert m.update({**changed, "nozzle_mm": 0.6}) is True


def test_mirror_keeps_last_known_trays_when_state_vanishes():
    m = FilamentMirror()
    m.update(LITE)
    before = m.fields()
    assert m.update(None) is False  # printer offline: state gone
    assert m.fields() == before


def test_signature_ignores_nothing_it_reports():
    assert signature(None) is None
    a, b = signature(LITE), signature({**LITE, "trays": LITE["trays"][:-1]})
    assert a != b  # dropping the external spool changes the report
