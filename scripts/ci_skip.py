#!/usr/bin/env python3
"""Decide which test suites CI can skip because the result is already known.

``version-only``: true when the last commit changes nothing but the version
numbers and changelog that release-please writes (used by ci.yml).

``verified``: per suite, true when it already passed on exactly this tree, on the
pull request that was merged, or when the commit is version-only and the commit
before it passed (used by release.yml).

Anything that cannot be confirmed counts as "not known", so the tests run.
Results go to $GITHUB_OUTPUT. The checkout needs the parent commit (fetch-depth 2).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

MANIFEST = ".release-please-manifest.json"
# The files in release-please-config.json's extra-files, plus its own two.
TEXT_FILES = {MANIFEST, "README.md", "docs/install.md", ".env.example"}
JSON_FILES = {"web/package.json", "web/package-lock.json", "extension/manifest.json"}
TOML_FILES = {"slicer/pyproject.toml"}
CHANGELOG = "CHANGELOG.md"

# Suite -> (job name prefix in ci.yml, how many jobs it has).
SUITES = {
    "lint": ("Backend lint (ruff)", 1),
    "backend": ("Backend tests shard (", 8),
    "web": ("Web (lint + build + vitest)", 1),
    "extension": ("Extension tests (node:test)", 1),
    "slicer": ("Slicer wrapper tests (mocked CLI)", 1),
}
GATE = "All tests passed"  # release.yml's `tests` job


def _with_version(text: str, version: str) -> dict:
    data = json.loads(text)
    data["version"] = version
    if "" in data.get("packages", {}):
        data["packages"][""]["version"] = version
    return data


def only_version(path: str, before: str, after: str, old: str, new: str) -> bool:
    """Whether ``path`` differs only by the release's version number."""
    if path == CHANGELOG:
        return True
    if path in JSON_FILES:
        return _with_version(before, new) == json.loads(after)
    if path not in TEXT_FILES | TOML_FILES:
        return False
    a, b = before.splitlines(), after.splitlines()
    if len(a) != len(b):
        return False
    changed = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    if path in TOML_FILES:
        return changed == [(f'version = "{old}"', f'version = "{new}"')]
    return all(x.replace(old, new) == y for x, y in changed)


def passed(jobs: list[dict], prefix: str, count: int) -> bool:
    """Whether every job of a suite ran and succeeded (skipped does not count)."""
    mine = [j for j in jobs if j["name"].startswith(prefix)]
    return len(mine) == count and all(j["conclusion"] == "success" for j in mine)


def _run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _api(path: str) -> dict | list:
    return json.loads(_run("gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"))


def version_only() -> bool:
    changes = [
        line.split("\t", 1)
        for line in _run(
            "git", "diff", "--no-renames", "--name-status", "HEAD^1", "HEAD"
        ).splitlines()
    ]
    if any(status != "M" for status, _ in changes) or MANIFEST not in [p for _, p in changes]:
        return False

    def show(ref: str, path: str) -> str:
        return _run("git", "show", f"{ref}:{path}")

    old, new = (json.loads(show(ref, MANIFEST))["."] for ref in ("HEAD^1", "HEAD"))
    if not all(re.fullmatch(r"\d+\.\d+\.\d+", v) for v in (old, new)):
        return False
    return all(only_version(p, show("HEAD^1", p), show("HEAD", p), old, new) for _, p in changes)


def _jobs(workflow: str, sha: str, event: str) -> list[dict]:
    """Jobs of the newest run of ``workflow`` on ``sha``."""
    runs = _api(f"actions/workflows/{workflow}/runs?head_sha={sha}&event={event}")["workflow_runs"]
    if not runs:
        return []
    newest = max(runs, key=lambda r: r["id"])
    return _api(f"actions/runs/{newest['id']}/jobs?per_page=100")["jobs"]


def pull_request_jobs() -> list[dict]:
    """CI jobs of the merged pull request, if it had exactly this commit's files."""
    sha = os.environ["GITHUB_SHA"]
    tree = _run("git", "rev-parse", "HEAD^{tree}").strip()
    for pr in _api(f"commits/{sha}/pulls"):
        head = pr["head"]["sha"]
        if pr["merge_commit_sha"] == sha and _api(f"git/commits/{head}")["tree"]["sha"] == tree:
            return _jobs("ci.yml", head, "pull_request")
    return []


def parent_passed() -> bool:
    parent = _run("git", "rev-parse", "HEAD^1").strip()
    return passed(_jobs("release.yml", parent, "push"), GATE, 1)


def _known(check, default):
    """``check()``, or ``default`` (run the tests) when it cannot be answered."""
    try:
        return check()
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::{check.__name__}: {exc!r}")
        return default


def main(mode: str) -> None:
    if mode == "version-only":
        result = {"version_only": _known(version_only, False)}
    elif mode == "verified":
        jobs = _known(pull_request_jobs, [])
        bump = _known(version_only, False) and _known(parent_passed, False)
        result = {s: bump or passed(jobs, *spec) for s, spec in SUITES.items()}
    else:
        raise SystemExit(f"unknown mode: {mode}")
    lines = "".join(f"{k}={str(v).lower()}\n" for k, v in result.items())
    print(lines, end="")
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write(lines)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
