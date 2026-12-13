"""Download Bambu's Linux network plugin for the OrcaSlicer sidecar.

OrcaSlicer only talks to a (proxy) Bambu printer through Bambu's closed networking plugin. It
is never in git or in our images: the api fetches it from Bambu's CDN into
``<exchange>/.provision/plugin-<version>/`` and the sidecar's launcher installs it from there.

Hardening, because this downloads native code that a root launcher later copies:
the version is pinned (Bambu serving another one is an error, not an upgrade); the manifest
and every redirect must be https, the file host must be under ``bblmw.com``, redirects are
followed by hand and re-checked, the download is size-capped, the archive is extracted flat
with strict names (no paths, links or oversize members) and must contain the expected files.
The download runs in the background (``ensure``), single-flight across api workers (Redis
lock) and is retried at most every ``RETRY_AFTER_S`` after a failure.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.services.events import publish_event
from app.services.redis_pool import get_async_redis

log = logging.getLogger(__name__)

PLUGIN_VERSION = "02.03.00.62"
MANIFEST_VERSION = "02.03.00.00"
MANIFEST_URL = (
    "https://api.bambulab.com/v1/iot-service/api/slicer/resource"
    f"?slicer/plugins/cloud={MANIFEST_VERSION}"
)
MANIFEST_HEADERS = {"X-BBL-OS-Type": "linux"}
# Generic browser-like client headers: nothing identifying about this installation.
CLIENT_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "*/*"}
FILE_HOST_SUFFIX = "bblmw.com"
REQUIRED_FILES = frozenset({"libbambu_networking.so", "libBambuSource.so", "liblive555.so"})
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
MAX_FILES = 32
MAX_REDIRECTS = 3
TIMEOUT_S = 60.0
RETRY_AFTER_S = 600
PROVISION_DIRNAME = ".provision"
STATE_KEY = "tdmm:orcaslicer:plugin"
LOCK_KEY = "tdmm:orcaslicer:plugin:lock"
LOCK_TTL_S = 900
_NAME = re.compile(r"^[A-Za-z0-9._+-]{1,80}$")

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


def _host_ok(url: str, *, suffix: str | None) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or not host:
        return False
    if parts.port not in (None, 443):
        return False
    return suffix is None or host == suffix or host.endswith("." + suffix)


async def _get(client: httpx.AsyncClient, url: str, *, headers: dict, suffix: str | None):
    """GET ``url`` following redirects by hand: every hop must pass ``_host_ok``."""
    for _ in range(MAX_REDIRECTS + 1):
        if not _host_ok(url, suffix=suffix):
            raise PluginError("unexpected download address")
        req = client.build_request("GET", url, headers=headers)
        resp = await client.send(req, stream=True)
        if resp.is_redirect and resp.headers.get("location"):
            await resp.aclose()
            url = str(httpx.URL(url).join(resp.headers["location"]))
            continue
        return resp
    raise PluginError("too many redirects")


async def _manifest_url(client: httpx.AsyncClient) -> str:
    resp = await _get(
        client, MANIFEST_URL, headers={**CLIENT_HEADERS, **MANIFEST_HEADERS}, suffix=None
    )
    try:
        if resp.status_code != 200:
            raise PluginError(f"manifest request failed ({resp.status_code})")
        body = await resp.aread()
    finally:
        await resp.aclose()
    if len(body) > 256 * 1024:
        raise PluginError("manifest too large")
    try:
        items = json.loads(body).get("resources") or []
    except (ValueError, AttributeError) as exc:
        raise PluginError("manifest is not valid JSON") from exc
    offered = [r for r in items if isinstance(r, dict) and r.get("type") == "slicer/plugins/cloud"]
    for r in offered:
        if r.get("version") == PLUGIN_VERSION and isinstance(r.get("url"), str):
            return r["url"]
    seen = ", ".join(str(r.get("version")) for r in offered) or "none"
    raise PluginError(f"Bambu does not offer plugin {PLUGIN_VERSION} (offers: {seen})")


async def _download(client: httpx.AsyncClient, url: str, dest: Path) -> None:
    resp = await _get(client, url, headers=CLIENT_HEADERS, suffix=FILE_HOST_SUFFIX)
    try:
        if resp.status_code != 200:
            raise PluginError(f"download failed ({resp.status_code})")
        declared = int(resp.headers.get("content-length") or 0)
        if declared > MAX_DOWNLOAD_BYTES:
            raise PluginError("download too large")
        total = 0
        with dest.open("wb") as fh:
            async for chunk in resp.aiter_bytes(65536):
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise PluginError("download too large")
                fh.write(chunk)
    finally:
        await resp.aclose()


def extract_zip(archive: Path, dest: Path) -> None:
    """Flat, strict extraction into the existing dir ``dest``; raises ``PluginError``."""
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise PluginError("downloaded file is not a zip archive") from exc
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if not 0 < len(infos) <= MAX_FILES:
            raise PluginError("unexpected plugin archive contents")
        if sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
            raise PluginError("plugin archive too large when unpacked")
        for info in infos:
            name = info.filename
            mode = (info.external_attr >> 16) & 0o170000
            if (
                not _NAME.match(name)  # also rejects "/" and ".."
                or name in (".", "..")
                or mode not in (0, 0o100000)  # regular files only (no links/devices)
            ):
                raise PluginError(f"unsafe file name in plugin archive: {name!r}")
        missing = REQUIRED_FILES - {i.filename for i in infos}
        if missing:
            raise PluginError(f"plugin archive lacks {', '.join(sorted(missing))}")
        for info in infos:
            out = dest / info.filename
            written = 0
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh, zf.open(info) as src:
                while chunk := src.read(65536):
                    written += len(chunk)
                    if written > info.file_size + 1 or written > MAX_UNPACKED_BYTES:
                        raise PluginError("plugin archive member larger than declared")
                    fh.write(chunk)


def _install_blocking(settings: Settings, archive: Path) -> None:
    prov = provision_dir(settings)
    prov.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        prov.chmod(0o700)
    stage = Path(tempfile.mkdtemp(prefix=".plugin-", dir=prov))
    try:
        extract_zip(archive, stage)
        final = plugin_dir(settings)
        old = None
        if final.exists() or final.is_symlink():
            old = prov / f".old-{os.getpid()}-{time.monotonic_ns()}"
            final.rename(old)
        stage.rename(final)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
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
        "version": PLUGIN_VERSION if installed else None,
        "error": rec.get("error") if state == "error" else None,
    }


async def install(settings: Settings) -> None:
    """Download and install the pinned plugin; records the outcome. Never raises."""
    await _set_state(settings, "installing")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
            url = await _manifest_url(client)
            with tempfile.TemporaryDirectory(prefix="tdmm-plugin-") as tmp:
                archive = Path(tmp) / "plugin.zip"
                await _download(client, url, archive)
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
