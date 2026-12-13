"""OrcaSlicer proxy printers end to end: internal rows follow the real printers, a real TLS
client (verifying the CA chain) talks MQTT + implicit FTPS to two printers served at once,
and a print lands in the review inbox with the converted AMS mapping."""

from __future__ import annotations

import asyncio
import json
import ssl
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import paho.mqtt.client as mqtt
import pytest
import redis as redis_lib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.crypto import decrypt_secret
from app.models import Printer, PrintQueueEntry, VirtualPrinter
from app.models.enums import PrinterKind, ReviewState
from app.printers.base import state_key
from app.services import orcaslicer_proxy
from app.tasks import base
from app.virtual_printer import certs, proxy_layout
from app.virtual_printer.intake import convert_ams_mapping, orca_mapping
from app.virtual_printer.internal import InternalService, load_internal
from tests.test_virtual_printer import ImplicitFTPS, sliced_3mf

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


def zero_layout(slot: int, role: str) -> proxy_layout.Layout:
    return proxy_layout.Layout(role, "127.0.0.1", 0, 0, 0, 0)


@pytest.fixture
def vp_env():
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def rds(redis_url: str):
    c = redis_lib.Redis.from_url(redis_url)
    yield c
    c.close()


async def _printer(
    db: AsyncSession, name: str, model: str = "A1 mini", serial: str = ""
) -> Printer:
    p = Printer(
        name=name,
        kind=PrinterKind.BAMBU_LAN,
        host="10.0.0.9",
        serial=serial or f"REAL-{name}",
        access_code_enc="x",
        model=model,
    )
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


def _sync(settings) -> bool:
    with base.sync_session() as s:
        return orcaslicer_proxy.sync(s, settings)


def _tray(unit: int, num: int, color: str | None, material: str = "PLA") -> dict:
    return {
        "slot": unit * 4 + num if unit != 255 else 254,
        "ams_unit": unit,
        "tray": num,
        "color": color,
        "material": material if color else None,
        "tray_type": material if color else None,
        "tray_info_idx": "GFL99" if color else None,
    }


def _set_state(rds, printer_id: int, trays: list[dict], nozzle: float = 0.4) -> None:
    rds.set(
        state_key(printer_id),
        json.dumps(
            {"ams_units": [{"id": 0, "type": "ams_lite"}], "trays": trays, "nozzle_mm": nozzle}
        ),
    )


# -- row lifecycle ------------------------------------------------------------------------
async def _rows(db: AsyncSession) -> list[VirtualPrinter]:
    db.expire_all()
    return list((await db.scalars(select(VirtualPrinter).order_by(VirtualPrinter.id))).all())


async def test_rows_follow_the_printer(db_session: AsyncSession, vp_env):
    a = await _printer(db_session, "A1M", "A1 mini")
    a_id = a.id
    await _printer(db_session, "Odd", "Mystery 9000")  # no model code: no proxy
    assert await asyncio.to_thread(_sync, vp_env) is True
    (row,) = await _rows(db_session)
    assert row.internal and row.mode.value == "review" and row.target_printer_id == a_id
    assert row.model == "N1" and row.name == "A1M" and row.enabled
    assert row.serial.startswith("03000A") and row.serial_secondary.startswith("9")
    assert row.serial < row.serial_secondary  # Orca picks the lowest serial: the primary
    code, slot = decrypt_secret(vp_env, row.access_code_enc), row.proxy_slot
    assert len(code) == 8 and code.isdigit() and slot == 0
    assert await asyncio.to_thread(_sync, vp_env) is False  # idempotent

    await db_session.refresh(a)
    a.name, a.enabled = "Renamed", False
    await db_session.commit()
    await asyncio.to_thread(_sync, vp_env)
    (row,) = await _rows(db_session)
    assert row.name == "Renamed" and not row.enabled
    assert (row.proxy_slot, decrypt_secret(vp_env, row.access_code_enc)) == (slot, code)  # stable

    await db_session.refresh(a)
    a.enabled, a.model = True, "P1S"
    await db_session.commit()
    old = row.serial
    await asyncio.to_thread(_sync, vp_env)
    (row,) = await _rows(db_session)
    assert row.model == "C12" and row.serial != old and row.serial.startswith("01P00A")
    assert decrypt_secret(vp_env, row.access_code_enc) == code  # same code, new device

    await db_session.refresh(a)
    await db_session.delete(a)
    await db_session.commit()
    await asyncio.to_thread(_sync, vp_env)
    assert await _rows(db_session) == []


async def test_slots_are_stable_and_reused(db_session: AsyncSession, vp_env):
    a, b = await _printer(db_session, "A"), await _printer(db_session, "B")
    a_id, b_id = a.id, b.id
    await asyncio.to_thread(_sync, vp_env)
    slots = {r.target_printer_id: r.proxy_slot for r in await _rows(db_session)}
    assert slots == {a_id: 0, b_id: 1}
    await db_session.delete(a)
    await db_session.commit()
    c = await _printer(db_session, "C")
    c_id = c.id
    await asyncio.to_thread(_sync, vp_env)
    slots = {r.target_printer_id: r.proxy_slot for r in await _rows(db_session)}
    assert slots == {b_id: 1, c_id: 0}  # B keeps its ports; C takes the freed block


async def test_internal_rows_are_hidden_from_the_lan_printer(
    authenticated_client, db_session: AsyncSession, vp_env
):
    from app.virtual_printer.__main__ import load_active

    await _printer(db_session, "A")
    await asyncio.to_thread(_sync, vp_env)
    (row,) = await _rows(db_session)
    assert (await authenticated_client.get("/api/virtual-printers")).json() == []
    for method in ("get", "delete"):
        r = await getattr(authenticated_client, method)(f"/api/virtual-printers/{row.id}")
        assert r.status_code == 404
    assert (
        await authenticated_client.patch(f"/api/virtual-printers/{row.id}", json={"name": "x"})
    ).status_code == 404
    assert await asyncio.to_thread(load_active, vp_env) is None  # LAN printer: nothing to serve
    specs = await asyncio.to_thread(load_internal, vp_env)
    assert [s.cfg.target_printer_id for s in specs] == [row.target_printer_id]


@pytest.mark.usefixtures("printer_enabled")
async def test_printer_api_keeps_rows_in_step(authenticated_client, db_session: AsyncSession):
    body = {
        "name": "API A1M",
        "kind": "bambu_lan",
        "host": "10.0.0.5",
        "serial": "01S00A000000001",
        "access_code": "12345678",
        "model": "A1 mini",
        "enabled": True,
    }
    r = await authenticated_client.post("/api/printers", json=body)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    (row,) = await _rows(db_session)
    assert row.name == "API A1M" and row.target_printer_id == pid
    r = await authenticated_client.patch(f"/api/printers/{pid}", json={"name": "Renamed"})
    assert r.status_code == 200, r.text
    assert (await _rows(db_session))[0].name == "Renamed"
    assert (await authenticated_client.delete(f"/api/printers/{pid}")).status_code == 204
    assert await _rows(db_session) == []


# -- AMS mapping --------------------------------------------------------------------------
def test_convert_ams_mapping_v2_and_legacy():
    v2 = {
        "ams_mapping2": [
            {"ams_id": 0, "slot_id": 1},
            {"ams_id": 255, "slot_id": 255},
            {"ams_id": 1, "slot_id": 2},
            {"ams_id": 255, "slot_id": 0},  # external spool
            {"ams_id": 128, "slot_id": 0},  # AMS HT
        ],
        "ams_mapping": [9, 9, 9, 9, 9],  # ignored when v2 is present
    }
    assert convert_ams_mapping(v2) == [1, -1, 6, 254, 512]
    assert convert_ams_mapping({"ams_mapping": [0, -1, 5]}) == [0, -1, 5]
    assert convert_ams_mapping({"ams_mapping2": [{"ams_id": 0, "slot_id": 9}]}) is None
    assert convert_ams_mapping({"ams_mapping2": [{"ams_id": "0", "slot_id": 0}]}) is None
    assert convert_ams_mapping({"ams_mapping": ["a"]}) is None
    assert convert_ams_mapping({"ams_mapping2": [{"ams_id": 0, "slot_id": 0}] * 200}) is None
    assert convert_ams_mapping({}) is None


def test_orca_mapping_validates_against_the_real_printer(vp_env, rds):
    _set_state(rds, 7, [_tray(0, 0, "#161616"), _tray(0, 1, "#FFFFFF"), _tray(0, 2, None)])
    opts = {"ams_mapping2": [{"ams_id": 0, "slot_id": 1}, {"ams_id": 255, "slot_id": 255}]}
    mapping, slots = orca_mapping(vp_env, 7, opts)
    assert mapping == [1, -1]
    assert slots == [{"slot": 2, "color": "#FFFFFF", "material": "PLA"}]
    # slot 3 does not exist on this printer: never guess a spool
    bad = {"ams_mapping2": [{"ams_id": 0, "slot_id": 3}]}
    assert orca_mapping(vp_env, 7, bad) == (None, [])
    # state unknown: a plausible slot is accepted, slots unknown
    assert orca_mapping(vp_env, 999, opts) == (
        [1, -1],
        [{"slot": 2, "color": None, "material": None}],
    )
    assert orca_mapping(vp_env, 7, {}) == (None, None)


# -- the real thing: TLS, two printers, review entries -------------------------------------
class Mq:
    """paho client that verifies the server chain against ``ca``."""

    def __init__(self, port: int, code: str, ca: Path, serial: str):
        self.reports: list[dict] = []
        self.rc: int | None = None
        self.serial = serial
        self._up = asyncio.Event()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"orca-{serial}")
        self.c.username_pw_set("bblp", code)
        self.c.tls_set(ca_certs=str(ca), cert_reqs=ssl.CERT_REQUIRED)
        self.c.on_connect = lambda _c, _u, _f, rc, _p=None: setattr(
            self, "rc", int(getattr(rc, "value", rc))
        )
        self.c.on_message = lambda _c, _u, m: self.reports.append(
            json.loads(m.payload.rstrip(b"\x00"))
        )
        self.port = port

    def open(self) -> None:
        self.c.connect("127.0.0.1", self.port)  # SAN must carry 127.0.0.1
        self.c.loop_start()
        end = time.time() + 10
        while self.rc is None and time.time() < end:
            time.sleep(0.05)
        self.c.subscribe(f"device/{self.serial}/report")

    def last(self, pred=lambda r: True, timeout: float = 10) -> dict | None:
        end = time.time() + timeout
        while time.time() < end:
            for r in reversed(list(self.reports)):
                if pred(r):
                    return r
            time.sleep(0.05)
        return None

    def close(self) -> None:
        self.c.loop_stop()
        self.c.disconnect()


def _ftps(port: int, code: str, ca: Path, name: str, data: bytes) -> None:
    ctx = ssl.create_default_context(cafile=str(ca))
    ftp = ImplicitFTPS(context=ctx)
    ftp.connect("127.0.0.1", port)
    ftp.login("bblp", code)
    ftp.prot_p()
    import io

    ftp.storbinary(f"STOR {name}", io.BytesIO(data))
    ftp.quit()


@pytest.fixture
async def proxies(db_session: AsyncSession, vp_env, rds) -> AsyncIterator[dict]:
    """Two real printers with different filaments, their proxy rows, and a running
    ``InternalService`` for each."""
    a = await _printer(db_session, "Alpha", "A1 mini")
    b = await _printer(db_session, "Beta", "P1S")
    _set_state(rds, a.id, [_tray(0, 0, "#161616"), _tray(0, 1, "#FFFFFF")])
    _set_state(rds, b.id, [_tray(0, 0, "#FF0000", "PETG"), _tray(0, 1, "#00FF00", "ABS")], 0.6)
    await asyncio.to_thread(_sync, vp_env)
    specs = await asyncio.to_thread(load_internal, vp_env)
    changes: list[int] = []
    services = {
        s.cfg.target_printer_id: InternalService(
            vp_env, s, lambda: changes.append(1), layout_fn=zero_layout
        )
        for s in specs
    }
    for svc in services.values():
        await svc.start()
        await svc.refresh(json.loads(rds.get(state_key(svc.spec.cfg.target_printer_id))))
    ca = certs.ensure_ca(vp_env.data_dir / "virtual-printer" / "certs")
    yield {"a": a, "b": b, "svc": services, "ca": ca, "changes": changes}
    for svc in services.values():
        await svc.stop()


async def _wait(cond: Callable[[], bool], timeout: float = 25) -> None:
    end = time.time() + timeout
    while time.time() < end and not cond():
        await asyncio.sleep(0.1)
    assert cond(), "timed out"


async def test_two_printers_served_at_once_with_own_certs_codes_and_filaments(proxies):
    ca = proxies["ca"]
    sa, sb = proxies["svc"][proxies["a"].id], proxies["svc"][proxies["b"].id]
    got = {}
    for key, svc in (("a", sa), ("b", sb)):
        for svc_id in svc.services:
            m = Mq(svc_id.mqtt.port, svc.spec.cfg.access_code, ca, svc_id.cfg.serial)
            await asyncio.to_thread(m.open)
            assert m.rc == 0, f"{key}: TLS chain or login failed"
            m.c.publish(
                f"device/{svc_id.cfg.serial}/request",
                json.dumps({"pushing": {"sequence_id": "1", "command": "pushall"}}).encode()
                + b"\x00",
            )
            rep = await asyncio.to_thread(m.last, lambda r: "print" in r and "ams" in r["print"])
            m.close()
            assert rep is not None
            got[(key, svc_id.cfg.serial)] = rep["print"]
    # both identities of one printer mirror the same filaments; the two printers differ
    a_reports = [v for (k, _), v in got.items() if k == "a"]
    b_reports = [v for (k, _), v in got.items() if k == "b"]
    assert len(a_reports) == 2 and len(b_reports) == 2
    assert {r["ams"]["ams"][0]["tray"][0]["tray_color"] for r in a_reports} == {"161616FF"}
    assert {r["ams"]["ams"][0]["tray"][0]["tray_color"] for r in b_reports} == {"FF0000FF"}
    assert {r["nozzle_diameter"] for r in b_reports} == {"0.6"}
    assert sa.spec.cfg.access_code != sb.spec.cfg.access_code
    # a code from the other printer is refused
    bad = Mq(sa.services[0].mqtt.port, sb.spec.cfg.access_code, ca, sa.spec.cfg.serial)
    await asyncio.to_thread(bad.open)
    assert bad.rc in (5, 135)  # not authorised
    bad.close()


async def test_tls_rejects_an_unrelated_ca(proxies, tmp_path: Path):
    other = certs.ensure_ca(tmp_path)
    svc = proxies["svc"][proxies["a"].id]
    m = Mq(svc.services[0].mqtt.port, svc.spec.cfg.access_code, other, svc.spec.cfg.serial)
    with pytest.raises((ssl.SSLError, OSError)):
        await asyncio.to_thread(m.open)


async def test_push_only_when_trays_change_and_idle_after_offline(proxies, rds):
    svc = proxies["svc"][proxies["a"].id]
    pid = proxies["a"].id
    m = Mq(svc.services[0].mqtt.port, svc.spec.cfg.access_code, proxies["ca"], svc.spec.cfg.serial)
    await asyncio.to_thread(m.open)
    first = await asyncio.to_thread(m.last, lambda r: "print" in r)
    assert first is not None
    n = len(m.reports)
    assert await svc.refresh({**json.loads(rds.get(state_key(pid))), "mc_percent": 40}) is False
    await asyncio.sleep(0.3)
    assert len(m.reports) == n  # telemetry noise: nothing pushed
    new = [_tray(0, 0, "#0000FF", "PLA"), _tray(0, 1, "#FFFFFF")]
    assert await svc.refresh({"ams_units": [{"id": 0, "type": "ams_lite"}], "trays": new}) is True
    rep = await asyncio.to_thread(
        m.last,
        lambda r: (
            r.get("print", {})
            .get("ams", {})
            .get("ams", [{}])[0]
            .get("tray", [{}])[0]
            .get("tray_color")
            == "0000FFFF"
        ),
    )
    assert rep is not None and rep["print"]["gcode_state"] == "IDLE"
    assert await svc.refresh(None) is False  # offline: keeps the last known trays
    assert svc.mirror.fields()["ams"]["tray_exist_bits"] == "3"
    m.close()


async def test_orca_print_lands_in_review_with_mapping_and_user(
    proxies, db_session: AsyncSession, rds, admin_user
):
    pid, uid = proxies["a"].id, admin_user.id
    svc = proxies["svc"][pid]
    ident = svc.services[1]  # the secondary identity prints just as well
    token = "tok" * 7
    rds.set("tdmm:orcaslicer:active", token)
    rds.set(f"tdmm:orcaslicer:session:{token}", json.dumps({"user_id": uid}))
    code, ca = svc.spec.cfg.access_code, proxies["ca"]

    async def orca_print(name: str) -> None:
        await asyncio.to_thread(_ftps, ident.ftps.port, code, ca, "verify_job", b"probe")
        await asyncio.to_thread(
            _ftps, ident.ftps.port, code, ca, f"{name}.gcode.3mf", sliced_3mf(name)
        )
        m = Mq(ident.mqtt.port, code, ca, ident.cfg.serial)
        await asyncio.to_thread(m.open)
        cmd = {
            "print": {
                "command": "project_file",
                "sequence_id": "20000",
                "param": "Metadata/plate_1.gcode",
                "subtask_name": name,
                "file": f"{name}.gcode.3mf",
                "url": f"ftp://{name}.gcode.3mf",
                "use_ams": True,
                "ams_mapping": [1, -1],
                "ams_mapping2": [{"ams_id": 0, "slot_id": 1}, {"ams_id": 255, "slot_id": 255}],
            }
        }
        m.c.publish(f"device/{ident.cfg.serial}/request", json.dumps(cmd).encode() + b"\x00", qos=1)
        await _wait(lambda: len(ident.results) >= before + 1)
        # IDLE again after the ingest, or Orca shows "Downloading 0%" forever
        rep = await asyncio.to_thread(
            m.last, lambda r: r.get("print", {}).get("gcode_state") == "IDLE"
        )
        m.close()
        assert rep is not None

    before = 0
    await orca_print("Cube")
    before = 1
    await orca_print("Cube")  # the same plate again: a second entry, not a dedupe
    await db_session.rollback()  # a fresh snapshot: the entries were committed by other sessions
    entries = list(
        (await db_session.scalars(select(PrintQueueEntry).order_by(PrintQueueEntry.id))).all()
    )
    assert len(entries) == 2
    for e in entries:
        assert e.printer_id == pid and e.review_state == ReviewState.PENDING
        assert e.ams_mapping == [1, -1] and e.source == "orcaslicer"
        assert e.slots == [{"slot": 2, "color": "#FFFFFF", "material": "PLA"}]
        assert e.created_by_user_id == uid
    # the plugin's verify_job probe never reached the library
    upload_dir = ident.upload_dir
    assert not (upload_dir / "verify_job").exists()
    assert ident.mqtt.gcode_state == "IDLE"
