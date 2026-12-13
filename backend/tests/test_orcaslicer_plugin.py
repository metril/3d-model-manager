"""Bambu's Linux network plugin download: pinned, https + bblmw.com only, size-capped, safely
unpacked, background and retried sensibly."""

from __future__ import annotations

import asyncio
import io
import json
import stat
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import redis as redis_lib
import respx

from app.config import get_settings
from app.services import orcaslicer_plugin as op

REAL_ENSURE = op.ensure  # the autouse fixture stubs it for every other test

pytestmark = pytest.mark.usefixtures("data_dir", "redis_url")

CDN = "https://public-cdn.bblmw.com/upgrade/studio/plugins/02.03.00.62/abc/linux_02.03.00.62.zip"
FILES = {
    "libbambu_networking.so": b"net",
    "libBambuSource.so": b"src",
    "liblive555.so": b"live",
    "libagora_rtc_sdk.so": b"agora",
}


def make_zip(files: dict[str, bytes] | None = None, *, symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in (FILES if files is None else files).items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
    return buf.getvalue()


def manifest(url: str = CDN, version: str = "02.03.00.62") -> dict:
    return {
        "message": "success",
        "resources": [
            {"type": "slicer/plugins/cloud", "version": version, "url": url, "force_update": False}
        ],
    }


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


def mock_manifest(**kw):
    return respx.get(op.MANIFEST_URL).respond(200, json=manifest(**kw))


@respx.mock
async def test_installs_and_records_state(settings):
    m = mock_manifest()
    z = respx.get(CDN).respond(200, content=make_zip())
    assert (await op.status(settings))["state"] == "missing"
    await op.install(settings)
    assert m.calls.last.request.headers["X-BBL-OS-Type"] == "linux"
    for call in (m.calls.last, z.calls.last):  # generic client: nothing identifying
        ua = call.request.headers["User-Agent"]
        assert "tdmm" not in ua.lower() and "python" not in ua.lower()
    assert "X-BBL-OS-Type" not in z.calls.last.request.headers
    d = op.plugin_dir(settings)
    assert {p.name for p in d.iterdir()} == set(FILES)
    assert (d / "liblive555.so").read_bytes() == b"live"
    assert oct(d.parent.stat().st_mode & 0o777) == "0o700"
    assert (await op.status(settings)) == {
        "state": "installed",
        "version": "02.03.00.62",
        "error": None,
    }
    # no stage dirs left behind
    assert [p.name for p in d.parent.iterdir()] == [op.dir_name()]


@respx.mock
async def test_follows_redirects_only_within_bblmw(settings):
    mock_manifest()
    respx.get(CDN).respond(302, headers={"location": "https://other-cdn.bblmw.com/x.zip"})
    respx.get("https://other-cdn.bblmw.com/x.zip").respond(200, content=make_zip())
    await op.install(settings)
    assert (await op.status(settings))["state"] == "installed"


@respx.mock
@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example.com/x.zip",  # off host
        "http://public-cdn.bblmw.com/x.zip",  # not https
        "https://bblmw.com.evil.example/x.zip",  # suffix trick
        "https://user:pw@public-cdn.bblmw.com/x.zip",
    ],
)
async def test_rejects_off_host_redirects_and_bad_urls(settings, target):
    mock_manifest()
    respx.get(CDN).respond(302, headers={"location": target})
    evil = respx.get(target).respond(200, content=make_zip())
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and not evil.called
    assert not op.plugin_dir(settings).exists()


@respx.mock
@pytest.mark.parametrize(
    "url", ["http://public-cdn.bblmw.com/a.zip", "https://evil.example.com/a.zip"]
)
async def test_rejects_manifest_pointing_off_host(settings, url):
    mock_manifest(url=url)
    hit = respx.get(url).respond(200, content=make_zip())
    await op.install(settings)
    assert (await op.status(settings))["state"] == "error" and not hit.called


@respx.mock
async def test_version_is_pinned(settings):
    mock_manifest(version="02.03.00.70")
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "02.03.00.62" in st["error"] and "02.03.00.70" in st["error"]


@respx.mock
async def test_download_size_cap(settings, monkeypatch):
    monkeypatch.setattr(op, "MAX_DOWNLOAD_BYTES", 100)
    mock_manifest()
    respx.get(CDN).respond(200, content=make_zip({**FILES, "big.so": b"x" * 5000}))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "large" in st["error"]


@respx.mock
@pytest.mark.parametrize(
    "files, kw, why",
    [
        ({**FILES, "../evil.so": b"x"}, {}, "unsafe"),
        ({**FILES, "sub/dir.so": b"x"}, {}, "unsafe"),
        ({**FILES, "/abs.so": b"x"}, {}, "unsafe"),
        (FILES, {"symlink": "link.so"}, "unsafe"),
        ({"libBambuSource.so": b"x"}, {}, "lacks"),
        ({}, {}, "unexpected"),
    ],
)
async def test_unsafe_or_incomplete_archives(settings, files, kw, why):
    mock_manifest()
    respx.get(CDN).respond(200, content=make_zip(files, **kw))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and why in st["error"]
    assert not op.plugin_dir(settings).exists()
    assert not any(p.name.startswith(".plugin-") for p in op.provision_dir(settings).iterdir())


@respx.mock
async def test_unpacked_size_cap_and_not_a_zip(settings, monkeypatch):
    mock_manifest()
    respx.get(CDN).respond(200, content=b"not a zip")
    await op.install(settings)
    assert "zip" in (await op.status(settings))["error"]
    monkeypatch.setattr(op, "MAX_UNPACKED_BYTES", 10)
    respx.get(CDN).respond(200, content=make_zip())
    await op.install(settings)
    assert "large" in (await op.status(settings))["error"]


@respx.mock
async def test_network_failure_is_an_error_state(settings):
    respx.get(op.MANIFEST_URL).mock(side_effect=httpx.ConnectError("no route"))
    await op.install(settings)
    st = await op.status(settings)
    assert st["state"] == "error" and "ConnectError" in st["error"]


@respx.mock
async def test_reinstall_replaces_the_directory(settings):
    mock_manifest()
    respx.get(CDN).respond(200, content=make_zip())
    await op.install(settings)
    respx.get(CDN).respond(200, content=make_zip({**FILES, "liblive555.so": b"newer"}))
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
    mock_manifest()
    dl = respx.get(CDN).respond(500)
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
    respx.get(CDN).respond(200, content=make_zip())
    await REAL_ENSURE(settings)  # the retry window passed
    await _settle()
    assert (await op.status(settings))["state"] == "installed"
    n = len(respx.calls)
    await REAL_ENSURE(settings)  # installed: nothing to do
    await REAL_ENSURE(settings, force=True)  # unless forced (Reinstall)
    await _settle()
    assert len(respx.calls) > n


@respx.mock
async def test_single_flight_across_workers(settings, rds):
    mock_manifest()
    dl = respx.get(CDN).respond(200, content=make_zip())
    rds.set(op.LOCK_KEY, "1", ex=60)  # another api worker is already downloading
    await REAL_ENSURE(settings, force=True)
    await _settle()
    assert not dl.called
