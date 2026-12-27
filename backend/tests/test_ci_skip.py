"""scripts/ci_skip.py decides when CI may skip tests, so it must never guess yes."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("ci_skip", ROOT / "scripts/ci_skip.py")
ci_skip = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_skip)

LOCK = {"version": "1.0.0", "packages": {"": {"version": "1.0.0"}, "x": {"version": "1.0.0"}}}
FILES = {
    ".release-please-manifest.json": '{".":"1.0.0"}',
    "CHANGELOG.md": "# Changelog\n",
    "README.md": "IMAGE_TAG=1.0.0\ntext\n",
    "slicer/pyproject.toml": 'version = "1.0.0"\ndep = "x==1.0.0"\n',
    "web/package-lock.json": json.dumps(LOCK),
    "app.py": "x = 1\n",
}
BUMP = {
    ".release-please-manifest.json": '{".":"1.1.0"}',
    "CHANGELOG.md": "# Changelog\n\n## 1.1.0\n",
    "README.md": "IMAGE_TAG=1.1.0\ntext\n",
    "slicer/pyproject.toml": 'version = "1.1.0"\ndep = "x==1.0.0"\n',
    "web/package-lock.json": json.dumps(
        {"version": "1.1.0", "packages": {"": {"version": "1.1.0"}, "x": {"version": "1.0.0"}}}
    ),
}


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *who, "commit", "-qm", "x"], cwd=repo, check=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _commit(tmp_path, FILES)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_a_release_bump_is_version_only(repo):
    _commit(repo, BUMP)
    assert ci_skip.version_only() is True


@pytest.mark.parametrize(
    "extra",
    [
        {"app.py": "x = 2\n"},
        {"new.py": ""},
        {"README.md": "IMAGE_TAG=1.1.0\nother\n"},
        {"README.md": "IMAGE_TAG=1.1.0\ntext\nmore\n"},
        {"slicer/pyproject.toml": 'version = "1.1.0"\ndep = "x==1.1.0"\n'},
        {"web/package-lock.json": json.dumps(LOCK).replace("1.0.0", "1.1.0")},
        {".release-please-manifest.json": '{".":"next"}'},
    ],
)
def test_anything_more_is_not(repo, extra):
    _commit(repo, BUMP | extra)
    assert ci_skip.version_only() is False


def test_no_version_change_is_not(repo):
    _commit(repo, {"CHANGELOG.md": "edited\n"})
    assert ci_skip.version_only() is False


def _jobs(conclusion="success", **override):
    out = []
    for suite, (prefix, count) in ci_skip.SUITES.items():
        names = [prefix] if count == 1 else [f"{prefix}{n}/{count})" for n in range(1, count + 1)]
        out += [{"name": n, "conclusion": override.get(suite, conclusion)} for n in names]
    return out


def _verified(monkeypatch, tmp_path, jobs, *, bump=False, parent=False):
    def answer(value):
        def check():
            if isinstance(value, Exception):
                raise value
            return value

        return check

    monkeypatch.setattr(ci_skip, "pull_request_jobs", answer(jobs))
    monkeypatch.setattr(ci_skip, "version_only", answer(bump))
    monkeypatch.setattr(ci_skip, "parent_passed", answer(parent))
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    ci_skip.main("verified")
    return {k: v == "true" for k, v in (line.split("=") for line in out.read_text().split())}


def test_only_suites_that_ran_and_passed_are_verified(monkeypatch, tmp_path):
    got = _verified(monkeypatch, tmp_path, _jobs(web="skipped", slicer="failure"))
    assert got == {
        "lint": True,
        "backend": True,
        "web": False,
        "extension": True,
        "slicer": False,
    }


def test_a_missing_shard_is_not_verified(monkeypatch, tmp_path):
    jobs = [j for j in _jobs() if "shard (8/" not in j["name"]]
    assert _verified(monkeypatch, tmp_path, jobs)["backend"] is False


@pytest.mark.parametrize(
    ("bump", "parent", "want"),
    [
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (True, RuntimeError(), False),
        (RuntimeError(), True, False),
    ],
)
def test_a_bump_counts_only_on_a_tested_parent(monkeypatch, tmp_path, bump, parent, want):
    got = _verified(monkeypatch, tmp_path, RuntimeError(), bump=bump, parent=parent)
    assert set(got.values()) == {want}


def test_a_pull_request_with_other_files_does_not_count(monkeypatch, repo):
    monkeypatch.setenv("GITHUB_SHA", "abc")
    pr = [{"head": {"sha": "h"}, "merge_commit_sha": "abc"}]
    answers = {"commits/abc/pulls": pr, "git/commits/h": {"tree": {"sha": "different"}}}
    monkeypatch.setattr(ci_skip, "_api", answers.__getitem__)
    assert ci_skip.pull_request_jobs() == []


def test_names_match_the_workflows():
    ci, release = (
        yaml.safe_load((ROOT / f".github/workflows/{f}.yml").read_text())["jobs"]
        for f in ("ci", "release")
    )
    for prefix, count in ci_skip.SUITES.values():
        (job,) = [j for j in ci.values() if j["name"].startswith(prefix)]
        assert len(job.get("strategy", {}).get("matrix", {}).get("shard", [1])) == count
    assert release["tests"]["name"] == ci_skip.GATE
    assert set(release["verified"]["outputs"]) == set(ci_skip.SUITES)


def test_every_release_please_file_is_known():
    config = json.loads((ROOT / "release-please-config.json").read_text())
    extra = {f["path"] for f in config["packages"]["."]["extra-files"]}
    known = ci_skip.TEXT_FILES | ci_skip.JSON_FILES | ci_skip.TOML_FILES
    assert extra == known - {ci_skip.MANIFEST}


def test_jobs_after_the_tests_survive_a_skipped_suite():
    """GitHub skips every job downstream of a skipped one unless its own ``if`` says
    otherwise, which would silently stop the images or the release files."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    before = {"verified", *jobs["tests"]["needs"]}
    after = set(jobs) - before - {"tests"}
    assert jobs["release-please"]["needs"] == "tests"
    for name in after:
        assert any(f in jobs[name]["if"] for f in ("!cancelled()", "always()")), name
