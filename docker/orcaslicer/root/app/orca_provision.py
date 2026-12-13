"""Proxy-printer provisioning for OrcaSlicer (stdlib only; runs as root).

The api writes ``/exchange/.provision/provision.json`` (plus the CA and the Bambu network
plugin files). This module validates it (the dir is shared and the launcher is root, so every
field is untrusted), installs the plugin, rebuilds ``printer.cer`` from a pristine copy plus
our CA, and seeds / unseeds the printers in ``OrcaSlicer.conf``. Every function is best-effort
for its caller: a failure must never stop OrcaSlicer opening.
"""

import contextlib
import filecmp
import json
import os
import re
import shutil
import ssl

PROV_DIR = "/exchange/.provision"
PLUGINS_DIR = "/config/.config/OrcaSlicer/plugins"
CER = "/opt/orcaslicer/resources/cert/printer.cer"
STATE_FILE = "/config/.config/OrcaSlicer/.tdmm-proxy.json"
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


def _isport(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535


def _loopback(ip) -> bool:
    if not isinstance(ip, str):
        return False
    m = re.fullmatch(r"127\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", ip)
    return bool(m) and all(int(g) <= 255 for g in m.groups())


def _identity(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    serial, ip, mqtt, ftps, pasv = (raw.get(k) for k in ("serial", "ip", "mqtt", "ftps", "pasv"))
    if not (isinstance(serial, str) and _SERIAL.match(serial) and _loopback(ip)):
        return None
    if not (_isport(mqtt) and _isport(ftps)):
        return None
    if not (isinstance(pasv, list) and len(pasv) == 2 and all(_isport(p) for p in pasv)):
        return None
    if not 0 <= pasv[1] - pasv[0] < MAX_PASV:
        return None
    return {"serial": serial, "ip": ip, "mqtt": mqtt, "ftps": ftps, "pasv": (pasv[0], pasv[1])}


def _read(path: str, limit: int) -> bytes | None:
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def ca_blocks(pem: str) -> list[str]:
    """The PEM certificate blocks of ``pem`` that parse as real certificates."""
    out = []
    for b in _PEM.findall(pem):
        try:
            ssl.PEM_cert_to_DER_cert(b)
        except ValueError:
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
    ca_name = d.get("ca")
    if not (isinstance(ca_name, str) and _NAME.match(ca_name)):
        return None
    ca_raw = _read(os.path.join(prov_dir, ca_name), 64 * 1024)
    if ca_raw is None:
        return None
    blocks = ca_blocks(ca_raw.decode("ascii", "ignore"))
    if not blocks:
        return None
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
        prim, sec = _identity(it.get("primary")), _identity(it.get("secondary"))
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
        "ca": "\n".join(blocks) + "\n",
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
        for port in range(ident["pasv"][0], ident["pasv"][1] + 1):
            rules.setdefault((ip, port), (host, port, "pasv"))
    return rules


# --- plugin files -------------------------------------------------------------------------


def _chown(path: str) -> None:
    with contextlib.suppress(OSError, LookupError):
        shutil.chown(path, "abc", "abc")


def install_plugin(plugin: dict, dest: str = PLUGINS_DIR) -> bool:
    """Copy the plugin files into Orca's plugins dir (``libbambu_networking.so`` renamed to
    the versioned name Orca looks for). Returns True if anything was (re)written."""
    src, ver = plugin["path"], plugin["version"]
    files = {}
    for n in sorted(os.listdir(src)):
        p = os.path.join(src, n)
        if _NAME.match(n) and not os.path.islink(p) and os.path.isfile(p):
            target = f"libbambu_networking_{ver}.so" if n == PLUGIN_LIB else n
            files[target] = p
    if len(files) > 32:
        raise ValueError("too many plugin files")
    os.makedirs(dest, exist_ok=True)
    _chown(dest)
    changed = False
    for target, p in files.items():
        out = os.path.join(dest, target)
        if os.path.isfile(out) and filecmp.cmp(p, out, shallow=False):
            continue
        tmp = out + ".tmp"
        shutil.copyfile(p, tmp)
        os.chmod(tmp, 0o755)
        _chown(tmp)
        os.replace(tmp, out)
        changed = True
    return changed


# --- printer.cer ---------------------------------------------------------------------------


def rebuild_cer(ca_pem: str | None, cer: str = CER) -> bool:
    """Rewrite ``cer`` as pristine bundle + our CA (or just the pristine bundle when
    ``ca_pem`` is None). A pristine copy is taken on first use; the result is verified to
    parse and every PEM block is separated by exactly one newline, or all TLS breaks.
    Returns True if the file changed."""
    orig = cer + ".tdmm-orig"
    if not os.path.exists(orig):
        shutil.copyfile(cer, orig)
    with open(orig, encoding="ascii", errors="ignore") as f:
        blocks = ca_blocks(f.read())
    if not blocks:
        raise ValueError("pristine printer.cer has no certificates")
    if ca_pem:
        extra = ca_blocks(ca_pem)
        if not extra:
            raise ValueError("CA does not parse")
        blocks += [b for b in extra if b not in blocks]
    data = "\n".join(blocks) + "\n"
    if ca_blocks(data) != blocks or data.count("BEGIN CERTIFICATE") != data.count(
        "END CERTIFICATE"
    ):
        raise ValueError("rebuilt printer.cer does not parse")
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

_APP_KEYS = ("installed_networking", "network_plugin_version", "cloud_providers")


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
        _save_state(state_file, {})
        return
    want = {
        "installed_networking": True,
        "network_plugin_version": prov["plugin"]["version"],
        "cloud_providers": "orca",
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
    _save_state(state_file, {"serials": serials, "app": saved})
