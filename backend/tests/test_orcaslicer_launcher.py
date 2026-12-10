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
