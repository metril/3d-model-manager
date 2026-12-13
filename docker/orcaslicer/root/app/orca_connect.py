"""Auto-connect OrcaSlicer's Device tab to the proxy printer (stdlib only; xdotool + a ctypes
strip grab drive the display).

Why: the Open Bamboo Networking plugin (like Bambu's) only connects a LAN printer once the
Device tab is shown, and Orca only shows it when someone clicks it. The plugin has no setting
that connects by itself, so we click the tab once after a launch.

What goes wrong with a plain "click the tab once" (all reproduced, see the tests):
- a user's pointer moves between xdotool's separate move and click invocations, so the click
  lands on the 3D canvas or misses; every pointer action is therefore ONE xdotool invocation,
  started only when the user's pointer has been idle for a moment, and the pointer is put back;
- a modal dialog (Orca's own "load these files as one object?" question after opening two
  files) swallows clicks on the main window, so nothing is attempted while any other window of
  Orca is on top, however long the user takes to answer;
- the result was never checked: the tab strip is re-read after every action and the action is
  retried (bounded) until the Device tab is really selected.

Safety rules (this runs against the user's live session):
- only right after a launch, never later, and only while the launched pid's main window exists;
- the Device tab is opened once it is verifiably selected, and the tab the user was on is
  restored afterwards, unless the user has switched tabs themselves meanwhile;
- nothing is clicked while any modal is up, or when the tab bar cannot be recognised.
"""

import os
import re
import subprocess
import time

MAIN_TITLE = r" - OrcaSlicer$"
WATCH = 75.0  # keep trying to connect for this long after launch
CONNECT_WAIT = 25.0
POLL = 0.2  # dialog polling while a launch is young (a window list is ~30 ms)
IDLE_FOR = 0.35  # the user's pointer must have stood still this long before we click
IDLE_MAX = 6.0  # ... but never wait longer than this for it
TRIES = 6  # verified attempts to open the Device tab
RETRY_MAX = 8.0  # longest pause between those attempts
DRAW_WAIT = 45.0  # an unrecognised tab bar is only given up on this long after launch
MAX_BLOCKED = 900.0  # a user who sits on a question dialog this long gets no auto-connect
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

    def pointer(self) -> tuple[int, int] | None:
        out = (self.run("xdotool", "getmouselocation", "--shell") or b"").decode(errors="ignore")
        m = dict(re.findall(r"^([XY])=(-?\d+)$", out, re.M))
        return (int(m["X"]), int(m["Y"])) if len(m) == 2 else None

    def active(self) -> int | None:
        out = (self.run("xdotool", "getactivewindow") or b"").strip()
        return int(out) if out.isdigit() else None

    def click(self, wid: int, x: int, y: int, restore: tuple[int, int] | None = None) -> bool:
        """Move, nudge and press in ONE xdotool run (nothing of the user's can slip in between
        for long), then put the pointer back. The toolkit ignores a click without prior motion,
        hence the nudge."""
        cmd = ["xdotool", "mousemove", "--window", str(wid), str(x), str(y), "sleep", "0.05"]
        cmd += ["mousemove_relative", "1", "1", "sleep", "0.05", "click", "1"]
        if restore:
            cmd += ["mousemove", str(restore[0]), str(restore[1])]
        return self.run(*cmd) is not None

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


def _teal(c: bytes) -> bool:
    """Orca's accent colour (the selected tab's fill): green and blue well above red. A hovered
    tab is filled grey, so a plain "differs from the background" test mistakes it for selected."""
    return c[1] - c[2] > 50 and c[0] - c[2] > 40


def tab_clusters(
    width: int, data: bytes, bpl: int, rows: int, y0: int = STRIP[0]
) -> tuple[list[tuple[int, int]], int | None]:
    """Left-to-right ``[(x0, x1)]`` clusters of icon/label ink in the tab row (Home, Prepare,
    Preview, Device, Project, Calibration, ...) and the index of the selected (teal) one, or
    ``([], None)``. Ink is whatever differs from the tab's own fill in the label rows, so the
    selected tab's teal fill and a hovered tab's grey fill never merge neighbouring tabs and
    the positions do not depend on the selection. ``data`` is a strip whose first row is
    window row ``y0``."""
    r0, r1 = TAB_ROWS
    ref_row = (EDGE_ROWS[0] + EDGE_ROWS[1]) // 2  # fill-or-background, the label rows' reference
    if y0 + rows <= r1 or y0 > EDGE_ROWS[0]:
        return [], None

    def px(x: int, y: int) -> bytes:
        o = (y - y0) * bpl + x * 4
        return data[o : o + 3]

    def differs(c: bytes, ref: bytes) -> bool:
        return sum(abs(a - b) for a, b in zip(c, ref, strict=True)) > 60

    ink = [
        any(differs(px(x, y), px(x, ref_row)) for y in range(r0, r1 + 1, 2)) for x in range(width)
    ]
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
    for i, (a, b) in enumerate(clusters[:6]):  # the slice/print pills further right are not tabs
        cols = range(a, b + 1)
        frac = sum(1 for x in cols if _teal(px(x, ref_row))) / len(cols)
        if frac > 0.6 and frac > best:
            best, sel = frac, i
    return clusters, sel


def _x_of(clusters: list[tuple[int, int]], i: int) -> int:
    a, b = clusters[i]
    return (a + b) // 2


# --- helpers over a running Orca -------------------------------------------------------------


def process_age(pid: int) -> float:
    try:
        return max(0.0, time.time() - os.stat(f"/proc/{pid}").st_ctime)
    except OSError:
        return 0.0


def alive(pid: int) -> bool:
    return os.path.isdir(f"/proc/{pid}")


def pointer_idle(xdo, sleep, clock) -> bool:
    """Wait (bounded) until the user's pointer has stood still for IDLE_FOR; True if it did."""
    t_end = clock() + IDLE_MAX
    while True:
        p = xdo.pointer()
        sleep(IDLE_FOR)
        if p is None or xdo.pointer() == p:
            return True
        if clock() >= t_end:
            return False


def autoconnect(
    pid: int,
    target_ip: str | None,
    connected,
    current,
    xdo: Xdo | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
    age=process_age,
) -> str:
    """Connect Orca (``pid``) to the proxy printer at ``target_ip`` by opening the Device tab.
    ``connected()`` is the forwarder's "MQTT is up" probe; ``current()`` is False once a newer
    launch superseded this one. Returns a short outcome string."""
    xdo = xdo or Xdo()
    # 1. the main window
    main = None
    end = clock() + WATCH + 60
    while clock() < end and current() and alive(pid):
        for wid in xdo.windows(pid, MAIN_TITLE):
            sz = xdo.size(wid)
            if sz and sz[0] >= MIN_W and sz[1] >= MIN_H:
                main = wid
                break
        if main:
            break
        sleep(POLL)
    if not main:
        return "no main window"
    t_end = clock() + WATCH
    st = {"opened": False, "tries": 0, "misses": 0}
    blocked = 0.0  # time spent waiting for the user to answer another dialog
    returned = False
    restore = None  # (cluster index to return to, strip clusters)
    prev = None  # last stable-scan signature
    t_open = 0.0
    why = "watched"

    def scan():
        shot = xdo.grab_strip(main)
        st["shot"] = bool(shot)
        if not shot:
            return [], None, None
        cl, sel = tab_clusters(shot[0], shot[2], shot[3], shot[1])
        return cl, sel, xdo.size(main)

    def press(x: int, y: int) -> None:
        pointer_idle(xdo, sleep, clock)
        xdo.click(main, x, y, restore=xdo.pointer())

    while clock() < t_end + min(blocked, MAX_BLOCKED) and current() and alive(pid):
        step = POLL if age(pid) < 45 else 1.0
        # another dialog of Orca on top (e.g. "load these files as one object?"): its answer is
        # the user's; clicks on the main window would be swallowed by it
        act = xdo.active()
        if act is not None and act != main and act in xdo.windows(pid, ".*"):
            blocked += step
            sleep(step)
            continue
        if not st["opened"] and target_ip:
            cl, sel, size = scan()
            sig = (tuple(cl), sel, size)
            if len(cl) > DEVICE and sig == prev:  # the same twice in a row: drawn and settled
                if sel == DEVICE:
                    # the user's own choice, or an earlier click of ours that landed late (then
                    # ``restore`` is set and we still go back)
                    st["opened"], t_open = True, clock()
                else:
                    if restore is None:
                        restore = (sel if sel is not None else PREPARE, cl)
                    st["tries"] += 1
                    press(_x_of(cl, DEVICE), 52)
                    sleep(0.5)
                    cl2, sel2, _ = scan()
                    if sel2 == DEVICE:
                        st["opened"], t_open = True, clock()
                    elif st["tries"] >= TRIES:
                        why, target_ip = f"Device tab not selected after {TRIES} tries", None
                    else:  # a busy UI (still loading the model) handles clicks late
                        sleep(min(2.0 ** st["tries"], RETRY_MAX))
                prev = None
            else:
                prev = sig
                if len(cl) <= DEVICE:  # still drawing (slow starts take a while), or unknown
                    st["misses"] += 1
                    if st["misses"] >= 15 and age(pid) > DRAW_WAIT:
                        why, target_ip = (
                            ("tab bar not recognised" if st["shot"] else "no screenshot"),
                            None,
                        )
        if st["opened"] and not returned and (connected() or clock() - t_open > CONNECT_WAIT):
            ok = connected()
            if restore:
                cl, sel, _ = scan()
                if sel == DEVICE and len(cl) > DEVICE:  # not if the user moved meanwhile
                    idx, _old = restore
                    for _ in range(TRIES):
                        press(_x_of(cl, idx), 52)
                        sleep(0.4)
                        cl, sel, _ = scan()
                        if sel != DEVICE:
                            break
            returned = True
            why = f"connected {age(pid):.0f} s after start" if ok else "connect timed out"
        if returned:
            break
        sleep(step)
    if why == "watched" and st["opened"] and not returned:
        why = "opened Device tab, never connected"
    return why
