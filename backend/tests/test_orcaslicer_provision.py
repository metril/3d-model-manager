"""The provision file the launcher reads, the connection/plugin API, the sharing setting, and
the review-queue fields."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import uuid
from pathlib import Path

import pytest
import redis as redis_lib
import respx
from pydantic import SecretStr
from sqlalchemy import select

from app.config import get_settings
from app.crypto import decrypt_secret
from app.db import get_sessionmaker
from app.models import Model, Printer, PrintQueueEntry, Revision, VirtualPrinter
from app.models.enums import PrinterKind, ReviewState
from app.services import orcaslicer_plugin as op
from app.services import orcaslicer_provision, orcaslicer_proxy
from app.services import server_config as sc
from app.tasks import base
from app.tasks.orcaslicer_exchange import _scan_once
from app.virtual_printer import certs, proxy_layout

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")
LAUNCHER = "http://launcher.test:3010"
PLUGIN_INFO = {
    "name": "Open Bamboo Networking",
    "release": "v2.4.1",
    "source": "https://github.com/ClusterM/open-bamboo-networking",
    "license": "AGPL-3.0",
}
REAL_LEAF_PEM = orcaslicer_provision.leaf_pem


def _issue(settings, serial: str, ips=("127.0.0.1",)) -> None:
    certs.ensure_leaf(settings.data_dir / "virtual-printer" / "certs", serial, list(ips))


@pytest.fixture(autouse=True)
def _proxy_service_issues_leaves(monkeypatch: pytest.MonkeyPatch):
    """Stands in for the proxy service, which creates each identity's certificate when it
    starts it. ``test_*_without_certificate`` tests use ``REAL_LEAF_PEM`` directly."""

    def leaf(settings, serial):
        _issue(settings, serial)
        return REAL_LEAF_PEM(settings, serial)

    monkeypatch.setattr(orcaslicer_provision, "leaf_pem", leaf)


@pytest.fixture
def exchange(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "exchange"
    root.mkdir()
    monkeypatch.setenv("ORCASLICER_EXCHANGE_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def rds(redis_url: str):
    c = redis_lib.Redis.from_url(redis_url)
    yield c
    c.close()


async def _enable(share: bool = True, enabled: bool = True) -> None:
    async with get_sessionmaker()() as db:
        cfg = await sc.get_server_config(db)
        await sc.set_server_config(
            db,
            cfg.model_copy(
                update={
                    "orcaslicer_enabled": enabled,
                    "orcaslicer_share_printers": share,
                    "orcaslicer_launcher_url": LAUNCHER,
                    "orcaslicer_launcher_token": SecretStr("tok"),
                }
            ),
        )


async def _printers(db, *names_models: tuple[str, str]) -> list[Printer]:
    out = []
    for name, model in names_models:
        p = Printer(
            name=name,
            kind=PrinterKind.BAMBU_LAN,
            host="10.0.0.9",
            serial=f"R-{name}",
            access_code_enc="x",
            model=model,
        )
        db.add(p)
        out.append(p)
    await db.commit()
    for p in out:
        await db.refresh(p)
    return out


def _doc(exchange: Path) -> dict:
    return json.loads((exchange / ".provision" / "provision.json").read_text())


async def _provision(db, settings) -> bool:
    await orcaslicer_proxy.resync(db, settings)
    return True


async def test_provision_document_matches_the_contract(db_session, exchange, rds):
    settings = get_settings()
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    await _enable()
    a, b = await _printers(db_session, ("A1 Mini", "A1 mini"), ("Big", "P1S"))
    ids = (a.id, b.id)
    await orcaslicer_proxy.resync(db_session, settings)
    doc = _doc(exchange)
    assert doc["version"] == 1 and doc["enabled"] is True
    assert doc["proxy_host"] == "orcaslicer-printer" and "ca" not in doc
    assert doc["plugin"] is None  # not downloaded yet: preload keeps working
    p0, p1 = doc["printers"]
    assert [p["printer_id"] for p in doc["printers"]] == list(ids)
    assert p0["name"] == "A1 Mini" and p0["printer_type"] == "N1" and p1["printer_type"] == "C12"
    rows = {
        r.target_printer_id: r for r in (await db_session.scalars(select(VirtualPrinter))).all()
    }
    for p in doc["printers"]:
        row = rows[p["printer_id"]]
        assert p["access_code"] == decrypt_secret(get_settings(), row.access_code_enc)
        want = proxy_layout.layout(row.proxy_slot, "primary").as_dict(row.serial)
        assert p["primary"] == {**want, "pin": f"pin-{row.serial}.pem"}
        assert p["secondary"]["serial"] == row.serial_secondary
        assert p["secondary"]["pin"] == f"pin-{row.serial_secondary}.pem"
        assert p["primary"]["serial"] < p["secondary"]["serial"]
    assert p0["primary"]["ip"] == "127.0.1.1" and p0["secondary"]["ip"] == "127.0.1.2"
    assert (p0["primary"]["mqtt"], p0["primary"]["ftps"], p0["primary"]["pasv"]) == (
        21001,
        21002,
        [21010, 21019],
    )
    assert p0["secondary"]["mqtt"] == 21101 and p1["primary"]["ip"] == "127.0.1.3"
    # each pin file is the proxy's own certificate for that identity, and files are private
    prov = exchange / ".provision"
    assert not (prov / "ca.pem").exists()
    certs_dir = settings.data_dir / "virtual-printer" / "certs"
    for row in rows.values():
        for serial in (row.serial, row.serial_secondary):
            pem = (prov / f"pin-{serial}.pem").read_text()
            assert pem == (certs_dir / f"{serial}.crt").read_text()
            assert stat.S_IMODE((prov / f"pin-{serial}.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE(prov.stat().st_mode) == 0o700
    assert stat.S_IMODE((prov / "provision.json").stat().st_mode) == 0o600


async def test_disabled_or_unshared_or_no_printers_writes_enabled_false(db_session, exchange, rds):
    settings = get_settings()
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, settings)  # orcaslicer off
    assert _doc(exchange) == {"version": 1, "enabled": False}
    await _enable(share=False)
    await orcaslicer_proxy.resync(db_session, settings)
    assert _doc(exchange) == {"version": 1, "enabled": False}
    await _enable(share=True)
    await orcaslicer_proxy.resync(db_session, settings)
    assert _doc(exchange)["enabled"] is True
    await db_session.execute(Printer.__table__.update().values(enabled=False))
    await db_session.commit()
    await orcaslicer_proxy.resync(db_session, settings)
    assert _doc(exchange) == {"version": 1, "enabled": False}  # nothing to share


def _leaf_files(settings, serial: str) -> tuple[Path, Path]:
    d = settings.data_dir / "virtual-printer" / "certs"
    return d / f"{serial}.crt", d / f"{serial}.key"


async def _one_printer(db_session, settings, rds) -> VirtualPrinter:
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    await _enable()
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, settings)
    return (await db_session.scalars(select(VirtualPrinter))).one()


async def test_printer_without_certificate_is_not_provisioned(
    db_session, exchange, rds, monkeypatch
):
    """No certificate yet (the proxy service has not started the printer): leaving the printer
    out is the only way to stop the plugin trusting whatever it sees first."""
    monkeypatch.setattr(orcaslicer_provision, "leaf_pem", REAL_LEAF_PEM)
    settings = get_settings()
    await _one_printer(db_session, settings, rds)
    assert _doc(exchange) == {"version": 1, "enabled": False}
    assert not list((exchange / ".provision").glob("pin-*"))


async def test_pin_must_be_this_serials_leaf_signed_by_our_ca(
    db_session, exchange, rds, monkeypatch, tmp_path
):
    settings = get_settings()
    row = await _one_printer(db_session, settings, rds)
    serials = (row.serial, row.serial_secondary)
    other = settings.model_copy(update={"data_dir": tmp_path / "other"})
    # a certificate from a different CA, then one for a different serial, then a good one
    _issue(other, row.serial)
    crt, key = _leaf_files(settings, row.serial)
    crt.write_bytes(_leaf_files(other, row.serial)[0].read_bytes())
    assert REAL_LEAF_PEM(settings, row.serial) is None
    _issue(settings, "OTHERSERIAL1234")
    crt.write_bytes(_leaf_files(settings, "OTHERSERIAL1234")[0].read_bytes())
    assert REAL_LEAF_PEM(settings, row.serial) is None
    crt.write_text("garbage")
    assert REAL_LEAF_PEM(settings, row.serial) is None
    crt.unlink()
    assert REAL_LEAF_PEM(settings, row.serial) is None
    _issue(settings, row.serial)
    assert all(REAL_LEAF_PEM(settings, s) for s in serials)


async def test_stale_pin_files_are_removed_and_certificate_changes_follow(
    db_session, exchange, rds
):
    settings = get_settings()
    row = await _one_printer(db_session, settings, rds)
    prov = exchange / ".provision"
    (prov / "pin-GONE00000001.pem").write_text("old")
    (prov / "ca.pem").write_text("from 0.38.1")
    pin = prov / f"pin-{row.serial}.pem"
    first = pin.read_text()
    crt, key = _leaf_files(settings, row.serial)
    crt.unlink()
    key.unlink()  # the proxy re-issued the certificate (new SANs / near expiry)
    await orcaslicer_provision.refresh(db_session, settings)
    assert pin.read_text() != first and pin.read_text() == crt.read_text()
    assert not (prov / "pin-GONE00000001.pem").exists() and not (prov / "ca.pem").exists()
    await _enable(share=False)
    await orcaslicer_provision.refresh(db_session, settings)
    assert _doc(exchange) == {"version": 1, "enabled": False}
    assert not list(prov.glob("pin-*"))


@respx.mock
async def test_plugin_appears_in_the_document_once_installed(
    db_session, exchange, rds, monkeypatch
):
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    from tests.test_orcaslicer_plugin import URL, make_tar, pin

    settings = get_settings()
    await _enable()
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, settings)
    assert _doc(exchange)["plugin"] is None
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar()))
    await op.install(settings)
    await orcaslicer_proxy.resync(db_session, settings)
    assert _doc(exchange)["plugin"] == {"version": "02.03.00.99", "dir": "plugin-02.03.00.99"}


async def test_a_failure_never_raises(db_session, exchange, monkeypatch):
    await _enable()
    await _printers(db_session, ("A", "A1 mini"))

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(orcaslicer_provision, "_write", boom)
    assert await orcaslicer_provision.refresh(db_session, get_settings()) is False
    await orcaslicer_proxy.resync(db_session, get_settings())  # swallowed


def test_exchange_scan_ignores_the_provision_dir(exchange, rds):
    prov = exchange / ".provision"
    (prov / "plugin-02.03.00.99").mkdir(parents=True)
    for f in (prov / "provision.json", prov / "pin-X.pem", prov / "plugin-02.03.00.99" / "x.so"):
        f.write_bytes(b"data")
        os.utime(f, (1, 1))  # ancient: would be ingested/swept if it were a session dir
    os.utime(prov, (1, 1))
    rds.set("tdmm:orcaslicer:active", "A" * 22)
    _scan_once(get_settings(), rds)
    assert sorted(p.name for p in prov.rglob("*") if p.is_file()) == [
        "pin-X.pem",
        "provision.json",
        "x.so",
    ]
    assert (exchange / ".provision").exists()


# -- API ---------------------------------------------------------------------------------
async def test_connection_and_printers_api(authenticated_client, db_session, exchange, rds):
    r = await authenticated_client.get("/api/orcaslicer/connection")
    assert r.status_code == 200
    assert r.json() == {
        "enabled": False,
        "proxy_running": False,
        "error": None,
        "plugin": {**PLUGIN_INFO, "state": "missing", "version": None, "error": None},
    }
    await _enable()
    (a,) = await _printers(db_session, ("A", "A1 mini"))
    a_id = a.id
    r = (await authenticated_client.get("/api/orcaslicer/connection")).json()
    assert r["enabled"] is True and r["proxy_running"] is False
    rds.set(
        "tdmm:orcaslicer:proxy",
        json.dumps({"running": True, "printers": {str(a_id): {"connected": True}}, "errors": []}),
    )
    r = (await authenticated_client.get("/api/orcaslicer/connection")).json()
    assert r["proxy_running"] is True and r["error"] is None
    (item,) = (await authenticated_client.get("/api/orcaslicer/printers")).json()
    assert item["connected"] is True
    rds.set(
        "tdmm:orcaslicer:proxy",
        json.dumps({"running": True, "printers": {}, "errors": ["MQTT port 21001 busy"]}),
    )
    assert (await authenticated_client.get("/api/orcaslicer/connection")).json()["error"] == (
        "MQTT port 21001 busy"
    )
    (item,) = (await authenticated_client.get("/api/orcaslicer/printers")).json()
    assert item["connected"] is False
    rds.set(op.STATE_KEY, json.dumps({"state": "error", "error": "no route", "ts": 1}))
    plugin = (await authenticated_client.get("/api/orcaslicer/connection")).json()["plugin"]
    assert plugin == {**PLUGIN_INFO, "state": "error", "version": None, "error": "no route"}


async def test_plugin_reinstall_and_admin_only(
    authenticated_client, viewer_client, exchange, monkeypatch
):
    calls = []

    async def fake_ensure(settings, *, force=False):
        calls.append(force)

    monkeypatch.setattr(op, "ensure", fake_ensure)
    r = await authenticated_client.post("/api/orcaslicer/plugin/reinstall")
    assert r.status_code == 409  # sharing is off until orcaslicer is enabled
    await _enable()
    r = await authenticated_client.post("/api/orcaslicer/plugin/reinstall")
    assert r.status_code == 202 and calls == [True]
    for method, url in (
        ("post", "/api/orcaslicer/plugin/reinstall"),
        ("get", "/api/orcaslicer/connection"),
    ):
        assert (await getattr(viewer_client, method)(url)).status_code == 403


async def test_setting_change_rewrites_provision_and_notifies(
    authenticated_client, db_session, exchange, rds
):
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    await _enable(share=True)
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, get_settings())
    assert _doc(exchange)["enabled"] is True
    ps = rds.pubsub()
    ps.subscribe("tdmm:events")
    ps.get_message(timeout=1)
    body = (await authenticated_client.get("/api/settings/server")).json()["config"]
    assert body["orcaslicer_share_printers"] is True  # on by default
    body["orcaslicer_share_printers"] = False
    r = await authenticated_client.put("/api/settings/server", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["config"]["orcaslicer_share_printers"] is False
    assert _doc(exchange) == {"version": 1, "enabled": False}
    seen = []
    for _ in range(10):
        m = ps.get_message(timeout=1)
        if m and m["type"] == "message":
            seen.append(json.loads(m["data"])["type"])
    assert "orcaslicer.printers_changed" in seen
    ps.close()


async def test_open_refreshes_the_provision_file_and_sends_printer_id(
    authenticated_client, db_session, seed_file, exchange, rds
):
    from tests.test_orcaslicer_sessions import _model

    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)

    model, _, f = await _model(db_session, seed_file, "prov-open")
    await _enable()
    (a,) = await _printers(db_session, ("A", "A1 mini"))
    a_id = a.id
    await asyncio.to_thread(lambda: _sync_rows())
    with respx.mock:
        route = respx.post(f"{LAUNCHER}/open").respond(202, json={})
        r = await authenticated_client.post(
            f"/api/models/{model.slug}/files/{f.id}/orcaslicer", params={"printer_id": a_id}
        )
    assert r.status_code == 201, r.text
    assert json.loads(route.calls.last.request.content)["printer_id"] == a_id
    assert _doc(exchange)["printers"][0]["printer_id"] == a_id


def _sync_rows() -> None:
    with base.sync_session() as s:
        orcaslicer_proxy.sync(s, get_settings())


async def test_review_queue_exposes_source_and_slots(authenticated_client, db_session):
    model = Model(slug=f"src-{uuid.uuid4().hex[:6]}", name="m")
    db_session.add(model)
    await db_session.flush()
    rev = Revision(model_id=model.id, number=1, dir_name="rev-001")
    db_session.add(rev)
    await db_session.flush()
    plain = PrintQueueEntry(model_id=model.id, position=1, review_state=ReviewState.PENDING)
    model2 = Model(slug=f"src2-{uuid.uuid4().hex[:6]}", name="m2")
    db_session.add(model2)
    await db_session.flush()
    orca = PrintQueueEntry(
        model_id=model2.id,
        position=2,
        review_state=ReviewState.PENDING,
        source="orcaslicer",
        slots=[{"slot": 2, "color": "#FFFFFF", "material": "PLA"}],
        ams_mapping=[1, -1],
    )
    db_session.add_all([plain, orca])
    await db_session.commit()
    items = {i["id"]: i for i in (await authenticated_client.get("/api/queue")).json()}
    assert items[plain.id]["source"] is None and items[plain.id]["slots"] == []
    assert items[orca.id]["source"] == "orcaslicer"
    assert items[orca.id]["slots"] == [{"slot": 2, "color": "#FFFFFF", "material": "PLA"}]
    inbox = (await authenticated_client.get("/api/queue/review-inbox")).json()
    assert {i["id"]: i["source"] for i in inbox} == {plain.id: None, orca.id: "orcaslicer"}


async def test_without_the_proxy_service_everything_behaves_as_before(
    authenticated_client, db_session, exchange, rds, monkeypatch
):
    """Upgraded image, old compose file: no heartbeat -> sharing is off, no download."""
    started = []

    async def spy(settings, *, force=False):
        started.append(force)

    monkeypatch.setattr(op, "ensure", spy)
    await _enable()
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, get_settings())
    assert _doc(exchange) == {"version": 1, "enabled": False}
    assert started == []  # no plugin download until the proxy has been seen
    c = (await authenticated_client.get("/api/orcaslicer/connection")).json()
    assert c["enabled"] is True and c["proxy_running"] is False
    assert "orcaslicer-printer" in c["error"]
    # the proxy appears: the next refresh (startup, printer change, open) turns sharing on
    rds.set("tdmm:orcaslicer:proxy", json.dumps({"running": True, "errors": []}), ex=60)
    await orcaslicer_proxy.resync(db_session, get_settings())
    assert _doc(exchange)["enabled"] is True and started == [False]
    # and the heartbeat expiring turns it off again
    rds.delete("tdmm:orcaslicer:proxy")
    await orcaslicer_proxy.resync(db_session, get_settings())
    assert _doc(exchange) == {"version": 1, "enabled": False}


async def test_proxy_up_event_turns_sharing_on_by_itself(db_session, exchange, rds, monkeypatch):
    started = []

    async def spy(settings, *, force=False):
        started.append(force)

    monkeypatch.setattr(op, "ensure", spy)
    await _enable()
    await _printers(db_session, ("A", "A1 mini"))
    await orcaslicer_proxy.resync(db_session, get_settings())
    assert _doc(exchange)["enabled"] is False  # no proxy yet
    before = rds.pubsub_numsub("tdmm:events")[0][1]
    task = asyncio.create_task(orcaslicer_proxy.watch(get_settings()))
    for _ in range(300):  # an event sent before it listens would be lost
        if rds.pubsub_numsub("tdmm:events")[0][1] > before:
            break
        await asyncio.sleep(0.1)
    rds.set("tdmm:orcaslicer:proxy", "{}", ex=60)
    rds.publish(
        "tdmm:events",
        json.dumps({"type": "orcaslicer.printers_changed", "source": "proxy", "proxy": "up"}),
    )
    for _ in range(100):
        if (exchange / ".provision" / "provision.json").exists() and _doc(exchange)["enabled"]:
            break
        await asyncio.sleep(0.1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task  # its DB session must be closed before the next test truncates
    assert _doc(exchange)["enabled"] is True and started == [False]
