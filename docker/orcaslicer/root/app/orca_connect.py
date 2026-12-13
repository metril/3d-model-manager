"""Auto-connect OrcaSlicer's Device tab to the proxy printer, and dismiss the plugin's
"certificate has expired" dialog (stdlib only; xdotool + a ctypes strip grab drive the display).

Why: the Bambu network plugin only connects a LAN printer when the Device tab is first shown,
and without egress (production) it always raises a modal "The certificate has expired" about 8 s
after start: it downloads its application certificate from api.bambulab.com, which no conf key,
hosts entry or stub can satisfy (the answer is encrypted for the plugin; checked: refused
connection, unknown CA and an empty 200 all still raise the dialog).

Safety rules (this runs against the user's live session):
- only right after a launch, never later, and only while the launched pid's main window exists;
- the dialog is dismissed only when Orca's own log for that pid says ``cert_expired`` AND a window
  named exactly "Orca Slicer info" of that pid exists: one click on its OK button, no keystrokes;
- the Device tab is clicked once, and the tab that was selected is restored as soon as the
  forwarder sees the MQTT connection (or after a timeout);
- nothing is clicked while any modal is up, or when the tab bar cannot be recognised.
"""

import glob
import os
import re
import subprocess
import time

LOG_DIR = "/config/.config/OrcaSlicer/log"
MODAL_TITLE = "Orca Slicer info"
MAIN_TITLE = r" - OrcaSlicer$"
SETTLE = 14.0  # the plugin's dialog shows ~8 s after start; click the tab only after this
WATCH = 75.0  # keep watching for the dialog this long after launch
CONNECT_WAIT = 25.0
MIN_W, MIN_H = 400, 300
STRIP = (36, 70)  # window rows holding the tab bar (grabbed alone: the 3D canvas must stay out)
XGRAB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "orca_xgrab.py")
TAB_ROWS = (44, 60)  # window-relative rows scanned for tab icons and labels
EDGE_ROWS = (37, 41)  # rows that only a selected (filled) tab covers
GAP = 24  # px between ink columns that still belong to one tab
HOME, PREPARE, DEVICE = 0, 1, 3  # cluster indexes in the tab bar


class Xdo:
    """xdotool and orca_xgrab as the unprivileged user that owns the display session."""

    def __init__(self, env: dict | None = None, user: str = "abc") -> None:
        self.env = env or {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "DISPLAY": ":0",
            "HOME": "/config",
            "LC_ALL": "C",
        }
        self.prefix = ["s6-setuidgid", user]

    def run(self, *args, timeout: float = 8.0) -> bytes | None:
        try:
            r = subprocess.run(
                [*self.prefix, *args],
                env=self.env,
                capture_output=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    def windows(self, pid: int, name_regex: str) -> list[int]:
        out = self.run("xdotool", "search", "--all", "--pid", str(pid), "--name", name_regex)
        return [int(x) for x in (out or b"").split() if x.isdigit()]

    def size(self, wid: int) -> tuple[int, int] | None:
        out = (self.run("xdotool", "getwindowgeometry", "--shell", str(wid)) or b"").decode(
            errors="ignore"
        )
        m = dict(re.findall(r"^(WIDTH|HEIGHT)=(\d+)$", out, re.M))
        return (int(m["WIDTH"]), int(m["HEIGHT"])) if len(m) == 2 else None

    def click(self, wid: int, x: int, y: int) -> bool:
        # Motion first, then the press: the toolkit ignores a click without a prior pointer move.
        steps = (
            ("xdotool", "mousemove", "--window", str(wid), str(x), str(y)),
            ("xdotool", "mousemove_relative", "1", "1"),
            ("xdotool", "click", "1"),
        )
        for i, s in enumerate(steps):
            if self.run(*s) is None:
                return False
            if i < 2:
                time.sleep(0.3)
        return True

    def grab_strip(
        self, wid: int, y0: int = STRIP[0], y1: int = STRIP[1]
    ) -> tuple[int, int, bytes, int] | None:
        """(width, rows, BGRA bytes, bytes_per_line) of window rows y0..y1 (see orca_xgrab)."""
        d = self.run("python3", XGRAB, str(wid), str(y0), str(y1), timeout=15.0)
        if not d or b"\n" not in d:
            return None
        head, _, data = d.partition(b"\n")
        try:
            w, h, bpl = (int(v) for v in head.split())
        except ValueError:
            return None
        return (w, h, data, bpl) if len(data) >= bpl * h else None


# --- tab bar recognition -------------------------------------------------------------------


def tab_clusters(
    width: int, data: bytes, bpl: int, rows: int, y0: int = STRIP[0]
) -> tuple[list[tuple[int, int]], int | None]:
    """Left-to-right ``[(x0, x1)]`` clusters of ink in the tab row (Home, Prepare, Preview,
    Device, ...) and the index of the selected (filled) one, or ``([], None)``. ``data`` is a
    strip whose first row is window row ``y0``."""
    r0, r1 = TAB_ROWS
    if y0 + rows <= r1 or y0 > EDGE_ROWS[0]:
        return [], None

    def px(x: int, y: int) -> bytes:
        o = (y - y0) * bpl + x * 4
        return data[o : o + 3]

    # background = the most common colour of the scanned band
    counts: dict = {}
    for y in range(r0, r1 + 1, 4):
        for x in range(0, width, 3):
            c = px(x, y)
            counts[c] = counts.get(c, 0) + 1
    bg = max(counts, key=counts.get)

    def differs(c: bytes) -> bool:
        return sum(abs(a - b) for a, b in zip(c, bg, strict=True)) > 60

    ink = [any(differs(px(x, y)) for y in range(r0, r1 + 1, 2)) for x in range(width)]
    clusters: list[list[int]] = []
    last = -(10**9)
    for x, v in enumerate(ink):
        if not v:
            continue
        if x - last > GAP or not clusters:
            clusters.append([x, x])
        else:
            clusters[-1][1] = x
        last = x
    clusters = [(c[0], c[1]) for c in clusters if c[1] - c[0] >= 5]
    sel = None
    best = 0.0
    e0, e1 = EDGE_ROWS
    for i, (a, b) in enumerate(clusters[:5]):  # the slice/print pills further right are not tabs
        cols = range(a, b + 1)
        covered = sum(1 for x in cols if any(differs(px(x, y)) for y in range(e0, e1 + 1)))
        frac = covered / len(cols)
        if frac > 0.6 and frac > best:
            best, sel = frac, i
    if sel == 0 and clusters and clusters[0][1] - clusters[0][0] > 100:
        # Prepare selected: its fill touches the Home icon and the two clusters merge
        a, b = clusters[0]
        clusters[0:1] = [(a, a + 16), (a + 34, b)]
        sel = 1
    return clusters, sel


def _x_of(clusters: list[tuple[int, int]], i: int) -> int:
    a, b = clusters[i]
    return (a + b) // 2


# --- helpers over a running Orca -------------------------------------------------------------


def log_says_cert_expired(pid: int, log_dir: str = LOG_DIR) -> bool:
    for path in glob.glob(os.path.join(log_dir, f"debug_*_{pid}.log*")):
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 512 * 1024))
                if b"process_network_msg, cert_expired" in f.read():
                    return True
        except OSError:
            continue
    return False


def process_age(pid: int) -> float:
    try:
        return max(0.0, time.time() - os.stat(f"/proc/{pid}").st_ctime)
    except OSError:
        return 0.0


def alive(pid: int) -> bool:
    return os.path.isdir(f"/proc/{pid}")


def autoconnect(
    pid: int,
    target_ip: str | None,
    connected,
    current,
    xdo: Xdo | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
    age=process_age,
    log_dir: str = LOG_DIR,
) -> str:
    """Connect Orca (``pid``) to the proxy printer at ``target_ip`` and dismiss the plugin's
    certificate dialog. ``connected()`` is the forwarder's "MQTT is up" probe; ``current()``
    is False once a newer launch superseded this one. Returns a short outcome string."""
    xdo = xdo or Xdo()
    t_end = clock() + WATCH
    # 1. the main window
    main = None
    while clock() < t_end + 60 and current() and alive(pid):
        for wid in xdo.windows(pid, MAIN_TITLE):
            sz = xdo.size(wid)
            if sz and sz[0] >= MIN_W and sz[1] >= MIN_H:
                main = wid
                break
        if main:
            break
        sleep(1.0)
    if not main:
        return "no main window"
    t_end = clock() + WATCH - min(age(pid), WATCH - 20)
    misses = 0
    clicked = False
    returned = False
    dismissed = False
    restore = None  # (cluster index to restore, tab x positions)
    t_click = 0.0
    why = "watched"
    while clock() < t_end and current() and alive(pid):
        modals = xdo.windows(pid, f"^{re.escape(MODAL_TITLE)}$")
        if modals:
            if log_says_cert_expired(pid, log_dir):
                for wid in modals:
                    sz = xdo.size(wid)
                    if sz and xdo.click(wid, sz[0] - 61, sz[1] - 27):
                        dismissed = True
                        sleep(1.5)
            sleep(1.0)  # an unrecognised dialog is left alone, and so is everything under it
            continue
        if not clicked and target_ip and (age(pid) >= SETTLE or dismissed):
            shot = xdo.grab_strip(main)
            clusters, sel = tab_clusters(shot[0], shot[2], shot[3], shot[1]) if shot else ([], None)
            if len(clusters) > DEVICE:
                restore = (sel if sel is not None else PREPARE, clusters)
                clicked = xdo.click(main, _x_of(clusters, DEVICE), 52)
                t_click = clock()
                if not clicked:
                    why, target_ip = "click failed", None
            else:  # the window may still be drawing: retry a few times, then leave the UI alone
                misses += 1
                if misses >= 6:
                    why, target_ip = ("tab bar not recognised" if shot else "no screenshot"), None
        if clicked and not returned and (connected() or clock() - t_click > CONNECT_WAIT):
            ok = connected()
            idx, clusters = restore
            if idx != DEVICE and idx < len(clusters):
                xdo.click(main, _x_of(clusters, idx), 52)
            returned = True
            why = "connected" if ok else "connect timed out"
        if returned and (dismissed or age(pid) > SETTLE + 20):
            break
        sleep(1.0)
    return why
