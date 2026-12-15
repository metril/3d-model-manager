"""Orca container proxy-printer modules (docker/orcaslicer/root/app): provision, seed, cer,
forwarders, auto-connect with a fake X, init safety."""

import hashlib
import json
import socket
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

APP = Path(__file__).resolve().parents[2] / "docker/orcaslicer/root/app"
sys.path.insert(0, str(APP))
import orca_connect as oc  # noqa: E402
import orca_forward as of  # noqa: E402
import orca_provision as op  # noqa: E402
import orca_proxy as opx  # noqa: E402


def make_pem(cn: str) -> str:
    key = rsa.generate_private_key(65537, 2048)
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.now(UTC)
    c = (
        x509.CertificateBuilder()
        .subject_name(n)
        .issuer_name(n)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return c.public_bytes(serialization.Encoding.PEM).decode()


def ident(serial, ip, base):
    return {
        "serial": serial,
        "ip": ip,
        "mqtt": base,
        "ftps": base + 1,
        "pasv": [base + 10, base + 12],
        "pin": f"pin-{serial}.pem",
    }


VER = "02.03.00.99"


def write_pins(d: Path, prov: dict, pem: str | None = None) -> None:
    """The pin files an api would write: one certificate per identity."""
    for p in prov.get("printers", []):
        for role in ("primary", "secondary"):
            (d / p[role]["pin"]).write_text(pem or make_pem(p[role]["serial"]))


def prov_json(plugin=True, enabled=True, n=2):
    return {
        "version": 1,
        "enabled": enabled,
        "proxy_host": "orcaslicer-printer",
        "plugin": {"version": VER, "dir": f"plugin-{VER}"} if plugin else None,
        "printers": [
            {
                "printer_id": i + 1,
                "name": f"P{i + 1}",
                "printer_type": "N1",
                "access_code": "12345678",
                "primary": ident(f"00PTDM00000000{i + 1}", f"127.0.{i + 1}.1", 21001 + 100 * i),
                "secondary": ident(f"00STDM00000000{i + 1}", f"127.0.{i + 1}.2", 21501 + 100 * i),
            }
            for i in range(n)
        ],
    }


@pytest.fixture
def pdir(tmp_path):
    d = tmp_path / ".provision"
    d.mkdir()
    pl = d / f"plugin-{VER}"
    pl.mkdir()
    (pl / "libbambu_networking.so").write_bytes(b"A" * 10)
    (pl / "liblive555.so").write_bytes(b"B" * 5)
    (d / "provision.json").write_text(json.dumps(prov_json()))
    write_pins(d, prov_json())
    return d


def test_load_valid_and_modes(pdir) -> None:
    p = op.load(str(pdir))
    assert p["enabled"] and len(p["printers"]) == 2 and p["plugin"]["version"] == VER
    (pdir / "provision.json").write_text(json.dumps(prov_json(enabled=False)))
    assert op.load(str(pdir)) == {"enabled": False}
    (pdir / "provision.json").write_text(json.dumps(prov_json(plugin=False)))
    assert op.load(str(pdir))["plugin"] is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(version=2),
        lambda d: d.update(proxy_host="bad host!"),
        lambda d: d["printers"][0]["primary"].update(ip="10.0.0.1"),
        lambda d: d["printers"][0]["primary"].update(mqtt=0),
        lambda d: d["printers"][0]["primary"].update(pasv=[5, 5000]),
        lambda d: d["printers"][0].update(access_code=""),
        lambda d: d["printers"][1].update(printer_id=1),
        lambda d: d["printers"][0]["primary"].update(pin="../x"),
        lambda d: d["printers"][0]["primary"].update(pin="pin-missing.pem"),
        lambda d: d["printers"][0]["primary"].pop("pin"),
        lambda d: d["printers"][0]["secondary"].update(pin=7),
        lambda d: d.update(printers=[]),
    ],
)
def test_load_rejects_invalid(pdir, mutate) -> None:
    d = prov_json()
    mutate(d)
    (pdir / "provision.json").write_text(json.dumps(d))
    assert op.load(str(pdir)) is None


def test_load_requires_exactly_one_valid_certificate_per_pin(pdir) -> None:
    pin = pdir / "pin-00PTDM000000001.pem"
    good = make_pem("00PTDM000000001")
    for bad in (
        "",
        "garbage",
        good + make_pem("extra"),
        "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
    ):
        pin.write_text(bad)
        assert op.load(str(pdir)) is None, bad
    pin.write_text(good)
    p = op.load(str(pdir))
    assert p["printers"][0]["primary"]["pin"] == good.strip() + "\n"
    assert "ca" not in p
    pin.unlink()
    pin.symlink_to(pdir / "pin-00STDM000000001.pem")  # a link is not a pin file
    assert op.load(str(pdir)) is None


def test_load_missing_corrupt_and_50_printers(pdir) -> None:
    assert op.load(str(pdir / "nope")) is None
    (pdir / "provision.json").write_text("{nope")
    assert op.load(str(pdir)) is None
    big = prov_json(n=50)
    write_pins(pdir, big)
    (pdir / "provision.json").write_text(json.dumps(big))
    assert len(op.load(str(pdir))["printers"]) == 50


def test_identities_and_rules(pdir) -> None:
    p = op.load(str(pdir))
    ids = op.identities(p, 2)
    assert [i["serial"] for _p, i in ids] == ["00STDM000000001", "00PTDM000000002"]
    assert op.choose(p, 99) == 0
    r = op.forward_rules(p, 1)
    assert r[("127.0.1.1", 8883)] == ("orcaslicer-printer", 21001, "mqtt")
    assert r[("127.0.1.1", 990)][2] == "ftps" and r[("127.0.1.1", 21011)] == (
        "orcaslicer-printer",
        21011,
        "pasv",
    )
    assert ("127.0.1.2", 8883) not in r  # the chosen printer's secondary is not seeded


def test_seed_unseed_keeps_user_entries(pdir, tmp_path) -> None:
    sf = str(tmp_path / "state.json")
    p = op.load(str(pdir))
    conf = {
        "app": {"installed_networking": False, "x": 1},
        "local_machines": {"USER": {"dev_ip": "1.2.3.4"}},
        "access_code": {"USER": "abc"},
    }
    op.seed(conf, p, 1, sf)
    assert (
        conf["app"]["installed_networking"] is True
        and conf["app"]["network_plugin_version"] == VER
        and conf["app"]["network_plugin_update_prompts_disabled"] is True
    )
    assert set(conf["local_machines"]) == {"USER", "00PTDM000000001", "00STDM000000002"}
    op.seed(conf, p, 2, sf)  # switch the chosen printer: old identities go, user's stay
    assert set(conf["local_machines"]) == {"USER", "00STDM000000001", "00PTDM000000002"}
    assert set(conf["access_code"]) == {"USER", "00STDM000000001", "00PTDM000000002"}
    op.seed(conf, None, None, sf)
    assert conf["local_machines"] == {"USER": {"dev_ip": "1.2.3.4"}} and conf["access_code"] == {
        "USER": "abc"
    }
    assert (
        conf["app"]["installed_networking"] is False
        and "network_plugin_version" not in conf["app"]
        and "network_plugin_update_prompts_disabled" not in conf["app"]
        and conf["app"]["x"] == 1
    )


def test_seed_without_plugin_is_unseed(pdir, tmp_path) -> None:
    sf = str(tmp_path / "s.json")
    conf: dict = {}
    op.seed(conf, op.load(str(pdir)), 1, sf)
    (pdir / "provision.json").write_text(json.dumps(prov_json(plugin=False)))
    op.seed(conf, op.load(str(pdir)), 1, sf)
    assert "local_machines" not in conf and "installed_networking" not in conf["app"]


def test_install_plugin_renames_and_repairs_same_size(pdir, tmp_path) -> None:
    dest = tmp_path / "plugins"
    pl = op.load(str(pdir))["plugin"]
    got = op.install_plugin(pl, str(dest))
    assert set(got) == {f"libbambu_networking_{VER}.so", "liblive555.so"}
    assert (dest / f"libbambu_networking_{VER}.so").read_bytes() == b"A" * 10
    assert got["liblive555.so"] == hashlib.sha256(b"B" * 5).hexdigest()
    assert op.install_plugin(pl, str(dest)) == got
    (dest / "liblive555.so").write_bytes(b"Z" * 5)  # corrupt, same size
    op.install_plugin(pl, str(dest))
    assert (dest / "liblive555.so").read_bytes() == b"B" * 5


def _state(path) -> dict:
    return json.loads(Path(path).read_text())


def _plugin(pdir):
    return op.load(str(pdir))["plugin"]


def test_sync_plugin_removes_only_what_it_installed(pdir, tmp_path) -> None:
    dest, sf = tmp_path / "plugins", str(tmp_path / "state.json")
    dest.mkdir()
    (dest / "libuser.so").write_bytes(b"mine")
    op.sync_plugin(_plugin(pdir), str(dest), sf)
    assert (dest / f"libbambu_networking_{VER}.so").exists()
    # sharing turned off: our files go, the user's stay, a file we no longer own stays too
    (dest / "liblive555.so").write_bytes(b"changed by someone")
    op.sync_plugin(None, str(dest), sf)
    assert sorted(p.name for p in dest.iterdir()) == ["liblive555.so", "libuser.so"]
    assert _state(sf)["plugin_files"] == {}


def test_sync_plugin_upgrade_from_the_bambu_plugin(pdir, tmp_path, monkeypatch) -> None:
    """0.38.1 left the Bambu plugin's files and no record; only byte-identical ones go."""
    dest, sf = tmp_path / "plugins", str(tmp_path / "state.json")
    dest.mkdir()
    old = {
        "libbambu_networking_02.03.00.62.so": b"bambu",
        "libagora_rtc_sdk.so": b"agora",
        "libagora-fdkaac.so": b"fdk",
        "libBambuSource.so": b"bambusrc",
    }
    monkeypatch.setattr(
        op, "OLD_PLUGIN_FILES", {n: hashlib.sha256(d).hexdigest() for n, d in old.items()}
    )
    for name, data in old.items():
        (dest / name).write_bytes(data)
    (dest / "libagora-fdkaac.so").write_bytes(b"the user replaced it")
    (dest / "libuser.so").write_bytes(b"mine")
    op.sync_plugin(_plugin(pdir), str(dest), sf)
    assert sorted(p.name for p in dest.iterdir()) == sorted(
        [
            "libuser.so",
            "libagora-fdkaac.so",  # changed since: not ours to delete
            f"libbambu_networking_{VER}.so",
            "liblive555.so",
        ]
    )  # the old libBambuSource.so is gone too: the new plugin dir here does not have one


def test_old_plugin_hashes_are_the_real_ones() -> None:
    assert set(op.OLD_PLUGIN_FILES) == {
        "libbambu_networking_02.03.00.62.so",
        "libagora-fdkaac.so",
        "libagora_rtc_sdk.so",
        "libBambuSource.so",
        "liblive555.so",
    }
    assert all(len(h) == 64 and int(h, 16) >= 0 for h in op.OLD_PLUGIN_FILES.values())


def test_sync_plugin_replaces_an_older_version_of_ours(pdir, tmp_path) -> None:
    dest, sf = tmp_path / "plugins", str(tmp_path / "state.json")
    dest.mkdir()
    Path(sf).write_text(
        json.dumps(
            {
                "plugin_files": {
                    "libbambu_networking_02.03.00.50.so": hashlib.sha256(b"x").hexdigest()
                }
            }
        )
    )
    (dest / "libbambu_networking_02.03.00.50.so").write_bytes(b"x")
    op.sync_plugin(_plugin(pdir), str(dest), sf)
    assert not (dest / "libbambu_networking_02.03.00.50.so").exists()


def test_sync_pins_writes_removes_and_leaves_other_files(pdir, tmp_path) -> None:
    certs, sf = tmp_path / "certs", str(tmp_path / "state.json")
    certs.mkdir()
    (certs / "00XUSER00000001.pem").write_text("the user's own")
    p = op.load(str(pdir))
    op.sync_pins(p, 1, str(certs), sf)
    assert sorted(f.name for f in certs.iterdir()) == [
        "00PTDM000000001.pem",
        "00STDM000000002.pem",
        "00XUSER00000001.pem",
    ]
    pem = (certs / "00PTDM000000001.pem").read_text()
    assert pem == p["printers"][0]["primary"]["pin"] and "BEGIN CERTIFICATE" in pem
    assert (certs / "00PTDM000000001.pem").stat().st_mode & 0o777 == 0o644
    op.sync_pins(p, 2, str(certs), sf)  # the other printer chosen: identities swap
    assert sorted(f.name for f in certs.iterdir()) == [
        "00PTDM000000002.pem",
        "00STDM000000001.pem",
        "00XUSER00000001.pem",
    ]
    # a changed certificate is rewritten; turning sharing off removes only ours
    (certs / "00PTDM000000002.pem").write_text("stale")
    op.sync_pins(p, 2, str(certs), sf)
    assert (certs / "00PTDM000000002.pem").read_text() == p["printers"][1]["primary"]["pin"]
    op.sync_pins(None, None, str(certs), sf)
    assert [f.name for f in certs.iterdir()] == ["00XUSER00000001.pem"]


def test_sync_pins_failure_raises(pdir, tmp_path) -> None:
    blocked = tmp_path / "certs"
    blocked.write_text("a file where the directory should be")
    with pytest.raises(OSError):
        op.sync_pins(op.load(str(pdir)), 1, str(blocked), str(tmp_path / "s.json"))


def test_obn_conf_is_explicit_quiet_and_removed_when_off(tmp_path) -> None:
    conf, sf = tmp_path / "obn.conf", str(tmp_path / "s.json")
    op.sync_obn_conf(True, str(conf), sf)
    lines = {
        ln.split(" = ")[0]: ln.split(" = ")[1]
        for ln in conf.read_text().splitlines()
        if " = " in ln
    }
    assert lines["block_cloud"] == "1" and lines["lan_tls_skip_verify"] == "0"
    assert lines["log_to_file"] == "0" and lines["log_level"] == "warn"
    op.sync_obn_conf(False, str(conf), sf)
    assert not conf.exists()
    conf.write_text("the user's")
    op.sync_obn_conf(False, str(conf), sf)  # never ours: left alone
    assert conf.read_text() == "the user's"


def test_sweep_tmp_removes_only_trust_files(tmp_path, monkeypatch) -> None:
    for name in ("obn-trust-1-2.pem", "obn-trust-9.pem", "other.pem"):
        (tmp_path / name).write_text("x")
    monkeypatch.setattr(op, "TMP_GLOB", str(tmp_path / "obn-trust-*.pem"))
    op.sweep_tmp()
    assert [f.name for f in tmp_path.iterdir()] == ["other.pem"]


def test_restore_cer_puts_the_pristine_bundle_back(tmp_path) -> None:
    cer = tmp_path / "printer.cer"
    a, b = make_pem("a"), make_pem("b")
    assert op.restore_cer(str(cer)) is False  # never modified: nothing to do
    (tmp_path / "printer.cer.tdmm-orig").write_text(a.strip() + b.strip())  # broken newlines
    cer.write_text(a + b + make_pem("old tdmm CA"))  # what 0.38.1 left behind
    assert op.restore_cer(str(cer)) is True
    assert len(op.ca_blocks(cer.read_text())) == 2 and cer.read_text().endswith("\n")
    assert op.restore_cer(str(cer)) is False


def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _echo_server():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(
                target=lambda c=c: [c.sendall(d) for d in iter(lambda: c.recv(100), b"")],
                daemon=True,
            ).start()

    threading.Thread(target=run, daemon=True).start()
    return srv


def test_forwarders_reconcile_connect_and_no_leak() -> None:
    import time

    echo = _echo_server()
    tport = echo.getsockname()[1]
    p1, p2 = _free(), _free()
    events = []
    f = of.Forwarders(on_change=lambda: events.append(1))
    try:
        f.reconcile(
            {
                ("127.0.0.1", p1): ("127.0.0.1", tport, "mqtt"),
                ("127.0.0.1", p2): ("127.0.0.1", tport, "pasv"),
            }
        )
        assert f.listening() == {("127.0.0.1", p1), ("127.0.0.1", p2)}
        c = socket.create_connection(("127.0.0.1", p1))
        c.sendall(b"hi")
        assert c.recv(10) == b"hi"
        assert f.connected() and f.connected("127.0.0.1") and not f.connected("127.0.9.9")
        # unchanged rule keeps its connection; dropping p2 closes only p2
        f.reconcile({("127.0.0.1", p1): ("127.0.0.1", tport, "mqtt")})
        assert f.listening() == {("127.0.0.1", p1)} and f.connected()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", p2), timeout=1)
        # retargeting closes the live connection
        f.reconcile({("127.0.0.1", p1): ("127.0.0.1", tport + 0, "pasv")})
        assert c.recv(10) == b""
        for _ in range(20):
            if not f.connected():
                break
            time.sleep(0.1)
        assert not f.connected() and events
        c.close()
        f.reconcile({})
        assert f.listening() == set()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", p1), timeout=1)
    finally:
        f.stop()
        echo.close()


def test_forwarder_busy_port_does_not_break_others() -> None:
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    ok = _free()
    f = of.Forwarders()
    try:
        f.reconcile(
            {
                ("127.0.0.1", busy.getsockname()[1]): ("h", 1, "pasv"),
                ("127.0.0.1", ok): ("h", 1, "pasv"),
            }
        )
        assert f.listening() == {("127.0.0.1", ok)} and len(f.errors) == 1
    finally:
        f.stop()
        busy.close()


# --- Proxy.prepare + init safety --------------------------------------------------------------


def _proxy(pdir, tmp_path, monkeypatch):
    cer = tmp_path / "printer.cer"
    cer.write_text(make_pem("x"))
    px = opx.Proxy()
    px.prov_dir, px.cer = str(pdir), str(cer)
    px.plugins_dir = str(tmp_path / "plugins")
    px.certs_dir = str(tmp_path / "certs")
    px.obn_conf = str(tmp_path / "obn.conf")
    px.state_file = str(tmp_path / "state.json")
    monkeypatch.setattr(op, "TMP_GLOB", str(tmp_path / "obn-trust-*.pem"))
    return px


def test_prepare_degrades_without_plugin_or_provision(pdir, tmp_path, monkeypatch) -> None:
    px = _proxy(pdir, tmp_path, monkeypatch)
    conf: dict = {}
    px.prepare(conf, 1, forwarders=False)
    assert px.active() and px.health()["printers"] == 2 and px.target_ip() == "127.0.1.1"
    assert conf["app"]["version_check_url"] == op.NO_UPDATE_URL
    (pdir / "provision.json").write_text(json.dumps(prov_json(plugin=False)))
    px.prepare(conf, 1, forwarders=False)
    assert not px.active() and "local_machines" not in conf and px.target_ip() is None
    (pdir / "provision.json").write_text("{bad")
    px.prepare(conf, 1, forwarders=False)
    h = px.health()
    assert h.pop("provision_sig")  # the corrupt file was seen
    assert h == {
        "enabled": False,
        "plugin_version": None,
        "printers": 0,
        "connected": False,
        "pending_restart": False,
    }


def test_prepare_pins_installs_and_cleans_up(pdir, tmp_path, monkeypatch) -> None:
    px = _proxy(pdir, tmp_path, monkeypatch)
    (tmp_path / "printer.cer.tdmm-orig").write_text(make_pem("bambu"))
    Path(px.cer).write_text(make_pem("bambu") + make_pem("our old CA"))  # 0.38.1 left this
    (tmp_path / "obn-trust-1-2.pem").write_text("x")  # a killed Orca's temp file
    conf: dict = {}
    px.prepare(conf, 1, forwarders=False)
    assert px.active()
    certs = tmp_path / "certs"
    assert sorted(f.name for f in certs.iterdir()) == ["00PTDM000000001.pem", "00STDM000000002.pem"]
    assert (tmp_path / "obn.conf").read_text().count("block_cloud = 1") == 1
    assert (tmp_path / "plugins" / f"libbambu_networking_{VER}.so").exists()
    assert len(op.ca_blocks(Path(px.cer).read_text())) == 1  # pristine again
    assert not (tmp_path / "obn-trust-1-2.pem").exists()
    px.prepare(conf, 2, forwarders=False)  # the other printer chosen
    assert sorted(f.name for f in certs.iterdir()) == ["00PTDM000000002.pem", "00STDM000000001.pem"]
    # sharing off: everything we put there goes
    (pdir / "provision.json").write_text(json.dumps(prov_json(enabled=False)))
    px.prepare(conf, 2, forwarders=False)
    assert not px.active() and not list(certs.iterdir()) and not (tmp_path / "obn.conf").exists()
    assert not list((tmp_path / "plugins").iterdir()) and "local_machines" not in conf


def test_prepare_does_not_sweep_while_orca_may_be_running(pdir, tmp_path, monkeypatch) -> None:
    px = _proxy(pdir, tmp_path, monkeypatch)
    (tmp_path / "obn-trust-1-2.pem").write_text("x")
    px.prepare(None, None, forwarders=False)  # the boot auto-connect path: Orca is up
    assert (tmp_path / "obn-trust-1-2.pem").exists()


def test_prepare_fails_closed_when_a_pin_cannot_be_written(pdir, tmp_path, monkeypatch) -> None:
    """Without a pin the plugin would trust the first certificate it sees: no printers then."""
    px = _proxy(pdir, tmp_path, monkeypatch)
    (tmp_path / "certs").write_text("a file where the directory should be")
    conf: dict = {}
    px.prepare(conf, 1, forwarders=False)
    assert not px.active() and px.target_ip() is None
    assert "local_machines" not in conf and "installed_networking" not in conf.get("app", {})


def test_prepare_rejects_a_provision_with_a_bad_pin(pdir, tmp_path, monkeypatch) -> None:
    px = _proxy(pdir, tmp_path, monkeypatch)
    (pdir / "pin-00PTDM000000001.pem").write_text(make_pem("a") + make_pem("b"))
    px.prepare({}, 1, forwarders=False)
    assert not px.active() and not (tmp_path / "certs").exists()


def test_no_certificate_dialog_code_is_left() -> None:
    assert not hasattr(oc, "log_says_cert_expired") and not hasattr(oc.Xdo, "quit")
    assert not (APP / "orca_xclose.py").exists()


def test_init_leaves_corrupt_conf_alone_and_writes_atomically(pdir, tmp_path, monkeypatch) -> None:
    px = _proxy(pdir, tmp_path, monkeypatch)
    conf = tmp_path / "OrcaSlicer.conf"
    conf.write_text("{not json")
    opx._init(str(conf), px)
    assert conf.read_text() == "{not json"
    conf.write_text(json.dumps({"app": {"keep": 1}}))
    opx._init(str(conf), px)
    d = json.loads(conf.read_text())
    assert (
        d["app"]["keep"] == 1
        and d["app"]["installed_networking"] is True
        and not (tmp_path / "OrcaSlicer.conf.tmp").exists()
    )
    missing = tmp_path / "new.conf"
    opx._init(str(missing), px)
    assert missing.exists()


# --- auto-connect with a fake X ------------------------------------------------------------------


class FakeXdo:
    """A fake display: a main window (1) with a tab bar, and Orca's own question dialog (7)
    that sits on top until ``question_until`` (fake seconds)."""

    SPANS = [(11, 27), (80, 159), (229, 309), (381, 453), (529, 605)]

    def __init__(self, sel=1, question_until=0.0, ignore_clicks=0, still_after=0.0) -> None:
        self.clicks: list = []
        self.sel = sel
        self.question_until = question_until
        self.ignore_clicks = ignore_clicks  # main-window clicks that do nothing (swallowed)
        self.still_after = still_after  # the user's pointer moves until this fake time
        self.strip = None  # force an unrecognisable strip when set
        self.clock = lambda: 1e9
        self.times: list = []
        self._p = 0

    def windows(self, pid, regex):
        if regex == oc.MAIN_TITLE:
            return [1]
        return [1] + ([7] if self.clock() < self.question_until else [])

    def active(self):
        return 7 if self.clock() < self.question_until else 1

    def pointer(self):
        if self.clock() < self.still_after:
            self._p += 1
            return (self._p, 0)
        return (5, 5)

    def size(self, wid):
        return (1024, 742)

    def click(self, wid, x, y, restore=None):
        self.clicks.append((wid, x, y))
        self.times.append(self.clock())
        if wid == 1 and self.clock() >= self.question_until:
            if self.ignore_clicks:
                self.ignore_clicks -= 1
            else:
                for i, (a, b) in enumerate(self.SPANS):
                    if a <= x <= b:
                        self.sel = i
        return True

    def grab_strip(self, wid, *a):
        return self.strip if self.strip is not None else make_strip(self.sel)


def make_strip(sel: int | None = 1, w: int = 1024, hover: int | None = None):
    """A synthetic tab bar: Home, Prepare, Preview, Device, Project clusters on a dark band; the
    selected tab has a wide teal fill under its (white) label, a hovered one a grey fill."""
    rows = oc.STRIP[1] - oc.STRIP[0] + 1
    bpl = w * 4
    buf = bytearray(b"\x30\x30\x30\xff" * (w * rows))
    spans = [(11, 27), (80, 159), (229, 309), (381, 453), (529, 605)]
    for i, (a, b) in enumerate(spans):
        fill = b"\xa0\x96\x00" if i == sel else b"\x70\x70\x70" if i == hover else None
        for y in range(rows):
            wy = y + oc.STRIP[0]
            if fill and 36 <= wy <= 62:
                for x in range(a - 14, b + 15):
                    o = y * bpl + x * 4
                    buf[o : o + 3] = fill
            if 44 <= wy <= 60:
                for x in range(a, b + 1):
                    o = y * bpl + x * 4
                    buf[o : o + 3] = b"\xff\xff\xff"
    return w, rows, bytes(buf), bpl


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _run(x, connected, current=lambda: True, ip="127.0.1.1", age=lambda pid: 100.0):
    c = Clock()
    x.clock = c.now
    return oc.autoconnect(5, ip, connected, current, xdo=x, sleep=c.sleep, clock=c.now, age=age), c


def test_tab_clusters_finds_tabs_and_selection() -> None:
    w, rows, data, bpl = make_strip(sel=3)
    clusters, sel = oc.tab_clusters(w, data, bpl, rows)
    assert len(clusters) == 5 and sel == 3 and clusters[3] == (381, 453)


def test_autoconnect_clicks_device_verifies_then_restores(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1)
    out, _ = _run(x, lambda: len(x.clicks) >= 1)
    assert out.startswith("connected")
    assert x.clicks == [(1, 417, 52), (1, 119, 52)]  # Device, then back to Prepare
    assert x.sel == 1


def test_autoconnect_clicks_a_young_launch_at_once(monkeypatch) -> None:
    """No settle delay: nothing pops up that needs waiting out, so the click comes as soon as
    the tab bar has been seen twice, ~1 s after the window exists, not ~14 s into the launch."""
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1)
    out, c = _run(x, lambda: len(x.clicks) >= 1, age=lambda pid: 3.0)
    assert out.startswith("connected") and x.times[0] < 3.0


def test_autoconnect_retries_a_swallowed_click(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1, ignore_clicks=2)
    out, _ = _run(x, lambda: x.sel == 3)
    assert out.startswith("connected") and len(x.clicks) >= 3  # 2 lost, 1 landed (+ the return)


def test_autoconnect_gives_up_with_a_reason(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1, ignore_clicks=99)
    out, _ = _run(x, lambda: False)
    assert out.startswith(f"Device tab not selected after {oc.TRIES} tries")
    assert len(x.clicks) == oc.TRIES


def test_autoconnect_waits_for_a_question_dialog(monkeypatch) -> None:
    """Orca's "load these files as one object?" modal swallows clicks: nothing until answered."""
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1, question_until=40.0)
    out, _ = _run(x, lambda: x.sel == 3)
    assert out.startswith("connected")
    assert x.times and min(x.times) >= 40.0


def test_autoconnect_waits_for_the_users_pointer_to_rest(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1, still_after=3.0)
    out, _ = _run(x, lambda: x.sel == 3)
    assert out.startswith("connected") and min(x.times) >= 3.0


def test_autoconnect_does_not_fight_a_user_who_switched_tabs(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1)

    def connected():
        if x.clicks:
            x.sel = 2  # the user went to Preview themselves
            return True
        return False

    out, _ = _run(x, connected)
    assert out.startswith("connected") and len(x.clicks) == 1 and x.sel == 2


def test_autoconnect_already_on_device_clicks_nothing(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=3)
    out, _ = _run(x, lambda: True)
    assert out.startswith("connected") and x.clicks == []


def test_autoconnect_superseded_and_inactive_do_nothing(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo()
    _run(x, lambda: False, current=lambda: False)
    assert x.clicks == []
    x2 = FakeXdo()
    _run(x2, lambda: False, ip=None)
    assert x2.clicks == []


def test_autoconnect_returns_to_the_users_tab_after_a_late_click(monkeypatch) -> None:
    """A busy UI handles our click only after we checked: still go back to the user's tab."""
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    x = FakeXdo(sel=1, ignore_clicks=1)
    real = x.grab_strip

    def late(wid, *a):
        if x.clicks and x.ignore_clicks == 0 and len(x.clicks) == 1 and x.clock() > x.times[0] + 1:
            x.sel = 3
        return real(wid, *a)

    x.grab_strip = late
    out, _ = _run(x, lambda: x.sel == 3)
    assert out.startswith("connected")
    assert x.clicks == [(1, 417, 52), (1, 119, 52)] and x.sel == 1


def test_autoconnect_waits_for_a_slowly_drawn_tab_bar(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    w, rows, _data, bpl = make_strip()
    x = FakeXdo(sel=1)
    real = x.grab_strip
    blank = (w, rows, b"\x30\x30\x30\xff" * (w * rows), bpl)
    x.grab_strip = lambda wid, *a: blank if x.clock() < 30 else real(wid, *a)
    out, _ = _run(x, lambda: x.sel == 3, age=lambda pid: x.clock())
    assert out.startswith("connected") and min(x.times) >= 30


def test_autoconnect_unrecognised_tab_bar_clicks_nothing(monkeypatch) -> None:
    monkeypatch.setattr(oc, "alive", lambda pid: True)
    w, rows, data, bpl = make_strip()
    x = FakeXdo()
    x.strip = (w, rows, b"\x30\x30\x30\xff" * (w * rows), bpl)
    out, _ = _run(x, lambda: False)
    assert x.clicks == [] and out.startswith("tab bar not recognised")


def test_tab_clusters_ignore_selection_and_hover_fills() -> None:
    for sel, hover in ((1, None), (2, 3), (3, 2), (0, 1), (None, 3)):
        w, rows, data, bpl = make_strip(sel=sel, hover=hover)
        clusters, got = oc.tab_clusters(w, data, bpl, rows)
        assert got == sel and len(clusters) == 5
        assert clusters[3] == (381, 453)  # Device is Device whatever else is filled


# --- provision written after boot (launcher watcher) ---------------------------------------


@pytest.fixture
def lau(pdir, tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("lau_mod", APP / "launcher.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    px = _proxy(pdir, tmp_path, monkeypatch)
    m.PROXY = px
    m.CONF = str(tmp_path / "OrcaSlicer.conf")
    calls: list[str] = []
    m.restart_idle = lambda: calls.append("restart") or 1
    m.running = lambda: True
    m.child_session = None
    m.BOOT_AT = __import__("time").time()
    return m, px, pdir, calls


def _settle(m):
    return m.provision_tick()


def test_provision_appearing_after_boot_restarts_idle_orca(lau) -> None:
    m, px, pdir, calls = lau
    prov = pdir / "provision.json"
    body = prov.read_text()
    prov.unlink()
    px.prepare(None, None, forwarders=False)  # boot: nothing provisioned yet
    assert not px.active() and m.provision_tick() == ""
    prov.write_text(body)
    assert m.provision_tick() == "restarted" and calls == ["restart"]
    px.prepare({}, None, forwarders=False)  # what restart_idle does
    assert px.active() and m.provision_tick() == "" and not px.pending_restart


def test_provision_appearing_with_open_session_sets_pending(lau) -> None:
    m, px, pdir, calls = lau
    prov = pdir / "provision.json"
    body = prov.read_text()
    prov.unlink()
    px.prepare(None, None, forwarders=False)
    prov.write_text(body)
    m.launch_gen = 1  # a session was launched: never kill it
    assert _settle(m) == "pending" and calls == []
    assert px.health()["pending_restart"] is True and m.health()["proxy"]["pending_restart"]
    assert m.provision_tick() == ""  # not retried every tick
    px.prepare({}, None, forwarders=False)  # the next launch clears it
    assert px.pending_restart is False


def test_provision_appearing_with_orca_stopped_just_prepares(lau) -> None:
    m, px, pdir, calls = lau
    prov = pdir / "provision.json"
    body = prov.read_text()
    prov.unlink()
    px.prepare(None, None, forwarders=False)
    prov.write_text(body)
    m.running = lambda: False
    px.forwarders = lambda: type("F", (), {"reconcile": lambda self, r: None})()
    assert _settle(m) == "prepared" and calls == [] and px.active()


def test_pin_only_change_reconciles_live(lau) -> None:
    m, px, pdir, calls = lau
    px.forwarders = lambda: type("F", (), {"reconcile": lambda self, r: None})()
    px.prepare({}, None, forwarders=False)
    (pdir / "provision.json").write_text(json.dumps(prov_json()) + "\n")
    assert _settle(m) == ""  # identical content: nothing to do
    p2 = prov_json()
    p2["proxy_host"] = "other-host"
    (pdir / "provision.json").write_text(json.dumps(p2))
    assert _settle(m) == "live" and calls == []


def test_restart_only_inside_the_boot_window(lau) -> None:
    m, px, pdir, calls = lau
    prov = pdir / "provision.json"
    body = prov.read_text()
    prov.unlink()
    px.prepare(None, None, forwarders=False)
    prov.write_text(body)
    m.BOOT_AT -= m.BOOT_WINDOW + 1  # long after boot: someone may be using Orca
    assert m.provision_tick() == "pending" and calls == [] and px.pending_restart


def test_restart_idle_kill_failure_sets_pending_once(lau, monkeypatch) -> None:
    m, px, pdir, calls = lau
    import importlib.util

    spec = importlib.util.spec_from_file_location("lau_mod2", APP / "launcher.py")
    m2 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m2)
    m2.PROXY = px

    def boom(*a, **k):
        raise RuntimeError("orcaslicer did not exit")

    m2.kill = boom
    assert m2.restart_idle() == 0
    assert px.pending_restart and px.seen_sig == px.disk_sig()
    assert px.changed() == ""  # no retry loop


def test_restart_idle_seeds_single_instance(lau, tmp_path, monkeypatch) -> None:
    m, px, pdir, calls = lau
    import importlib.util

    spec = importlib.util.spec_from_file_location("lau_mod3", APP / "launcher.py")
    m3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m3)
    m3.PROXY, m3.CONF, m3.kill = px, str(tmp_path / "c" / "OrcaSlicer.conf"), lambda: None
    seen = []
    monkeypatch.setattr(
        m3.subprocess,
        "Popen",
        lambda *a, **k: seen.append(a) or type("P", (), {"pid": 9, "wait": lambda s: 0})(),
    )
    monkeypatch.setattr(m3.subprocess, "run", lambda *a, **k: None)
    m3.start_autoconnect = lambda *a: None
    px.forwarders = lambda: type("F", (), {"reconcile": lambda self, r: None})()
    assert m3.restart_idle() == 9
    conf = json.loads((tmp_path / "c" / "OrcaSlicer.conf").read_text())
    assert conf["app"]["single_instance"] is True and "local_machines" in conf


def test_boot_recheck_is_bounded(lau, monkeypatch) -> None:
    m, px, pdir, calls = lau
    (pdir / "provision.json").unlink()
    px.prepare(None, None, forwarders=False)
    sleeps = []
    monkeypatch.setattr(m.time, "sleep", lambda d: sleeps.append(d))
    n = iter(range(100))
    monkeypatch.setattr(m.time, "time", lambda: m.BOOT_AT + next(n) * 40)
    m.boot_provision_recheck()
    assert 1 <= len(sleeps) <= 6 and max(sleeps) <= 15


def test_notify_provision_retries_then_gives_up(monkeypatch) -> None:
    import asyncio

    from app.services import orcaslicer_sessions as sess

    tries = []

    async def fake(cfg, method, path, **kw):
        tries.append((method, path))
        return type("R", (), {"status_code": 200 if len(tries) == 3 else 502})()

    async def nosleep(d):
        pass

    monkeypatch.setattr(sess, "_launcher", fake)
    monkeypatch.setattr(sess.asyncio, "sleep", nosleep)
    assert asyncio.run(sess.notify_provision(None)) is True
    assert tries == [("POST", "/provision")] * 3
    tries.clear()
    assert asyncio.run(sess.notify_provision(None, attempts=2)) is False and len(tries) == 2
