"""AMS type/model/slots/features detection and the schema/ext-v2 surface."""

from __future__ import annotations

import json

import pytest
import redis as redis_lib

from app.printers import bambu
from app.printers.base import state_key
from app.schemas.printers import AmsUnitOut

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


def _fw(name: str, uid: int) -> dict:
    return bambu._firmware({"info": {"module": [{"name": f"{name}/{uid}", "sw_ver": "1.2"}]}})


def _units(raw: list[dict], firmware=None) -> list[dict]:
    return bambu._ams_units({"print": {"ams": {"ams": raw}}}, firmware)


@pytest.mark.parametrize(
    ("module", "uid", "type_", "model", "slots", "feats"),
    [
        ("ams", 0, "ams", "AMS", 4, (True, True, False)),
        ("ams_f1", 0, "ams_lite", "AMS Lite", 4, (False, False, False)),
        ("n3f", 1, "ams_2_pro", "AMS 2 Pro", 4, (True, True, True)),
        ("n3s", 128, "ams_ht", "AMS HT", 1, (True, True, True)),
    ],
)
def test_detect_from_module_name(module, uid, type_, model, slots, feats):
    fw = _fw(module, uid)
    assert fw["ams"][0]["name"] == f"{module}/{uid}"
    (u,) = _units([{"id": str(uid), "temp": "20", "humidity_raw": "30"}], fw)
    assert (u["type"], u["model"], u["slots"]) == (type_, model, slots)
    assert u["features"] == dict(zip(("humidity", "temperature", "drying"), feats, strict=True))
    assert u["fw"] == "1.2"


@pytest.mark.parametrize(
    ("info", "uid", "type_"),
    [
        ("1", 0, "ams"),
        ("2", 0, "ams_lite"),
        ("3", 0, "ams_2_pro"),
        ("4", 1, "ams_ht"),
        ("2003", 0, "ams_2_pro"),
    ],
)
def test_info_bits_fallback(info, uid, type_):
    assert _units([{"id": str(uid), "info": info}])[0]["type"] == type_


def test_id_128_implies_ht_and_module_wins_over_bits():
    assert _units([{"id": "129", "info": "0"}])[0]["type"] == "ams_ht"
    assert _units([{"id": "0", "info": "2"}], _fw("n3f", 0))[0]["type"] == "ams_2_pro"


def test_unknown_is_null_with_all_features_true():
    (u,) = _units([{"id": "0", "temp": "22", "humidity_raw": "40"}])
    assert u["type"] is None and u["model"] is None and u["slots"] is None
    assert u["features"] == {"humidity": True, "temperature": True, "drying": True}
    assert u["temp"] == 22.0 and u["humidity"] == 40.0


def test_lite_nulls_humidity_and_temp():
    (u,) = _units(
        [{"id": "0", "temp": "0.0", "humidity_raw": "0", "humidity": "5"}], _fw("ams_f1", 0)
    )
    assert u["humidity"] is None and u["temp"] is None and u["humidity_index"] is None
    out = AmsUnitOut(**{**u, "temp": 0.0, "humidity": 0.0})  # schema enforces it too
    assert out.temp is None and out.humidity is None


def test_schema_derives_missing_fields_for_legacy_state():
    u = AmsUnitOut(id=0, humidity=31.0)
    assert u.type is None and u.features.model_dump() == {
        "humidity": True,
        "temperature": True,
        "drying": True,
    }
    ht = AmsUnitOut(id=128)
    assert (ht.type, ht.model, ht.slots) == ("ams_ht", "AMS HT", 1)


async def test_ext_v2_status_includes_ams_type(authenticated_client, printer_enabled, redis_url):
    pid = (
        await authenticated_client.post(
            "/api/printers",
            json={
                "name": "A1 mini",
                "model": "A1 mini",
                "host": "192.168.1.50",
                "serial": "0309ABC",
                "access_code": "12345678",
            },
        )
    ).json()["id"]
    key = (
        await authenticated_client.post(
            "/api/settings/api-keys", json={"label": "k", "scopes": ["read"]}
        )
    ).json()["key"]
    c = redis_lib.Redis.from_url(redis_url)
    c.set(
        state_key(pid),
        json.dumps(
            {
                "gcode_state": "IDLE",
                "ams_units": [{"id": 0, "type": "ams_lite", "temp": 0.0, "humidity": 0.0}],
            }
        ),
    )
    c.close()
    r = await authenticated_client.get(
        f"/api/ext/v2/printers/{pid}/status", headers={"X-API-Key": key}
    )
    assert r.status_code == 200, r.text
    (u,) = r.json()["ams_units"]
    assert u["type"] == "ams_lite" and u["model"] == "AMS Lite" and u["slots"] == 4
    assert u["features"] == {"humidity": False, "temperature": False, "drying": False}
    assert u["temp"] is None and u["humidity"] is None
