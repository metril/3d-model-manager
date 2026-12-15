"""Proxy-printer provisioning for OrcaSlicer (stdlib only; runs as root).

The api writes ``/exchange/.provision/provision.json`` (plus the Open Bamboo Networking plugin
files and one pinned certificate per proxy identity). This module validates it (the dir is
shared and the launcher is root, so every field is untrusted), installs the plugin and its
``obn.conf``, pins each proxy identity's certificate, and seeds / unseeds the printers in
``OrcaSlicer.conf``. Every function is best-effort for its caller: a failure must never stop
OrcaSlicer opening.

Pinning is what makes the plugin verify the proxy. Without ``<config>/certs/<serial>.pem`` the
plugin trusts the first certificate it sees; with it, only that exact certificate is accepted
(chain and CN=serial), so a wrong CA or a wrong leaf is refused from the very first launch.
"""

import contextlib
import filecmp
import glob
import hashlib
import json
import os
import re
import shutil
import ssl

PROV_DIR = "/exchange/.provision"
ORCA_DIR = "/config/.config/OrcaSlicer"
PLUGINS_DIR = ORCA_DIR + "/plugins"
CERTS_DIR = ORCA_DIR + "/certs"
OBN_CONF = ORCA_DIR + "/obn.conf"
TMP_GLOB = "/tmp/obn-trust-*.pem"  # the plugin's merged trust files (removed when it exits cleanly)
CER = "/opt/orcaslicer/resources/cert/printer.cer"
STATE_FILE = ORCA_DIR + "/.tdmm-proxy.json"
# Orca's update check hits this; an unusable address makes it log an error and show no dialog.
NO_UPDATE_URL = "http://127.0.0.1:9/"
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_VER = re.compile(r"^\d{2}\.\d{2}\.\d{2}\.\d{1,3}$")
_NAME = re.compile(r"^[A-Za-z0-9._+-]{1,80}$")
_SERIAL = re.compile(r"^[A-Za-z0-9]{8,32}$")
_TYPE = re.compile(r"^[A-Za-z0-9 +_.-]{1,24}$")
_PEM = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
MAX_PRINTERS = 50  # the backend's proxy_layout.MAX_SLOTS
MAX_PASV = 200
PLUGIN_LIB = "libbambu_networking.so"
# The files of the Bambu plugin (release 02.03.00.62) that 0.38.1 and earlier installed, by
# sha256: removed on upgrade, and only while still byte-identical to what we installed.
OLD_PLUGIN_FILES = {
    "libbambu_networking_02.03.00.62.so": (
        "a63d5a8cfb44cef56459964393f8e476f1d352860e3f211f0394d8a7fda1ba2e"
    ),
    "libagora-fdkaac.so": "8546508a8385a588700b4e6a21d0087b2eba94f4c76c480a9f220906d35f2ea3",
    "libagora_rtc_sdk.so": "bd100a835fbc382c7da6006876e4070ee1ebb26299ab9c92e163c5cfd1c85027",
    "libBambuSource.so": "2cc7c55c4b162d4a7f49f024d3e1b92d8c51545b10575654e6ce90f3f822869c",
    "liblive555.so": "1dd3be062635b56db4fe9a3e446935f7223de1d02c60c7958bd5fda4c92b5df1",
}
# Written explicitly so nothing depends on the plugin's defaults: LAN only, certificates always
# verified, quiet logs (the launcher discards Orca's stderr and nothing is logged to a file).
OBN_CONF_TEXT = """# managed by 3d-model-manager
block_cloud = 1
lan_tls_skip_verify = 0
log_level = warn
log_stderr = 1
log_to_file = 0
bambusource_log_level = warn
bambusource_log_stderr = 1
bambusource_log_to_file = 0
"""


def _isport(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535


def _loopback(ip) -> bool:
    if not isinstance(ip, str):
        return False
    m = re.fullmatch(r"127\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", ip)
    return bool(m) and all(int(g) <= 255 for g in m.groups())


def _identity(raw, prov_dir: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    serial, ip, mqtt, ftps, pasv = (raw.get(k) for k in ("serial", "ip", "mqtt", "ftps", "pasv"))
    if not (isinstance(serial, str) and _SERIAL.match(serial) and _loopback(ip)):
        return None
    pin = _read_pin(prov_dir, raw.get("pin"))
    if pin is None:
        return None
    if not (_isport(mqtt) and _isport(ftps)):
        return None
    if not (isinstance(pasv, list) and len(pasv) == 2 and all(_isport(p) for p in pasv)):
        return None
    if not 0 <= pasv[1] - pasv[0] < MAX_PASV:
        return None
    camera = raw.get("camera")
    return {
        "serial": serial,
        "ip": ip,
        "mqtt": mqtt,
        "ftps": ftps,
        "camera": camera if _isport(camera) else None,
        "pasv": (pasv[0], pasv[1]),
        "pin": pin,
    }


def _read(path: str, limit: int) -> bytes | None:
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _read_pin(prov_dir: str, name) -> str | None:
    """The single PEM certificate in the pin file ``name``, or None when it is not exactly one."""
    if not (isinstance(name, str) and _NAME.match(name) and name not in (".", "..")):
        return None
    raw = _read(os.path.join(prov_dir, name), 16 * 1024)
    blocks = ca_blocks(raw.decode("ascii", "ignore")) if raw else []
    return blocks[0] + "\n" if len(blocks) == 1 else None


def ca_blocks(pem: str) -> list[str]:
    """The PEM certificate blocks of ``pem`` that parse as real certificates."""
    out = []
    for b in _PEM.findall(pem):
        try:  # OpenSSL must accept it as a certificate, not just as base64
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=b)
        except (ssl.SSLError, ValueError):
            return []
        out.append(b.strip())
    return out


def load(prov_dir: str = PROV_DIR) -> dict | None:
    """The validated provision, ``{"enabled": False}`` when sharing is off, None when the
    file is missing or invalid (callers treat both as "start exactly as today")."""
    raw = _read(os.path.join(prov_dir, "provision.json"), 256 * 1024)
    if raw is None:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("version") != 1 or not isinstance(d.get("enabled"), bool):
        return None
    if not d["enabled"]:
        return {"enabled": False}
    host = d.get("proxy_host")
    if not (isinstance(host, str) and _HOST.match(host)):
        return None
    plugin = None
    pl = d.get("plugin")
    if pl is not None:
        if not (
            isinstance(pl, dict)
            and isinstance(pl.get("version"), str)
            and _VER.match(pl["version"])
        ):
            return None
        sub = pl.get("dir")
        if not (isinstance(sub, str) and _NAME.match(sub) and sub not in (".", "..")):
            return None
        path = os.path.join(prov_dir, sub)
        if os.path.islink(path) or not os.path.isfile(os.path.join(path, PLUGIN_LIB)):
            plugin = None  # not (yet) there: preload and the rest keep working
        else:
            plugin = {"version": pl["version"], "path": path}
    printers = []
    items = d.get("printers")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PRINTERS:
        return None
    for it in items:
        if not isinstance(it, dict):
            return None
        pid, name, ptype, code = (
            it.get(k) for k in ("printer_id", "name", "printer_type", "access_code")
        )
        prim, sec = _identity(it.get("primary"), prov_dir), _identity(it.get("secondary"), prov_dir)
        if (
            not isinstance(pid, int)
            or isinstance(pid, bool)
            or not (isinstance(name, str) and 1 <= len(name) <= 64 and name.isprintable())
            or not (isinstance(ptype, str) and _TYPE.match(ptype))
            or not (
                isinstance(code, str)
                and 1 <= len(code) <= 32
                and code.isascii()
                and code.isprintable()
            )
            or not prim
            or not sec
        ):
            return None
        printers.append(
            {
                "printer_id": pid,
                "name": name,
                "printer_type": ptype,
                "access_code": code,
                "primary": prim,
                "secondary": sec,
            }
        )
    if len({p["printer_id"] for p in printers}) != len(printers):
        return None
    return {
        "enabled": True,
        "host": host,
        "plugin": plugin,
        "printers": printers,
    }


def choose(prov: dict, printer_id) -> int:
    """Index of the chosen printer: ``printer_id`` if provisioned, else the first."""
    for i, p in enumerate(prov["printers"]):
        if p["printer_id"] == printer_id:
            return i
    return 0


def identities(prov: dict, printer_id) -> list[tuple[dict, dict]]:
    """``[(printer, identity)]``: the chosen printer as primary, all others as secondary."""
    sel = choose(prov, printer_id)
    return [
        (p, p["primary"] if i == sel else p["secondary"]) for i, p in enumerate(prov["printers"])
    ]


def forward_rules(prov: dict, printer_id) -> dict[tuple[str, int], tuple[str, int, str]]:
    """``{(listen_ip, port): (target_host, target_port, kind)}`` for the seeded identities."""
    rules: dict = {}
    for _p, ident in identities(prov, printer_id):
        ip, host = ident["ip"], prov["host"]
        rules[(ip, 8883)] = (host, ident["mqtt"], "mqtt")
        rules[(ip, 990)] = (host, ident["ftps"], "ftps")
        if ident.get("camera"):
            rules[(ip, 6000)] = (host, ident["camera"], "camera")
        for port in range(ident["pasv"][0], ident["pasv"][1] + 1):
            rules.setdefault((ip, port), (host, port, "pasv"))
    return rules


# --- state --------------------------------------------------------------------------------
# One small file records what we put where, so removals touch only our own files:
# {"serials": [...], "app": {...}, "pins": [...], "plugin_files": {name: sha256}, "obn_conf": bool}


def _load_state(path: str) -> dict:
    try:
        with open(path) as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except (OSError, ValueError):
        pass
    return {}


def _save_state(path: str, state: dict) -> None:
    try:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _update_state(path: str, **keys) -> None:
    state = _load_state(path)
    state.update(keys)
    _save_state(path, state)


# --- plugin files -------------------------------------------------------------------------


def _chown(path: str) -> None:
    with contextlib.suppress(OSError, LookupError):
        shutil.chown(path, "abc", "abc")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 16):
            h.update(chunk)
    return h.hexdigest()


def _plugin_files(src: str, ver: str) -> dict[str, str]:
    """``{installed name: source path}`` for the plugin dir ``src`` (``libbambu_networking.so``
    gets the versioned name Orca looks for)."""
    files = {}
    for n in sorted(os.listdir(src)):
        p = os.path.join(src, n)
        if _NAME.match(n) and not os.path.islink(p) and os.path.isfile(p):
            files[f"libbambu_networking_{ver}.so" if n == PLUGIN_LIB else n] = p
    if len(files) > 32:
        raise ValueError("too many plugin files")
    return files


def install_plugin(plugin: dict, dest: str = PLUGINS_DIR) -> dict[str, str]:
    """Copy the plugin files into Orca's plugins dir. Returns ``{name: sha256}`` of every
    installed file (whether or not it needed rewriting)."""
    files = _plugin_files(plugin["path"], plugin["version"])
    os.makedirs(dest, exist_ok=True)
    _chown(dest)
    for target, p in files.items():
        out = os.path.join(dest, target)
        if os.path.isfile(out) and filecmp.cmp(p, out, shallow=False):
            continue
        tmp = out + ".tmp"
        shutil.copyfile(p, tmp)
        os.chmod(tmp, 0o755)
        _chown(tmp)
        os.replace(tmp, out)
    return {t: _sha256(p) for t, p in files.items()}


def _unlink(path: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)


def _remove_if_unchanged(dest: str, files: dict) -> None:
    for name, sha in files.items():
        out = os.path.join(dest, name) if isinstance(name, str) and _NAME.match(name) else None
        if out and os.path.isfile(out) and not os.path.islink(out) and _sha256(out) == sha:
            _unlink(out)


def sync_plugin(plugin: dict | None, dest: str = PLUGINS_DIR, state_file: str = STATE_FILE) -> None:
    """Install ``plugin`` (or none) and remove plugin files we installed earlier that are no
    longer wanted: those recorded in the state file and the Bambu plugin's files of older
    versions (``OLD_PLUGIN_FILES``), each only while unchanged."""
    recorded = _load_state(state_file).get("plugin_files")
    keep = install_plugin(plugin, dest) if plugin else {}
    stale = {
        n: h for n, h in (recorded if isinstance(recorded, dict) else {}).items() if n not in keep
    }
    _remove_if_unchanged(dest, stale)
    _remove_if_unchanged(dest, {n: h for n, h in OLD_PLUGIN_FILES.items() if n not in keep})
    _update_state(state_file, plugin_files=keep)


def sweep_tmp() -> None:
    """Remove the plugin's merged trust files an earlier (killed) OrcaSlicer left in /tmp.
    Only call while OrcaSlicer is stopped: a running one still uses its own."""
    for f in glob.glob(TMP_GLOB):
        if not os.path.islink(f):
            _unlink(f)


def sync_obn_conf(active: bool, path: str = OBN_CONF, state_file: str = STATE_FILE) -> None:
    """Write the plugin's config (cloud blocked, TLS verified, quiet logs) while the plugin is
    in use; remove it again, if we wrote it, when not."""
    if active:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(OBN_CONF_TEXT)
        os.chmod(tmp, 0o644)
        _chown(tmp)
        os.replace(tmp, path)
        _update_state(state_file, obn_conf=True)
    elif _load_state(state_file).get("obn_conf"):
        _unlink(path)
        _update_state(state_file, obn_conf=False)


# --- certificate pins ---------------------------------------------------------------------


def sync_pins(
    prov: dict | None,
    printer_id=None,
    certs_dir: str = CERTS_DIR,
    state_file: str = STATE_FILE,
) -> None:
    """Write ``<certs_dir>/<serial>.pem`` (the proxy's own certificate) for every seeded
    identity and remove the ones we wrote for identities no longer seeded. Raises on a write
    failure: without the pin the plugin would trust whatever certificate it first sees."""
    want: dict[str, str] = {}
    if prov and prov.get("enabled") and prov.get("plugin"):
        want = {ident["serial"]: ident["pin"] for _p, ident in identities(prov, printer_id)}
    old = [s for s in _load_state(state_file).get("pins", []) if isinstance(s, str)]
    for serial in old:
        if serial not in want and _SERIAL.match(serial):
            _unlink(os.path.join(certs_dir, f"{serial}.pem"))
    if want:
        os.makedirs(certs_dir, exist_ok=True)
        _chown(certs_dir)
    for serial, pem in want.items():
        out = os.path.join(certs_dir, f"{serial}.pem")
        try:
            with open(out, encoding="ascii") as f:
                if f.read() == pem:
                    continue
        except OSError:
            pass
        tmp = out + ".tdmm"
        with open(tmp, "w", encoding="ascii") as f:
            f.write(pem)
        os.chmod(tmp, 0o644)
        _chown(tmp)
        os.replace(tmp, out)
    _update_state(state_file, pins=sorted(want))


# --- printer.cer ---------------------------------------------------------------------------


def restore_cer(cer: str = CER) -> bool:
    """Put the pristine ``printer.cer`` back if an older version appended our CA to it (the
    plugin now verifies the pinned proxy certificate instead). Returns True if it changed."""
    orig = cer + ".tdmm-orig"
    if not os.path.exists(orig):
        return False
    with open(orig, encoding="ascii", errors="ignore") as f:
        blocks = ca_blocks(f.read())
    if not blocks:
        raise ValueError("pristine printer.cer has no certificates")
    data = "\n".join(blocks) + "\n"
    try:
        with open(cer, encoding="ascii", errors="ignore") as f:
            if f.read() == data:
                return False
    except OSError:
        pass
    tmp = cer + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, cer)
    return True


# --- OrcaSlicer.conf ----------------------------------------------------------------------


def disable_update_dialog(conf: dict) -> None:
    conf.setdefault("app", {})["version_check_url"] = NO_UPDATE_URL


def seed(conf: dict, prov: dict | None, printer_id=None, state_file: str = STATE_FILE) -> None:
    """Apply the proxy printers to an already-parsed conf dict (Orca must be stopped), or
    remove everything we seeded when ``prov`` is None/disabled/has no plugin. Entries the
    user added (anything not recorded in our state file) are never touched."""
    state = _load_state(state_file)
    app = conf.setdefault("app", {})
    local = conf.setdefault("local_machines", {})
    codes = conf.setdefault("access_code", {})
    for serial in state.get("serials", []):
        local.pop(serial, None)
        codes.pop(serial, None)
    active = bool(prov and prov.get("enabled") and prov.get("plugin"))
    saved = state.get("app", {}) if isinstance(state.get("app"), dict) else {}
    if not active:
        for k, old in saved.items():
            if old is None:
                app.pop(k, None)
            else:
                app[k] = old
        for sec in ("local_machines", "access_code"):
            if not conf.get(sec):
                conf.pop(sec, None)
        _update_state(state_file, serials=[], app={})
        return
    want = {
        "installed_networking": True,
        "network_plugin_version": prov["plugin"]["version"],
        "cloud_providers": "orca",
        # Orca offers "a new network plugin is available" when its own list is newer; the
        # version we provision is the one the proxy was tested with.
        "network_plugin_update_prompts_disabled": True,
    }
    for k, v in want.items():
        saved.setdefault(k, app.get(k))  # first value only: what unseeding restores
        app[k] = v
    serials = []
    for p, ident in identities(prov, printer_id):
        local[ident["serial"]] = {
            "dev_name": p["name"],
            "dev_ip": ident["ip"],
            "printer_type": p["printer_type"],
        }
        codes[ident["serial"]] = p["access_code"]
        serials.append(ident["serial"])
    _update_state(state_file, serials=serials, app=saved)
