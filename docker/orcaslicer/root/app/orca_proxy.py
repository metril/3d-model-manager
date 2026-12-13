"""Glue between the launcher and the proxy printers (stdlib only).

``Proxy.prepare`` runs while OrcaSlicer is stopped (before every launch, and from the
container-init hook at boot): load + validate the provision, install the plugin, rebuild
printer.cer, seed the conf, reconcile the loopback forwarders. Each step is isolated: a failure
is logged and degrades to "Orca opens as today" (plus preload), never to "Orca does not open".

``python3 orca_proxy.py init`` is the boot hook (no forwarders: the launcher owns those).
"""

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
        self.lock = threading.Lock()
        self.prov_dir = prov.PROV_DIR
        self.cer = prov.CER

    def forwarders(self):
        if self.fwd is None:
            self.fwd = orca_forward.Forwarders()
        return self.fwd

    def _log(self, msg: str) -> None:
        print(f"proxy: {msg}", flush=True)

    def active(self) -> bool:
        return bool(self.prov and self.prov.get("enabled") and self.plugin_ok)

    def prepare(self, conf: dict | None, printer_id=None, forwarders: bool = True) -> None:
        """Provision for ``printer_id`` (None = first). ``conf`` is the parsed OrcaSlicer.conf
        to seed in place (the caller writes it back); None = files + forwarders only."""
        with self.lock:
            p = None
            try:
                p = prov.load(self.prov_dir)
            except Exception as e:  # noqa: BLE001
                self._log(f"provision unreadable: {e}")
            if not (p and p.get("enabled")):
                p = None
            self.plugin_ok = False
            if p:
                try:
                    if p["plugin"]:
                        prov.install_plugin(p["plugin"])
                        self.plugin_ok = True
                    else:
                        self._log("plugin not available yet; proxy printers off")
                except Exception as e:  # noqa: BLE001
                    self._log(f"plugin install failed: {e}")
                try:
                    prov.rebuild_cer(p["ca"], self.cer)
                except Exception as e:  # noqa: BLE001
                    self._log(f"printer.cer rebuild failed: {e}")
                    self.plugin_ok = False  # without our CA the plugin would reject the proxy
            else:
                try:
                    if os.path.exists(self.cer + ".tdmm-orig"):
                        prov.rebuild_cer(None, self.cer)  # back to the pristine bundle
                except Exception as e:  # noqa: BLE001
                    self._log(f"printer.cer restore failed: {e}")
            self.prov = p
            self.printer_id = printer_id
            if conf is not None:
                try:
                    prov.disable_update_dialog(conf)
                    prov.seed(conf, p if self.plugin_ok else None, printer_id)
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
