"""Runs a converter of untrusted files in a process of its own, whose memory is
watched: a small file can ask for gigabytes, and would take the worker down.
An exception of the caller (a task's time limit) ends the process too, which a
C call inside the worker could not be.

The processes fork from one server that has the readers imported already, so
that each costs milliseconds. ``@bounded`` takes its limit from
``CONVERT_MEM_LIMIT`` (0: runs in the caller); ``run`` always starts a process,
for callers that need their own limits."""

from __future__ import annotations

import contextlib
import functools
import importlib
import os
import pickle
import re
import signal
import time
from collections.abc import Callable
from pathlib import Path

import billiard

from app.config import get_settings

_PRELOAD = ["app.pipeline.convert", "app.pipeline.hardware_cad", "app.pipeline.parts"]
_PRELOAD += ["app.pipeline.hardware_step"]  # not an error where there is none
_POLL_S = 0.05
_inside = False  # in the converter's process: run what it calls in place


class TooMuchMemory(ValueError):
    pass


class TooSlow(ValueError):
    pass


class Crashed(ValueError):
    """The process ended without an answer."""


def bounded[**P, T](fn: Callable[P, T]) -> Callable[P, T]:
    """``fn`` (of a module, with arguments and a result that pickle) in a process
    of its own."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        limit = 0 if _inside else get_settings().convert_mem_limit
        if not limit:
            return fn(*args, **kwargs)
        return _run(fn.__module__, fn.__qualname__, args, kwargs, limit)

    return wrapper


def run[T](
    fn: Callable[..., T],
    *args: object,
    timeout: float | None = None,
    limit: int | None = None,
    **kwargs: object,
) -> T:
    """``fn`` (of a module) in a process of its own whatever the settings, ended
    after ``timeout`` seconds (``TooSlow``) or above ``limit`` MB (none given:
    ``CONVERT_MEM_LIMIT``; 0: memory is not watched). Blocks: call it in a thread."""
    if _inside:
        return fn(*args, **kwargs)
    if limit is None:
        limit = get_settings().convert_mem_limit
    return _run(fn.__module__, fn.__qualname__, args, kwargs, limit, timeout)


def _resident(pid: int) -> int:
    """MB written by it alone: what it shares with the server it forked from is
    not counted."""
    try:
        rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
    except OSError:
        return 0
    return sum(int(x) for x in re.findall(r"^Private_Dirty:\s+(\d+)", rollup, re.M)) >> 10


def _child(send, module: str, name: str, args: tuple, kwargs: dict) -> None:
    global _inside
    _inside = True
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")  # it goes first
    try:
        fn = getattr(importlib.import_module(module), name)
        answer = (True, fn(*args, **kwargs))
    except BaseException as exc:
        answer = (False, exc)
    try:
        data = pickle.dumps(answer)
        pickle.loads(data)
    except Exception:  # an exception of a C library that does not travel
        data = pickle.dumps((False, ValueError(f"{type(answer[1]).__name__}: {answer[1]}")))
    send.send_bytes(data)


def _run(
    module: str,
    name: str,
    args: tuple,
    kwargs: dict,
    limit: int,
    timeout: float | None = None,
):
    context = billiard.get_context("forkserver")  # Celery's own: its workers may start one
    context.set_forkserver_preload(_PRELOAD)
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(send, module, name, args, kwargs))
    process.start()
    send.close()
    end = None if timeout is None else time.monotonic() + timeout
    needed = f"more than {limit} MB of memory" if limit else "more memory than there is"
    too_much = TooMuchMemory(f"converting it needs {needed}")
    try:
        while not receive.poll(_POLL_S):
            if limit and _resident(process.pid) > limit:
                raise too_much
            if end is not None and time.monotonic() > end:
                raise TooSlow(f"converting it takes more than {timeout:g} s")
        try:
            ok, value = pickle.loads(receive.recv_bytes())
        except EOFError:  # it died without an answer
            process.join(5)
            if process.exitcode == -9:  # the kernel's out-of-memory killer
                raise too_much from None
            raise Crashed(f"the converter crashed ({process.exitcode})") from None
    finally:
        receive.close()
        if process.is_alive():
            os.kill(process.pid, signal.SIGKILL)
        process.join()
    if ok:
        return value
    raise too_much if isinstance(value, MemoryError) else value
