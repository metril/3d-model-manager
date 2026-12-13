"""The Open Bamboo Networking plugin download: pinned release and sha256, https + GitHub hosts
only (checked on every redirect), size-capped, strictly unpacked, background and retried
sensibly."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import tarfile
import time
from pathlib import Path

import httpx
import pytest
import redis as redis_lib
import respx

from app.config import get_settings
from app.services import orcaslicer_plugin as op

REAL_ENSURE = op.ensure  # the autouse fixture stubs it for every other test

pytestmark = pytest.mark.usefixtures("data_dir", "redis_url")

URL = op.ASSET_URL
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1/x?sig=1"
LIB = "obn-linux-x64/lib/v02.03.00/"
FILES = {
    LIB + "libbambu_networking.so": b"net",
    LIB + "libBambuSource.so": b"src",
    LIB + "liblive555.so": b"live",
}
OTHER = {  # present in the real archive, never read
    "obn-linux-x64/install.sh": b"#!/bin/sh",
    "obn-linux-x64/lib/v02.09.02/libbambu_networking.so": b"other abi",
}


def make_tar(
    files: dict[str, bytes] | None = None, *, extra: list[tarfile.TarInfo] | None = None
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in {**OTHER, **(FILES if files is None else files)}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tf.addfile(info)
    return gzip.compress(buf.getvalue())


def pin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> bytes:
    """Make ``data`` the archive the code expects (the real digest is for the real file)."""
    monkeypatch.setattr(op, "ASSET_SHA256", hashlib.sha256(data).hexdigest())
    return data


def link(name: str, kind: bytes, target: str = "/etc/passwd") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, target
    return info


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "exchange"
    root.mkdir()
    monkeypatch.setenv("ORCASLICER_EXCHANGE_DIR", str(root))
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def rds(redis_url: str):
    c = redis_lib.Redis.from_url(redis_url)
    yield c
    c.close()


@respx.mock
async def test_installs_and_records_state(settings, monkeypatch):
    z = respx.get(URL).respond(302, headers={"location": CDN})
    cdn = respx.get(CDN).respond(200, content=pin(monkeypatch, make_tar()))
    assert (await op.status(settings))["state"] == "missing"
    await op.install(settings)
    for call in (z.calls.last, cdn.calls.last):  # nothing identifying beyond the app name
        assert "python" not in call.request.headers["User-Agent"].lower()
    d = op.plugin_dir(settings)
    assert {p.name for p in d.iterdir()} == set(op.REQUIRED_FILES)  # only the three libraries
    assert (d / "liblive555.so").read_bytes() == b"live"
    assert oct(d.parent.stat().st_mode & 0o777) == "0o700"
    st = await op.status(settings)
    assert st["state"] == "installed" and st["error"] is None
    assert st["version"] == "02.03.00.99" and st["name"] == "Open Bamboo Networking"
    assert st["source"] == "https://github.com/ClusterM/open-bamboo-networking"
    assert st["license"] == "AGPL-3.0" and st["release"] == "v2.4.1"
    assert [p.name for p in d.parent.iterdir()] == [op.dir_name()]  # no stage dirs left


def test_pinned_release_constants():
    assert op.ASSET_URL == (
        "https://github.com/ClusterM/open-bamboo-networking/releases/download/"
        "v2.4.1/obn-linux-x64.tar.gz"
    )
    assert op.ASSET_SHA256 == "c1c78d2c74fa2530779606d410729d740e775fd4f2f45d6719fc082ea7c632ef"


@respx.mock
async def test_wrong_checksum_is_refused_before_opening(settings, monkeypatch):
    respx.get(URL).respond(200, content=make_tar())  # valid archive, but not the pinned file
    opened = []
    real = tarfile.open
    monkeypatch.setattr(tarfile, "open", lambda *a, **k: opened.append(1) or real(*a, **k))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "checksum" in st["error"]
    assert not opened and not op.plugin_dir(settings).exists()


@respx.mock
async def test_old_bambu_plugin_directory_is_removed(settings, monkeypatch):
    prov = op.provision_dir(settings)
    for name in ("plugin-02.03.00.62", "plugin-01.10.01.01"):
        (prov / name).mkdir(parents=True)
        (prov / name / "libbambu_networking.so").write_bytes(b"bambu")
    (prov / "provision.json").write_text("{}")
    (prov / "notes").mkdir()
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar()))
    await op.install(settings)
    assert sorted(p.name for p in prov.iterdir()) == sorted(
        [op.dir_name(), "provision.json", "notes"]
    )


@respx.mock
@pytest.mark.parametrize(
    "host",
    ["objects.githubusercontent.com", "release-assets.githubusercontent.com", "github.com"],
)
async def test_follows_redirects_within_github(settings, monkeypatch, host):
    target = f"https://{host}/a/b.tar.gz"
    respx.get(URL).respond(302, headers={"location": target})
    respx.get(target).respond(200, content=pin(monkeypatch, make_tar()))
    await op.install(settings)
    assert (await op.status(settings))["state"] == "installed"


@respx.mock
@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example.com/x.tar.gz",  # off host
        "http://objects.githubusercontent.com/x.tar.gz",  # not https
        "https://githubusercontent.com.evil.example/x.tar.gz",  # suffix trick
        "https://evil-github.com/x.tar.gz",
        "https://user:pw@github.com/x.tar.gz",
        "https://github.com:8443/x.tar.gz",
        "https://raw.githubusercontent.com/x.tar.gz",  # a GitHub host we do not need
    ],
)
async def test_rejects_off_host_redirects_and_bad_urls(settings, monkeypatch, target):
    respx.get(URL).respond(302, headers={"location": target})
    evil = respx.get(target).respond(200, content=pin(monkeypatch, make_tar()))
    await op.install(settings)
    assert (await op.status(settings))["state"] == "error" and not evil.called
    assert not op.plugin_dir(settings).exists()


@respx.mock
async def test_redirect_loop_is_stopped(settings):
    respx.get(URL).respond(302, headers={"location": URL})
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "redirect" in st["error"]


@respx.mock
async def test_download_size_cap(settings, monkeypatch):
    monkeypatch.setattr(op, "MAX_DOWNLOAD_BYTES", 100)
    respx.get(URL).respond(200, content=make_tar({**FILES, "big": b"x" * 5000}))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "large" in st["error"]


@respx.mock
@pytest.mark.parametrize(
    "files, extra, why",
    [
        ({LIB + "libBambuSource.so": b"x"}, None, "lacks"),
        ({}, None, "lacks"),
        ({**FILES, LIB + "libBambuSource.so ": b"x"}, None, None),  # near-miss name: ignored
        (FILES, [link(LIB + "libbambu_networking.so", tarfile.SYMTYPE)], "unsafe"),  # duplicate
        (
            {k: v for k, v in FILES.items() if "networking" not in k},
            [link(LIB + "libbambu_networking.so", tarfile.SYMTYPE)],
            "unsafe",
        ),
        (
            {k: v for k, v in FILES.items() if "networking" not in k},
            [link(LIB + "libbambu_networking.so", tarfile.LNKTYPE)],
            "unsafe",
        ),
    ],
)
async def test_unsafe_or_incomplete_archives(settings, monkeypatch, files, extra, why):
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar(files, extra=extra)))
    await op.install(settings)
    st = await op.status(settings)
    if why is None:
        assert st["state"] == "installed"
        return
    assert st["state"] == "error" and why in st["error"]
    assert not op.plugin_dir(settings).exists()
    assert not any(p.name.startswith(".plugin-") for p in op.provision_dir(settings).iterdir())


@respx.mock
async def test_only_the_three_libraries_are_read(settings, monkeypatch):
    evil = {
        "../evil.so": b"x",
        "/abs.so": b"x",
        LIB + "sub/dir.so": b"x",
        "obn-linux-x64/lib/v02.03.00/network_plugins.json": b"{}",
    }
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar({**FILES, **evil})))
    await op.install(settings)
    assert {p.name for p in op.plugin_dir(settings).iterdir()} == set(op.REQUIRED_FILES)
    assert not (op.provision_dir(settings).parent / "evil.so").exists()


@respx.mock
async def test_member_and_stream_size_caps_and_garbage(settings, monkeypatch):
    respx.get(URL).respond(200, content=pin(monkeypatch, b"not an archive"))
    await op.install(settings)
    assert "archive" in (await op.status(settings))["error"]
    data = pin(monkeypatch, make_tar())
    respx.get(URL).respond(200, content=data)
    monkeypatch.setattr(op, "MAX_MEMBER_BYTES", 2)
    await op.install(settings)
    assert "unsafe" in (await op.status(settings))["error"]
    monkeypatch.setattr(op, "MAX_MEMBER_BYTES", 10**6)
    monkeypatch.setattr(op, "MAX_STREAM_BYTES", 10)
    await op.install(settings)
    assert "large" in (await op.status(settings))["error"]
    assert not op.plugin_dir(settings).exists()


@respx.mock
async def test_network_failure_is_an_error_state(settings):
    respx.get(URL).mock(side_effect=httpx.ConnectError("no route"))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "ConnectError" in st["error"]


@respx.mock
async def test_reinstall_replaces_the_directory(settings, monkeypatch):
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar()))
    await op.install(settings)
    respx.get(URL).respond(
        200, content=pin(monkeypatch, make_tar({**FILES, LIB + "liblive555.so": b"newer"}))
    )
    await op.install(settings)
    assert (op.plugin_dir(settings) / "liblive555.so").read_bytes() == b"newer"
    assert [p.name for p in op.provision_dir(settings).iterdir()] == [op.dir_name()]


async def _settle():
    for _ in range(100):
        if not op._tasks:
            return
        await asyncio.sleep(0.05)


@respx.mock
async def test_ensure_runs_in_background_and_retries_sensibly(settings, rds, monkeypatch):
    dl = respx.get(URL).respond(500)
    await REAL_ENSURE(settings)
    await _settle()
    assert (await op.status(settings))["state"] == "error"
    calls = dl.call_count
    await REAL_ENSURE(settings)  # failed a moment ago: not retried yet
    await _settle()
    assert dl.call_count == calls
    rec = json.loads(rds.get(op.STATE_KEY))
    rec["ts"] = time.time() - op.RETRY_AFTER_S - 1
    rds.set(op.STATE_KEY, json.dumps(rec))
    respx.get(URL).respond(200, content=pin(monkeypatch, make_tar()))
    await REAL_ENSURE(settings)  # the retry window passed
    await _settle()
    assert (await op.status(settings))["state"] == "installed"
    n = len(respx.calls)
    await REAL_ENSURE(settings)  # installed: nothing to do
    await REAL_ENSURE(settings, force=True)  # unless forced (Reinstall)
    await _settle()
    assert len(respx.calls) > n


@respx.mock
async def test_single_flight_across_workers(settings, rds, monkeypatch):
    dl = respx.get(URL).respond(200, content=pin(monkeypatch, make_tar()))
    rds.set(op.LOCK_KEY, "1", ex=60)  # another api worker is already downloading
    await REAL_ENSURE(settings, force=True)
    await _settle()
    assert not dl.called
