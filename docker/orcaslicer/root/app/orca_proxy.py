"""Glue between the launcher and the proxy printers (stdlib only).

``Proxy.prepare`` runs while OrcaSlicer is stopped (before every launch, and from the
container-init hook at boot): load + validate the provision, install the plugin and its
config, pin the proxy certificates, seed the conf, reconcile the loopback forwarders. Each step
is isolated: a failure is logged and degrades to "Orca opens as today" (plus preload), never
to "Orca does not open".

``python3 orca_proxy.py init`` is the boot hook (no forwarders: the launcher owns those).
"""

import contextlib
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import orca_forward  # noqa: E402
import orca_provision as prov  # noqa: E402


class Proxy:
    def __init__(self, forwarders=None) -> None:
        self.fwd = forwarders
        self.prov: dict | None = None  # the provision applied by the last prepare()
        self.plugin_ok = False
        self.printer_id = None
        self.seen_sig: tuple | None = None  # stat of provision.json at the last prepare/check
        self.pending_sig: tuple | None = None  # a change seen once, acted on when stable
        self.pending_restart = False  # provision changed while Orca could not be restarted
        self.lock = threading.Lock()
        self.prov_dir = prov.PROV_DIR
        self.cer = prov.CER
        self.plugins_dir = prov.PLUGINS_DIR
        self.certs_dir = prov.CERTS_DIR
        self.obn_conf = prov.OBN_CONF
        self.state_file = prov.STATE_FILE

    def forwarders(self):
        if self.fwd is None:
            self.fwd = orca_forward.Forwarders()
        return self.fwd

    def _log(self, msg: str) -> None:
        print(f"proxy: {msg}", flush=True)

    def disk_sig(self) -> tuple | None:
        try:
            st = os.stat(os.path.join(self.prov_dir, "provision.json"))
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def changed(self) -> str:
        """Compare provision.json with what prepare() applied. Returns "" (nothing to do),
        "live" (pins/forwarders only: safe while Orca runs) or "restart" (the plugin, its conf or
        the printer set changed: needs Orca stopped). A change must be stable for one more
        check, so a half-written provision is never acted on."""
        sig = self.disk_sig()
        if sig == self.seen_sig:
            self.pending_sig = None
            return ""
        if sig != self.pending_sig:
            self.pending_sig = sig
            return ""
        self.pending_sig = None
        try:
            new = prov.load(self.prov_dir)
        except Exception:  # noqa: BLE001
            return ""
        if not (new and new.get("enabled")):
            new = None
        old = self.prov
        if new == old and (self.plugin_ok or not new or not new["plugin"]):
            self.seen_sig = sig
            return ""
        if (
            new
            and old
            and self.plugin_ok
            and new["plugin"] == old["plugin"]
            and new["printers"] == old["printers"]
        ):
            return "live"
        return "restart"

    def active(self) -> bool:
        return bool(self.prov and self.prov.get("enabled") and self.plugin_ok)

    def prepare(self, conf: dict | None, printer_id=None, forwarders: bool = True) -> None:
        """Provision for ``printer_id`` (None = first). ``conf`` is the parsed OrcaSlicer.conf
        to seed in place (the caller writes it back); None = files + forwarders only."""
        with self.lock:
            p = None
            self.seen_sig = self.disk_sig()
            try:
                p = prov.load(self.prov_dir)
            except Exception as e:  # noqa: BLE001
                self._log(f"provision unreadable: {e}")
            if not (p and p.get("enabled")):
                p = None
            self.plugin_ok = False
            if conf is not None:  # OrcaSlicer is stopped: nothing is using its temp files
                with contextlib.suppress(Exception):
                    prov.sweep_tmp()
            if p and not p["plugin"]:
                self._log("plugin not available yet; proxy printers off")
            try:
                prov.sync_plugin(p["plugin"] if p else None, self.plugins_dir, self.state_file)
                active = bool(p and p["plugin"])
                prov.sync_obn_conf(active, self.obn_conf, self.state_file)
                # Fail closed: without a pin for every identity the plugin would trust the
                # first certificate it sees, so any failure here turns the proxy printers off.
                prov.sync_pins(p if active else None, printer_id, self.certs_dir, self.state_file)
                self.plugin_ok = active
            except Exception as e:  # noqa: BLE001
                self._log(f"plugin setup failed: {e}")
                with contextlib.suppress(Exception):
                    prov.sync_pins(None, printer_id, self.certs_dir, self.state_file)
            try:
                prov.restore_cer(self.cer)  # older versions appended our CA to printer.cer
            except Exception as e:  # noqa: BLE001
                self._log(f"printer.cer restore failed: {e}")
            self.prov = p
            self.printer_id = printer_id
            if conf is not None:
                self.pending_restart = False
                try:
                    prov.disable_update_dialog(conf)
                    prov.seed(conf, p if self.plugin_ok else None, printer_id, self.state_file)
                except Exception as e:  # noqa: BLE001
                    self._log(f"conf seed failed: {e}")
            if forwarders:
                try:
                    rules = prov.forward_rules(p, printer_id) if self.active() else {}
                    if rules or self.fwd is not None:
                        self.forwarders().reconcile(rules)
                except Exception as e:  # noqa: BLE001
                    self._log(f"forwarders failed: {e}")

    def target_ip(self) -> str | None:
        """Loopback ip of the chosen printer's primary identity (what auto-connect waits for)."""
        if not self.active():
            return None
        return self.prov["printers"][prov.choose(self.prov, self.printer_id)]["primary"]["ip"]

    def health(self) -> dict:
        p = self.prov or {}
        return {
            "enabled": self.active(),
            "plugin_version": (p.get("plugin") or {}).get("version") if self.active() else None,
            "printers": len(p.get("printers", [])) if self.active() else 0,
            "connected": bool(self.fwd and self.active() and self.fwd.connected()),
            "pending_restart": self.pending_restart,
        }


def write_conf_atomic(path: str, conf: dict) -> None:
    """Temp file + os.replace, keeping the original's owner and mode."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(conf, f, indent=4)
    try:
        st = os.stat(path)
        os.chmod(tmp, st.st_mode & 0o777)
        os.chown(tmp, st.st_uid, st.st_gid)
    except OSError:
        pass
    os.replace(tmp, path)


def _init(
    conf_path: str = "/config/.config/OrcaSlicer/OrcaSlicer.conf", proxy: "Proxy | None" = None
) -> None:
    """Container-init hook: seed the conf (and plugin, cer) before OrcaSlicer's autostart.
    A missing conf starts from {}; an unreadable or corrupt one is left untouched."""
    try:
        with open(conf_path) as f:
            conf = json.load(f)
        if not isinstance(conf, dict):
            raise ValueError("conf is not an object")
    except FileNotFoundError:
        conf = {}
    except (OSError, ValueError) as e:
        print(f"proxy init: {conf_path} unreadable ({e}); left untouched", flush=True)
        return
    (proxy or Proxy()).prepare(conf, None, forwarders=False)
    write_conf_atomic(conf_path, conf)


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        try:
            _init()
        except Exception as e:  # noqa: BLE001
            print(f"proxy init failed: {e}", flush=True)
    else:
        sys.exit("usage: orca_proxy.py init")
