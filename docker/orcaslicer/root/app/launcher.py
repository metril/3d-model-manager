#!/usr/bin/env python3
"""OrcaSlicer launcher: relaunch OrcaSlicer on a file under /exchange (stdlib only).

GET /filaments -> {"filaments": [user filament presets]} (token)
GET /health -> {"ok", "orcaslicer_running", "mode": "relaunch", "last_exit", "crashed",
    "proxy": {"enabled", "plugin_version", "printers", "connected", "pending_restart",
    "provision_sig"}}
POST /provision -> re-read provision.json now (the api pushes this after every write)
POST /open {"paths":[...], "filaments": {...}?, "printer_id": int|null?} (legacy {"path"})
    -> 202 {"pid"} | 400 | 401 | 409 (relaunch in progress); optional "filaments" preloads a printer
    + its filaments (orca_preload); "printer_id" picks the proxy printer Orca opens connected to
POST /add {"path"} -> 202 {"mode":"handoff"} | 400 | 409 (not running / relaunch in progress) | 502
    native single-instance handoff: prepare_session sets "single_instance": true, so a second
    AppRun <path> forwards the file to the running instance and exits (rc 255, or 0).
    The path must be in the running session's dir.
POST /chown {"path"} -> chown one file under /exchange to abc (fallback for the Import mode)
POST /stop -> kill OrcaSlicer
/open kills the running instance (unsaved work is lost) and starts a fresh one.
"""

import contextlib
import copy
import hmac
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import orca_connect  # noqa: E402
import orca_preload  # noqa: E402
import orca_proxy  # noqa: E402

APPRUN = "/opt/orcaslicer/AppRun"  # sets GDK_BACKEND=x11 + runtime libs, then execs BIN
BIN = "/opt/orcaslicer/bin/orca-slicer"
PATTERN = "^" + BIN
ROOT = "/exchange"
TOKEN = os.environ.get("ORCASLICER_LAUNCHER_TOKEN", "")
TOKEN_FILE = os.path.join(ROOT, ".launcher-token")


def current_token() -> str:
    """Explicit env token wins; otherwise the secret the api generated into the
    shared exchange dir (re-read per request so a late first start works)."""
    if TOKEN:
        return TOKEN
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "DISPLAY": ":0",
    "WAYLAND_DISPLAY": "wayland-0",
    "HOME": "/config",
    "XDG_RUNTIME_DIR": "/config/.XDG",
    "LC_ALL": "C",
}
lock = threading.Lock()
PROXY = orca_proxy.Proxy()
launch_gen = 0  # bumped by every launch: an older auto-connect thread sees it and stops
# Exit tracking: `last` = {"rc", "at", "stopped"} of the most recent child. kill() records the
# child pid in `stopped_pids` first, so an intentional stop (/stop or relaunch) is never a crash.
state_lock = threading.Lock()
last: dict | None = None
# Outcome of the latest filament preload: {"status": applied|skipped|failed|none, "at", "mode"}
preload_state: dict = {"status": "none", "at": None, "mode": None}
# Latest /add re-check against the running instance (never overwrites the launch outcome)
handoff_state: dict = {"status": "none", "at": None, "mode": "handoff"}
child_pid: int | None = None
child_session: str | None = None  # session dir of the running child's launch path
ADD_TIMEOUT = 20.0
stopped_pids: set[int] = set()


def running() -> bool:
    return subprocess.run(["pgrep", "-f", PATTERN], capture_output=True).returncode == 0


def kill(grace: float = 10.0) -> None:
    with state_lock:
        if child_pid is not None:
            stopped_pids.add(child_pid)
    subprocess.run(["pkill", "-f", PATTERN])
    end = time.time() + grace
    while running() and time.time() < end:
        time.sleep(0.2)
    if running():
        subprocess.run(["pkill", "-9", "-f", PATTERN])
        end = time.time() + 15
        while running() and time.time() < end:
            time.sleep(0.2)
        if running():
            raise RuntimeError("orcaslicer did not exit")


CONF = "/config/.config/OrcaSlicer/OrcaSlicer.conf"


def session_dir(path: str) -> str:
    d = os.path.dirname(path)
    return os.path.dirname(d) if os.path.basename(d) == "in" else d


def prepare_session(paths: list[str], filaments: dict | None = None, printer_id=None) -> None:
    """Chown the session dir (parent of in/) to abc; point OrcaSlicer's last dirs at it:
    open/import dialogs land in <session>/in, export/save in <session>. `filaments` (a
    validated orca_preload spec) preloads the printer + its loaded filaments; the proxy printers
    (provision.json) are seeded for ``printer_id`` in the same conf write."""
    path = paths[0]
    d = os.path.dirname(path)
    sess = session_dir(path)
    if sess == ROOT or not sess.startswith(ROOT + "/"):
        # The file sits directly in the exchange root: never chown -R the whole
        # (shared, possibly huge) exchange tree -- just the files themselves.
        sess = d
        for p in paths:
            subprocess.run(["chown", "abc:abc", p])
        opened = d
    else:
        subprocess.run(["chown", "-R", "abc:abc", sess])
        opened = d
    try:
        with open(CONF) as f:
            c = json.load(f)
        c.setdefault("app", {})["single_instance"] = True  # native handoff for POST /add
        for section in ("app", "recent"):
            sec = c.setdefault(section, {})
            sec["last_opened_folder"] = opened
            sec["last_export_path"] = sess
        if filaments:
            preload(c, filaments)
        PROXY.prepare(c, printer_id)  # never raises; any failure leaves Orca opening as today
        with open(CONF, "w") as f:
            json.dump(c, f, indent=4)
        subprocess.run(["chown", "abc:abc", CONF])
    except (OSError, ValueError) as e:
        print(f"conf rewrite skipped: {e}", flush=True)


def _set_preload(status: str, mode: str) -> None:
    with state_lock:
        (handoff_state if mode == "handoff" else preload_state).update(
            status=status, at=time.time(), mode=mode
        )


def preload(conf: dict, filaments: dict, mode: str = "launch") -> str:
    """Best-effort: a preload problem must never stop OrcaSlicer opening. Returns the outcome
    (applied | skipped = unresolved presets, conf untouched | failed)."""
    try:
        trial = copy.deepcopy(conf)  # all-or-nothing: never leave a half-applied conf
        done = orca_preload.apply(trial, filaments)
        if done:
            conf.clear()
            conf.update(trial)
        status = "applied" if done else "skipped"
        print(f"filament preload {'applied' if done else 'skipped (unresolved)'}", flush=True)
    except Exception as e:  # noqa: BLE001
        status = "failed"
        print(f"filament preload failed: {e}", flush=True)
    _set_preload(status, mode)
    return status


def check_preload(filaments: dict) -> str:
    """Handoff (a running instance only reads its conf at start): resolve the spec against the
    installed presets without touching the conf, so the outcome is still reported."""
    try:
        with open(CONF) as f:
            conf = json.load(f)
    except (OSError, ValueError):
        conf = {}
    try:
        status = "applied" if orca_preload.apply(conf, filaments) else "skipped"
    except Exception as e:  # noqa: BLE001
        status = "failed"
        print(f"filament preload failed: {e}", flush=True)
    _set_preload(status, "handoff")
    return status


def relaunch(paths: list[str], filaments: dict | None = None, printer_id=None) -> int:
    global child_pid, child_session, last, launch_gen
    kill()  # OrcaSlicer must be dead first: it rewrites the conf on exit
    prepare_session(paths, filaments, printer_id)
    p = subprocess.Popen(
        ["s6-setuidgid", "abc", "nohup", APPRUN, *paths],
        env=ENV,
        cwd="/config",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    with state_lock:
        child_pid = p.pid
        child_session = session_dir(paths[0])
        last = None  # a new launch clears the previous exit (crashed is sticky until then)
        launch_gen += 1
        gen = launch_gen
    threading.Thread(target=watch, args=(p,), daemon=True).start()
    start_autoconnect(p.pid, gen)
    print(f"launched orcaslicer pid={p.pid} paths={paths}", flush=True)
    return p.pid


def restart_idle() -> int:
    """Relaunch an Orca nobody is using (the container autostart) so it picks up a provision
    that appeared after boot: stop it, seed the conf + plugin, start it with no file."""
    global child_pid, child_session, last, launch_gen
    try:
        kill()
    except RuntimeError as e:  # still running: leave it alone, ask the user to restart
        print(f"proxy restart: {e}", flush=True)
        PROXY.pending_restart = True
        PROXY.seen_sig = PROXY.disk_sig()
        return 0
    try:
        try:
            with open(CONF) as f:
                c = json.load(f)
        except FileNotFoundError:
            c = {}
        if not isinstance(c, dict):
            raise ValueError("conf is not an object")
        c.setdefault("app", {})["single_instance"] = True  # as prepare_session: /add handoff
        PROXY.prepare(c, None)
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        orca_proxy.write_conf_atomic(CONF, c)
        subprocess.run(["chown", "abc:abc", CONF])
    except (OSError, ValueError) as e:
        print(f"proxy restart: conf not seeded ({e})", flush=True)
        PROXY.prepare(None, None)
    p = subprocess.Popen(
        ["s6-setuidgid", "abc", "nohup", APPRUN],
        env=ENV,
        cwd="/config",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    with state_lock:
        child_pid = p.pid
        child_session = None
        last = None
        launch_gen += 1
        gen = launch_gen
    threading.Thread(target=watch, args=(p,), daemon=True).start()
    start_autoconnect(p.pid, gen)
    print(f"restarted idle orcaslicer pid={p.pid}", flush=True)
    return p.pid


BOOT_WINDOW = 180.0  # only just after boot is an unused autostart Orca safe to restart
BOOT_AT = time.time()


def provision_tick() -> str:
    """One check of provision.json (see Proxy.changed). Returns what was done:
    "", "live", "restarted", "prepared" (Orca not running) or "pending" (never kill work)."""
    what = PROXY.changed()
    if not what:
        return ""
    if what == "live":
        PROXY.prepare(None, PROXY.printer_id)
        return "live"
    if not lock.acquire(blocking=False):
        return ""  # a relaunch is running; its prepare_session applies the change
    try:
        if not running():
            PROXY.prepare(None, None)  # install files now; the next launch seeds the conf
            return "prepared"
        if launch_gen == 0 and time.time() - BOOT_AT < BOOT_WINDOW:
            restart_idle()  # the container autostart, nobody has had time to use it
            return "restarted"
        PROXY.pending_restart = True  # a session is open: never kill unsaved work
        PROXY.seen_sig = PROXY.disk_sig()
        return "pending"
    finally:
        lock.release()


def boot_provision_recheck(window: float = BOOT_WINDOW) -> None:
    """The init hook can run before the api wrote provision.json and the api's push can be lost
    while this container starts: retry with backoff for a few minutes after boot, then stop."""
    end, delay = BOOT_AT + window, 1.0
    while time.time() < end:
        time.sleep(delay)
        delay = min(delay * 2, 15.0)
        try:
            if provision_tick() or PROXY.active():
                return
        except Exception as e:  # noqa: BLE001
            print(f"provision recheck failed: {e}", flush=True)


def start_autoconnect(pid: int, gen: int) -> None:
    """After a launch (or a boot autostart): open the Device tab until the forwarder sees the
    proxy printer's MQTT connection. Best-effort."""
    ip = PROXY.target_ip()

    def current() -> bool:
        return launch_gen == gen

    def work() -> None:
        try:
            out = orca_connect.autoconnect(
                pid, ip, lambda: bool(PROXY.fwd and PROXY.fwd.connected(ip)), current
            )
            print(f"autoconnect: {out}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"autoconnect failed: {e}", flush=True)

    if ip:  # proxy printers active (the plugin is loaded); otherwise nothing to connect
        threading.Thread(target=work, daemon=True).start()


def watch(p) -> None:
    """Record how the spawned child exited (a stop by us is flagged via `stopped_pids`)."""
    global last
    rc = p.wait()
    with state_lock:
        was_stopped = p.pid in stopped_pids
        stopped_pids.discard(p.pid)
        if p.pid != child_pid:
            return  # a newer child has taken over; this exit is stale
        last = {"rc": rc, "at": time.time(), "stopped": was_stopped}


def health() -> dict:
    with state_lock:
        snap = dict(last) if last else None
    rc = snap["rc"] if snap else None
    crashed = bool(snap) and rc != 0 and not snap["stopped"]
    return {
        "ok": True,
        "orcaslicer_running": running(),
        "mode": "relaunch",
        "last_exit": rc,
        "crashed": crashed,
        "proxy": PROXY.health(),
        "preload": dict(preload_state),
        "handoff_preload": dict(handoff_state),
    }


MAX_PATHS = 50


def validate_paths(raw) -> list[str] | None:
    """Real paths of 1..MAX_PATHS existing files under /exchange, all in one dir."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PATHS:
        return None
    reals = []
    for p in raw:
        real = os.path.realpath(p) if isinstance(p, str) else ""
        if not real.startswith(ROOT + "/") or not os.path.isfile(real):
            return None
        reals.append(real)
    if len({os.path.dirname(r) for r in reals}) != 1:
        return None
    return reals


def add_file(raw, filaments: dict | None = None) -> tuple[int, dict]:
    """Hand one file to the running instance (single_instance). Returns (status, body).
    ``filaments``: re-resolved on every add so the outcome (applied/skipped) is reported."""
    reals = validate_paths([raw])
    if reals is None:
        return 400, {"error": "paths must be existing files under /exchange"}
    if not lock.acquire(blocking=False):
        return 409, {"error": "relaunch in progress"}
    try:
        if not running():
            return 409, {"error": "not running"}
        if child_session is None or session_dir(reals[0]) != child_session:
            return 400, {"error": "path not in the running session"}
        subprocess.run(["chown", "abc:abc", reals[0]])
        pre = check_preload(filaments) if filaments else None
        try:
            p = subprocess.Popen(
                ["s6-setuidgid", "abc", APPRUN, reals[0]],
                env=ENV,
                cwd="/config",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                rc = p.wait(timeout=ADD_TIMEOUT)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, signal.SIGKILL)  # whole group, not just the direct child
                p.wait()
                return 502, {"error": "handoff timed out"}
        except OSError as e:
            return 502, {"error": str(e)}
        if rc in (0, 255):
            return 202, {"mode": "handoff", **({"preload": pre} if pre else {})}
        return 502, {"error": f"handoff failed rc={rc}"}
    finally:
        lock.release()


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        print(f"{self.address_string()} {fmt % a}", flush=True)

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, health())
        elif self.path == "/filaments":
            token = current_token()
            if not token or not hmac.compare_digest(
                self.headers.get("X-Launcher-Token") or "", token
            ):
                return self._send(401, {"error": "bad token"})
            try:
                self._send(200, {"filaments": orca_preload.user_filaments()})
            except Exception as e:  # noqa: BLE001
                print(f"user filament scan failed: {e}", flush=True)
                self._send(200, {"filaments": []})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        token = current_token()
        if not token:
            print(
                "launcher: refusing POST: no ORCASLICER_LAUNCHER_TOKEN and no readable "
                f"{TOKEN_FILE} (the api creates it on first use; is /exchange shared with it?)",
                flush=True,
            )
            return self._send(403, {"error": "launcher token not configured"})
        if not hmac.compare_digest(self.headers.get("X-Launcher-Token") or "", token):
            return self._send(401, {"error": "bad token"})
        if self.path == "/stop":
            if not lock.acquire(blocking=False):
                return self._send(409, {"error": "relaunch in progress"})
            try:
                kill()
            finally:
                lock.release()
            return self._send(200, {"ok": True})
        if self.path == "/provision":
            try:
                return self._send(200, {"action": provision_tick()})
            except Exception as e:  # noqa: BLE001
                print(f"provision reload failed: {e}", flush=True)
                return self._send(500, {"error": "provision reload failed"})
        if self.path not in ("/open", "/chown", "/add"):
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/add":
                code, out = add_file(
                    body.get("path"), orca_preload.validate_spec(body.get("filaments"))
                )
                return self._send(code, out)
            if self.path == "/chown":
                raw = [body.get("path")]
            elif "paths" in body:
                raw = body["paths"]
            else:
                raw = [body.get("path")]
        except (ValueError, AttributeError):
            return self._send(400, {"error": "bad json"})
        reals = validate_paths(raw)
        if reals is None:
            return self._send(400, {"error": "paths must be existing files under /exchange"})
        if self.path == "/chown":
            subprocess.run(["chown", "abc:abc", reals[0]])
            return self._send(200, {"ok": True})
        if not lock.acquire(blocking=False):
            return self._send(409, {"error": "relaunch in progress"})
        out: dict = {}
        filaments = orca_preload.validate_spec(body.get("filaments"))
        printer_id = body.get("printer_id")
        if isinstance(printer_id, bool) or not (printer_id is None or isinstance(printer_id, int)):
            printer_id = None

        def work():
            try:
                out["pid"] = relaunch(reals, filaments, printer_id)
            except Exception as e:  # noqa: BLE001
                out["error"] = str(e)
                print(f"relaunch failed: {e}", flush=True)
            finally:
                lock.release()

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(timeout=1.0)  # report the pid when the old instance dies quickly
        if "error" in out:
            return self._send(500, {"error": out["error"]})
        self._send(202, {"pid": out.get("pid")})


def boot_autoconnect() -> None:
    """Orca autostarted with the container (no /open): same forwarders + auto-connect, for the
    first provisioned printer (the init hook already seeded the conf for it)."""
    try:
        PROXY.prepare(None, None)
        if not PROXY.target_ip():
            return
        end = time.time() + 180
        while time.time() < end and launch_gen == 0:
            out = subprocess.run(["pgrep", "-f", PATTERN], capture_output=True, text=True)
            if out.returncode == 0 and out.stdout.split():
                if launch_gen == 0:
                    start_autoconnect(int(out.stdout.split()[0]), 0)
                return
            time.sleep(1.0)
    except Exception as e:  # noqa: BLE001
        print(f"boot proxy setup failed: {e}", flush=True)


if __name__ == "__main__":
    threading.Thread(target=boot_autoconnect, daemon=True).start()
    threading.Thread(target=boot_provision_recheck, daemon=True).start()
    print("launcher listening on :3010", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 3010), H).serve_forever()
