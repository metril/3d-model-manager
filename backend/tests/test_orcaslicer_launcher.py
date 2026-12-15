"""Launcher (docker/orcaslicer/root/app/launcher.py) health + crash tracking, subprocess stubbed."""

import importlib.util
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[2] / "docker/orcaslicer/root/app/launcher.py"


class FakeProc:
    def __init__(self, rc: int, pid: int = 4242) -> None:
        self.pid = pid
        self._rc = rc

    def wait(self) -> int:
        return self._rc


@pytest.fixture
def launcher():
    spec = importlib.util.spec_from_file_location("orcaslicer_launcher", LAUNCHER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.running = lambda: False
    return mod


def test_health_idle_before_any_launch(launcher) -> None:
    h = launcher.health()
    assert h["last_exit"] is None
    assert h["crashed"] is False
    assert h["orcaslicer_running"] is False


def test_nonzero_exit_is_a_crash(launcher) -> None:
    launcher.child_pid = 4242
    launcher.watch(FakeProc(139))
    h = launcher.health()
    assert (h["last_exit"], h["crashed"]) == (139, True)


def test_clean_exit_is_not_a_crash(launcher) -> None:
    launcher.child_pid = 4242
    launcher.watch(FakeProc(0))
    assert launcher.health()["crashed"] is False


def test_stop_by_us_is_not_a_crash(launcher, monkeypatch) -> None:
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: None)
    launcher.child_pid = 4242
    launcher.kill(grace=0)
    launcher.watch(FakeProc(-15))
    h = launcher.health()
    assert (h["last_exit"], h["crashed"]) == (-15, False)
    assert launcher.stopped_pids == set()  # pruned once the watcher recorded the exit


def test_stale_child_exit_is_ignored(launcher) -> None:
    launcher.child_pid = 5000
    launcher.watch(FakeProc(1, pid=4242))
    assert launcher.health()["last_exit"] is None


def test_current_token_env_wins_then_file_then_empty(launcher, tmp_path) -> None:
    launcher.TOKEN_FILE = str(tmp_path / ".launcher-token")
    launcher.TOKEN = ""
    assert launcher.current_token() == ""  # nothing anywhere -> POSTs are refused
    (tmp_path / ".launcher-token").write_text("from-file\n")
    assert launcher.current_token() == "from-file"
    launcher.TOKEN = "from-env"
    assert launcher.current_token() == "from-env"


@pytest.fixture
def exroot(launcher, tmp_path, monkeypatch):
    root = tmp_path / "exchange"
    (root / "tok" / "in").mkdir(parents=True)
    # realpath of tmp_path may differ; use the resolved root
    monkeypatch.setattr(launcher, "ROOT", str(root.resolve()))
    return root.resolve()


def test_validate_paths(launcher, exroot) -> None:
    a, b = exroot / "tok/in/a.stl", exroot / "tok/in/b.stl"
    a.write_text("x")
    b.write_text("x")
    other = exroot / "tok/c.stl"
    other.write_text("x")
    assert launcher.validate_paths([str(a), str(b)]) == [str(a), str(b)]
    assert launcher.validate_paths([str(a), str(other)]) is None  # different dirs
    assert launcher.validate_paths([]) is None
    assert launcher.validate_paths([str(exroot / "tok/in/missing.stl")]) is None
    assert launcher.validate_paths(["/etc/passwd"]) is None
    assert launcher.validate_paths([str(a)] * (launcher.MAX_PATHS + 1)) is None
    assert launcher.validate_paths("nope") is None


def test_relaunch_passes_all_paths_and_sets_folders(launcher, exroot, monkeypatch) -> None:
    import json

    a, b = exroot / "tok/in/a.stl", exroot / "tok/in/b.stl"
    a.write_text("x")
    b.write_text("x")
    conf = exroot / "OrcaSlicer.conf"
    conf.write_text("{}")
    monkeypatch.setattr(launcher, "CONF", str(conf))
    monkeypatch.setattr(launcher, "kill", lambda *a, **k: None)
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: None)
    seen = {}

    def popen(argv, **kw):
        seen["argv"] = argv
        return FakeProc(0)

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(
        launcher.threading, "Thread", lambda **k: type("T", (), {"start": lambda s: None})()
    )
    launcher.relaunch([str(a), str(b)])
    assert seen["argv"][-2:] == [str(a), str(b)]
    c = json.loads(conf.read_text())
    for sec in ("app", "recent"):
        assert c[sec]["last_opened_folder"] == str(exroot / "tok/in")
        assert c[sec]["last_export_path"] == str(exroot / "tok")


def test_prepare_session_enables_single_instance(launcher, exroot, monkeypatch) -> None:
    import json

    a = exroot / "tok/in/a.stl"
    a.write_text("x")
    conf = exroot / "OrcaSlicer.conf"
    conf.write_text("{}")
    monkeypatch.setattr(launcher, "CONF", str(conf))
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: None)
    launcher.prepare_session([str(a)])
    assert json.loads(conf.read_text())["app"]["single_instance"] is True


@pytest.fixture
def addenv(launcher, exroot, monkeypatch):
    f = exroot / "tok/in/b.stl"
    f.write_text("x")
    launcher.child_session = str(exroot / "tok")
    launcher.running = lambda: True
    calls = []
    rc = {"v": 255}

    kills = []

    def run(argv, **kw):
        calls.append(argv)

    class P:
        pid = 4242

        def __init__(self, argv, **kw):
            calls.append(argv)
            self.kw = kw
            calls.append(kw)

        def wait(self, timeout=None):
            if rc["v"] == "timeout" and timeout is not None:
                raise launcher.subprocess.TimeoutExpired("x", timeout)
            return 0 if rc["v"] == "timeout" else rc["v"]

    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher.subprocess, "Popen", P)
    monkeypatch.setattr(launcher.os, "killpg", lambda pid, sig: kills.append((pid, sig)))
    rc["kills"] = kills
    return f, calls, rc


def test_add_handoff_rc_255_and_0(launcher, addenv) -> None:
    f, calls, rc = addenv
    assert launcher.add_file(str(f)) == (202, {"mode": "handoff"})
    assert calls[0] == ["chown", "abc:abc", str(f)]
    assert calls[1][-2:] == [launcher.APPRUN, str(f)]
    assert calls[2]["start_new_session"] is True
    rc["v"] = 0
    assert launcher.add_file(str(f)) == (202, {"mode": "handoff"})
    assert not launcher.lock.locked()


def test_add_failures(launcher, addenv, exroot) -> None:
    f, _, rc = addenv
    rc["v"] = 1
    assert launcher.add_file(str(f))[0] == 502
    rc["v"] = "timeout"
    assert launcher.add_file(str(f))[0] == 502
    assert rc["kills"] == [(4242, launcher.signal.SIGKILL)]  # whole process group
    assert not launcher.lock.locked()


def test_add_validation_not_running_and_wrong_session(launcher, addenv, exroot) -> None:
    f, calls, _ = addenv
    assert launcher.add_file("/etc/passwd")[0] == 400
    assert launcher.add_file(None)[0] == 400
    other = exroot / "other/in/c.stl"
    other.parent.mkdir(parents=True)
    other.write_text("x")
    assert launcher.add_file(str(other))[0] == 400  # not the running session
    launcher.running = lambda: False
    assert launcher.add_file(str(f)) == (409, {"error": "not running"})
    launcher.running = lambda: True
    launcher.lock.acquire()
    try:
        assert launcher.add_file(str(f))[0] == 409  # relaunch in progress
    finally:
        launcher.lock.release()
    assert calls == []


def _preload_env(launcher, exroot, monkeypatch, conf_obj):
    import json

    a = exroot / "tok/in/a.stl"
    a.write_text("x")
    conf = exroot / "OrcaSlicer.conf"
    conf.write_text(json.dumps(conf_obj))
    monkeypatch.setattr(launcher, "CONF", str(conf))
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: None)
    return a, conf


FIL = {
    "printer_model": "A1 mini",
    "nozzle_mm": 0.4,
    "slots": [{"slot": 0, "tray_info_idx": "GFL99", "material": "PLA", "color": "#161616"}],
}


def test_prepare_session_preloads_filaments(launcher, exroot, monkeypatch) -> None:
    import json

    a, conf = _preload_env(launcher, exroot, monkeypatch, {})
    seen = {}

    def fake_apply(c, spec, *rest):
        seen["spec"] = spec
        c["presets"] = {"machine": "m"}
        return True

    monkeypatch.setattr(launcher.orca_preload, "apply", fake_apply)
    launcher.prepare_session([str(a)], launcher.orca_preload.validate_spec(FIL))
    c = json.loads(conf.read_text())
    assert c["presets"]["machine"] == "m" and c["app"]["single_instance"] is True
    assert seen["spec"]["slots"][0]["color"] == "#161616"


def test_preload_failure_never_blocks_open(launcher, exroot, monkeypatch) -> None:
    import json

    a, conf = _preload_env(launcher, exroot, monkeypatch, {"keep": 1})

    def boom(c, spec, *rest):
        c["half"] = True  # a partial mutation must not leak
        raise RuntimeError("boom")

    monkeypatch.setattr(launcher.orca_preload, "apply", boom)
    launcher.prepare_session([str(a)], launcher.orca_preload.validate_spec(FIL))
    c = json.loads(conf.read_text())
    assert "half" not in c and c["keep"] == 1 and c["app"]["single_instance"] is True


def test_prepare_session_without_filaments_is_unchanged(launcher, exroot, monkeypatch) -> None:
    import json

    a, conf = _preload_env(launcher, exroot, monkeypatch, {})
    monkeypatch.setattr(launcher.orca_preload, "apply", lambda *a, **k: pytest.fail("called"))
    launcher.prepare_session([str(a)])
    assert "presets" not in json.loads(conf.read_text())


def test_open_handler_validates_filaments_from_body(launcher, exroot, monkeypatch) -> None:
    """Old api (no field), junk field and a good field all reach relaunch correctly."""
    import io
    import json

    a = exroot / "tok/in/a.stl"
    a.write_text("x")
    launcher.TOKEN = "t"
    got = []
    monkeypatch.setattr(
        launcher, "relaunch", lambda paths, fil=None, pid=None: got.append(fil) or 1
    )

    class Req(launcher.H):
        def __init__(self, body):
            data = json.dumps(body).encode()
            self.rfile = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data)), "X-Launcher-Token": "t"}
            self.path = "/open"
            self.wfile = io.BytesIO()
            self.sent = None

        def _send(self, code, body):
            self.sent = code

    for extra in ({}, {"filaments": "junk"}, {"filaments": FIL}):
        r = Req({"paths": [str(a)], **extra})
        r.do_POST()
        assert r.sent == 202
    assert got[0] is None and got[1] is None and got[2]["slots"][0]["slot"] == 0


def test_open_passes_printer_id_and_health_has_proxy(launcher, exroot, monkeypatch) -> None:
    import io
    import json

    assert launcher.health()["proxy"] == {
        "enabled": False,
        "plugin_version": None,
        "printers": 0,
        "connected": False,
        "pending_restart": False,
        "provision_sig": None,
    }
    a = exroot / "tok/in/a.stl"
    a.write_text("x")
    launcher.TOKEN = "t"
    got = []
    monkeypatch.setattr(
        launcher, "relaunch", lambda paths, fil=None, pid=None: got.append(pid) or 1
    )

    class Req(launcher.H):
        def __init__(self, body):
            data = json.dumps(body).encode()
            self.rfile = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data)), "X-Launcher-Token": "t"}
            self.path = "/open"
            self.wfile = io.BytesIO()
            self.sent = None

        def _send(self, code, body):
            self.sent = code

    for extra in ({"printer_id": 7}, {"printer_id": True}, {"printer_id": "x"}, {}):
        assert Req({"paths": [str(a)], **extra}).do_POST() is None
    assert got == [7, None, None, None]
