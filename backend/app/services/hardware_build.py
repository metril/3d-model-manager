"""Shape CAD, made by OCCT in a process of its own (``pipeline.sandbox``), so
that a crash, a hang or a runaway allocation there takes nothing else down.
The API process never loads OCCT."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import weakref
from collections import OrderedDict

import anyio
from billiard import forkserver

from app.pipeline import sandbox

logger = logging.getLogger(__name__)

TIMEOUT = 60.0  # seconds; a part takes about one, the first start of all about four
MEMORY = 1024  # MB of its own, beyond what it shares with the server it forks from
_CHILDREN = 2  # at once: each may take that much of the host's memory
_CACHED_BYTES = 64 * 1024 * 1024  # memory of one API process; files differ 1000-fold

_cache: OrderedDict[str, bytes] = OrderedDict()
_making: dict[str, asyncio.Task[bytes]] = {}
_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # per event loop


class BuildFailed(Exception):
    """The process died, or ran out of time or memory."""


def make(fmt: str, shape: dict, name: str) -> bytes:
    """In the child."""
    from app.pipeline import hardware_step

    return hardware_step.step(shape, name) if fmt == "step" else hardware_step.stl(shape)


async def _child(fmt: str, shape: dict, name: str) -> bytes:
    loop = asyncio.get_running_loop()
    async with _slots.setdefault(loop, asyncio.Semaphore(_CHILDREN)):
        try:
            return await anyio.to_thread.run_sync(_sandboxed, fmt, shape, name)
        except (OSError, sandbox.Crashed, sandbox.TooSlow, sandbox.TooMuchMemory) as exc:
            logger.warning("shape CAD failed: %s", exc)
            raise BuildFailed from None


def _done(key: str, task: asyncio.Task[bytes]) -> None:
    _making.pop(key, None)
    if not task.cancelled() and task.exception() is None:
        _cache[key] = task.result()
        held = sum(map(len, _cache.values()))
        while held > _CACHED_BYTES:
            held -= len(_cache.popitem(last=False)[1])


def _restart() -> None:
    """Forget a forkserver that died: billiard keeps calling its socket."""
    server = forkserver._forkserver
    with server._lock:
        if server._forkserver_alive_fd is not None:
            os.close(server._forkserver_alive_fd)
            server._forkserver_alive_fd = None


def _sandboxed(fmt: str, shape: dict, name: str) -> bytes:
    call = functools.partial(sandbox.run, make, fmt, shape, name, timeout=TIMEOUT, limit=MEMORY)
    try:
        return call()
    except OSError:  # the forkserver is gone
        _restart()
        return call()


async def build(fmt: str, shape: dict, name: str) -> bytes:
    """``fmt``: ``step`` or ``stl``. One child for any number of callers asking
    for the same file, and none once it is made. Raises ``ValueError`` when the
    sizes make no solid, ``BuildFailed`` when the child fails."""
    ascii_name = name.encode("ascii", "replace").decode().replace("'", " ").replace("\\", " ")
    asked = {"fmt": fmt, "shape": shape, "name": ascii_name if fmt == "step" else ""}
    key = json.dumps(asked, sort_keys=True)
    if (found := _cache.get(key)) is not None:
        _cache.move_to_end(key)
        return found
    if (task := _making.get(key)) is None:
        task = _making[key] = asyncio.create_task(_child(**asked))
        task.add_done_callback(lambda done: _done(key, done))
    # One caller giving up does not stop the others' file.
    return await asyncio.shield(task)
