"""Download the Open Bamboo Networking plugin for the OrcaSlicer sidecar.

OrcaSlicer talks to a (proxy) printer through a "Bambu network plugin". We use the open-source
Open Bamboo Networking plugin (AGPL-3.0, https://github.com/ClusterM/open-bamboo-networking)
instead of Bambu's closed one. It is never in git or in our images: the api fetches the pinned
release into ``<exchange>/.provision/plugin-<version>/`` and the sidecar's launcher installs
it from there.

Hardening, because this downloads native code that a root launcher later copies: the release
and the file's sha256 are pinned (the hash is checked before the archive is opened); every
request and redirect must be https on a GitHub host; redirects are followed by hand and
re-checked; the download is size-capped; only three exact member names are read out of the
archive (regular files, size-capped) and written flat. The download runs in the background
(``ensure``), single-flight across api workers (Redis lock) and is retried at most every
``RETRY_AFTER_S`` after a failure.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.services.events import publish_event
from app.services.redis_pool import get_async_redis

log = logging.getLogger(__name__)

PLUGIN_NAME = "Open Bamboo Networking"
PLUGIN_RELEASE = "v2.4.1"
# The version string OrcaSlicer selects the plugin file by (``libbambu_networking_<it>.so``).
# It is the ABI Orca 2.4 expects (02.03.00) plus the ".99" suffix the plugin's own installer uses.
PLUGIN_VERSION = "02.03.00.99"
PLUGIN_SOURCE = "https://github.com/ClusterM/open-bamboo-networking"
PLUGIN_LICENSE = "AGPL-3.0"
ASSET_URL = f"{PLUGIN_SOURCE}/releases/download/{PLUGIN_RELEASE}/obn-linux-x64.tar.gz"
# GitHub's own digest for the release asset (``gh api`` / the releases API), checked by hand.
ASSET_SHA256 = "c1c78d2c74fa2530779606d410729d740e775fd4f2f45d6719fc082ea7c632ef"
HOSTS = frozenset(
    {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
)
# Generic client headers: nothing identifying about this installation.
CLIENT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
    "Accept": "application/octet-stream",
}
# Member of the archive -> file name written into the plugin dir.
_LIB = "obn-linux-x64/lib/v02.03.00/"
MEMBERS = {
    _LIB + "libbambu_networking.so": "libbambu_networking.so",
    _LIB + "libBambuSource.so": "libBambuSource.so",
    _LIB + "liblive555.so": "liblive555.so",
}
REQUIRED_FILES = frozenset(MEMBERS.values())
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_STREAM_BYTES = 200 * 1024 * 1024  # decompressed bytes read while scanning the archive
MAX_MEMBER_BYTES = 16 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT_S = 120.0
RETRY_AFTER_S = 600
PROVISION_DIRNAME = ".provision"
STATE_KEY = "tdmm:orcaslicer:plugin"
LOCK_KEY = "tdmm:orcaslicer:plugin:lock"
LOCK_TTL_S = 900
# Plugin directories this module creates (older releases used the same pattern).
_OWN_DIR = re.compile(r"^plugin-\d{2}\.\d{2}\.\d{2}\.\d{1,3}$")

_tasks: set[asyncio.Task] = set()


class PluginError(Exception):
    """A user-presentable reason the plugin could not be installed."""


def dir_name(version: str = PLUGIN_VERSION) -> str:
    return f"plugin-{version}"


def provision_dir(settings: Settings) -> Path:
    return settings.orcaslicer_exchange_dir / PROVISION_DIRNAME


def plugin_dir(settings: Settings) -> Path:
    return provision_dir(settings) / dir_name()


def is_installed(settings: Settings) -> bool:
    d = plugin_dir(settings)
    return not d.is_symlink() and all((d / n).is_file() for n in REQUIRED_FILES)


def _host_ok(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password:
        return False
    return host in HOSTS and parts.port in (None, 443)


async def _get(client: httpx.AsyncClient, url: str):
    """GET ``url`` following redirects by hand: every hop must pass ``_host_ok``."""
    for _ in range(MAX_REDIRECTS + 1):
        if not _host_ok(url):
            raise PluginError("unexpected download address")
        resp = await client.send(
            client.build_request("GET", url, headers=CLIENT_HEADERS), stream=True
        )
        if resp.is_redirect and resp.headers.get("location"):
            await resp.aclose()
            url = str(httpx.URL(url).join(resp.headers["location"]))
            continue
        return resp
    raise PluginError("too many redirects")


async def _download(client: httpx.AsyncClient, dest: Path) -> str:
    """Download the release asset to ``dest``; returns its sha256 hex digest."""
    resp = await _get(client, ASSET_URL)
    try:
        if resp.status_code != 200:
            raise PluginError(f"download failed ({resp.status_code})")
        if int(resp.headers.get("content-length") or 0) > MAX_DOWNLOAD_BYTES:
            raise PluginError("download too large")
        total = 0
        digest = hashlib.sha256()
        with dest.open("wb") as fh:
            async for chunk in resp.aiter_bytes(65536):
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise PluginError("download too large")
                digest.update(chunk)
                fh.write(chunk)
        return digest.hexdigest()
    finally:
        await resp.aclose()


class _Capped:
    """File wrapper that fails once more than ``limit`` bytes have been read."""

    def __init__(self, fh, limit: int) -> None:
        self.fh, self.left = fh, limit

    def read(self, n: int = -1) -> bytes:
        data = self.fh.read(n)
        self.left -= len(data)
        if self.left < 0:
            raise PluginError("plugin archive too large when unpacked")
        return data


def extract_tar(archive: Path, dest: Path) -> None:
    """Write the three plugin libraries from ``archive`` flat into the existing dir ``dest``.

    Only the exact member names in ``MEMBERS`` are read, and only as regular files (no links,
    devices, directories or odd names); everything else in the archive is skipped unread.
    Raises ``PluginError``."""
    found: set[str] = set()
    try:
        with gzip.open(archive, "rb") as gz:
            tf = tarfile.open(fileobj=_Capped(gz, MAX_STREAM_BYTES), mode="r|")  # noqa: SIM115
            with tf:
                for info in tf:
                    target = MEMBERS.get(info.name)
                    if target is None:
                        continue
                    if not info.isreg() or info.size > MAX_MEMBER_BYTES or target in found:
                        raise PluginError(f"unsafe member in plugin archive: {info.name!r}")
                    src = tf.extractfile(info)
                    if src is None:
                        raise PluginError(f"unreadable member in plugin archive: {info.name!r}")
                    fd = os.open(dest / target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    written = 0
                    with os.fdopen(fd, "wb") as fh, src:
                        while chunk := src.read(65536):
                            written += len(chunk)
                            if written > info.size:
                                raise PluginError("plugin archive member larger than declared")
                            fh.write(chunk)
                    found.add(target)
    except PluginError:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise PluginError("downloaded file is not a valid plugin archive") from exc
    missing = REQUIRED_FILES - found
    if missing:
        raise PluginError(f"plugin archive lacks {', '.join(sorted(missing))}")


def _remove_old_dirs(prov: Path, keep: Path) -> None:
    """Drop plugin directories of earlier releases (the Bambu plugin of older installs)."""
    for entry in prov.iterdir():
        if entry != keep and _OWN_DIR.match(entry.name):
            if entry.is_symlink() or entry.is_file():
                entry.unlink(missing_ok=True)
            else:
                shutil.rmtree(entry, ignore_errors=True)


def _install_blocking(settings: Settings, archive: Path) -> None:
    prov = provision_dir(settings)
    prov.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        prov.chmod(0o700)
    stage = Path(tempfile.mkdtemp(prefix=".plugin-", dir=prov))
    try:
        extract_tar(archive, stage)
        final = plugin_dir(settings)
        old = None
        if final.exists() or final.is_symlink():
            old = prov / f".old-{os.getpid()}-{time.monotonic_ns()}"
            final.rename(old)
        stage.rename(final)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
        with contextlib.suppress(OSError):
            _remove_old_dirs(prov, final)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


async def _set_state(settings: Settings, state: str, error: str | None = None) -> None:
    r = get_async_redis(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        payload = {"state": state, "error": error, "ts": time.time()}
        await r.set(STATE_KEY, json.dumps(payload), ex=7 * 24 * 3600)
    finally:
        await r.aclose()
    await publish_event(settings.redis_url, {"type": "orcaslicer.printers_changed"})


async def status(settings: Settings) -> dict:
    """``{"state": installed|installing|missing|error, "version", "error"}``."""
    rec: dict = {}
    r = get_async_redis(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        raw = await r.get(STATE_KEY)
        rec = json.loads(raw) if raw else {}
        locked = bool(await r.exists(LOCK_KEY))
    except Exception:  # noqa: BLE001
        locked = False
    finally:
        await r.aclose()
    installed = await asyncio.to_thread(is_installed, settings)
    if rec.get("state") == "installing" and locked:
        state = "installing"
    elif installed:
        state = "installed"
    elif rec.get("state") == "error":
        state = "error"
    else:
        state = "missing"
    return {
        "state": state,
        "name": PLUGIN_NAME,
        "release": PLUGIN_RELEASE,
        "source": PLUGIN_SOURCE,
        "license": PLUGIN_LICENSE,
        "version": PLUGIN_VERSION if installed else None,
        "error": rec.get("error") if state == "error" else None,
    }


async def install(settings: Settings) -> None:
    """Download and install the pinned plugin; records the outcome. Never raises."""
    await _set_state(settings, "installing")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
            with tempfile.TemporaryDirectory(prefix="tdmm-plugin-") as tmp:
                archive = Path(tmp) / "plugin.tar.gz"
                digest = await _download(client, archive)
                if digest != ASSET_SHA256:
                    raise PluginError("downloaded plugin does not match the pinned checksum")
                await asyncio.to_thread(_install_blocking, settings, archive)
    except PluginError as exc:
        log.warning("OrcaSlicer plugin install failed: %s", exc)
        await _set_state(settings, "error", str(exc))
    except (httpx.HTTPError, OSError) as exc:
        log.warning("OrcaSlicer plugin install failed: %s", type(exc).__name__)
        await _set_state(settings, "error", f"download failed ({type(exc).__name__})")
    except Exception:
        log.exception("OrcaSlicer plugin install failed")
        await _set_state(settings, "error", "unexpected error; see the api log")
    else:
        await _set_state(settings, "installed")


async def _reprovision(settings: Settings) -> None:
    """The provision file names the plugin only once it is installed."""
    from app.db import get_sessionmaker
    from app.services import orcaslicer_provision

    try:
        async with get_sessionmaker()() as db:
            await orcaslicer_provision.refresh(db, settings, install_plugin=False)
    except Exception:
        log.warning("could not refresh the provision file after the plugin install", exc_info=True)


async def _run_locked(settings: Settings, *, force: bool) -> None:
    r = get_async_redis(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        if not await r.set(LOCK_KEY, "1", nx=True, ex=LOCK_TTL_S):
            return  # another worker is on it
        try:
            await install(settings)
            await _reprovision(settings)
        finally:
            await r.delete(LOCK_KEY)
    finally:
        await r.aclose()


async def ensure(settings: Settings, *, force: bool = False) -> None:
    """Start a background install unless installed, running, or failed too recently.
    ``force`` (Reinstall) ignores all three. Returns immediately; never raises."""
    try:
        if not force:
            if await asyncio.to_thread(is_installed, settings):
                return
            r = get_async_redis(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
            try:
                raw = await r.get(STATE_KEY)
            finally:
                await r.aclose()
            rec = json.loads(raw) if raw else {}
            if (
                rec.get("state") == "error"
                and time.time() - float(rec.get("ts", 0)) < RETRY_AFTER_S
            ):
                return
        task = asyncio.create_task(_run_locked(settings, force=force))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    except Exception:
        log.warning("could not start the OrcaSlicer plugin install", exc_info=True)
