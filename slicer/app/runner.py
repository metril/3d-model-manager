"""Runs the OrcaSlicer CLI for one slice job.

Verified against OrcaSlicer v2.4.2: the CLI can exit 0 even when it produced
nothing, so success == the exported `.gcode.3mf` exists and `result.json`'s
`return_code` (when written) is 0. Plate thumbnails need a GL context, so the
sidecar runs it under `xvfb-run -a` (`use_xvfb`, SLICER_USE_XVFB=1). v2.4.2
does NOT render plate thumbnails in CLI mode (no Metadata/plate_N.png, with or
without a display); the backend renders its own. Bed names (`--curr-bed-type`)
verified: Cool / Textured Cool / Engineering / High Temp / Textured PEI /
Supertack Plate; a plate the filament does not support fails with
return_code -61 in result.json (and a non-zero exit).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import shutil
import signal
import tempfile
from dataclasses import dataclass
from pathlib import Path

LOG_TAIL_BYTES = 4096
OUT_NAME = "out.gcode.3mf"

# Our bed_type vocabulary -> the names `--curr-bed-type` takes.
BED_TYPES = {
    "cool_plate": "Cool Plate",
    "textured_cool_plate": "Textured Cool Plate",
    "engineering_plate": "Engineering Plate",
    "high_temp_plate": "High Temp Plate",
    "textured_plate": "Textured PEI Plate",
    "textured_pei_plate": "Textured PEI Plate",
    "supertack_plate": "Supertack Plate",
}
_NATIVE_BEDS = set(BED_TYPES.values())


class SliceFailed(Exception):
    def __init__(self, message: str, exit_code: int | None, log_tail: str) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.log_tail = log_tail


class SliceTimeout(SliceFailed):
    pass


class BadRequest(ValueError):
    pass


def bed_type_name(bed_type: str) -> str:
    key = bed_type.strip()
    if key in _NATIVE_BEDS:
        return key
    name = BED_TYPES.get(key.lower().replace(" ", "_"))
    if name is None:
        raise BadRequest(f"unknown bed_type {bed_type!r}")
    return name


def build_argv(
    *,
    cli: str,
    work: Path,
    model: Path,
    settings: list[Path],
    filaments: list[Path],
    bed_type: str,
    auto_orient: bool,
    arrange: bool,
    plate: int | None,
    use_xvfb: bool = False,
    display: int | None = None,
) -> list[str]:
    argv = ["xvfb-run", "-n", str(display if display is not None else next_display())] if use_xvfb else []
    argv += [cli, "--load-settings", ";".join(str(p) for p in settings)]
    if filaments:
        argv += ["--load-filaments", ";".join(str(p) for p in filaments)]
    argv += ["--curr-bed-type", bed_type_name(bed_type)]
    argv += ["--orient", "1" if auto_orient else "0", "--arrange", "1" if arrange else "0"]
    argv += ["--slice", str(plate if plate else 0)]
    argv += ["--export-3mf", OUT_NAME, "--outputdir", str(work / "out"), str(model)]
    return argv


_display_counter = itertools.count()


def next_display() -> int:
    """Unique X display number per job (`xvfb-run -a` races when jobs overlap).
    Cycles through 100..899; stale locks from killed servers are reclaimed."""
    return 100 + next(_display_counter) % 800


def _tail(data: bytes) -> str:
    return data[-LOG_TAIL_BYTES:].decode("utf-8", "replace")


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


class SliceCancelled(SliceFailed):
    pass


class JobHandle:
    """Cancellation handle for one running slice: `cancel()` kills the CLI's
    process group (or, if it hasn't started yet, stops it from starting)."""

    def __init__(self) -> None:
        self.cancelled = False
        self.proc: asyncio.subprocess.Process | None = None
        # CLI output tail of the last finished run, so a *successful* slice
        # can hand its log back too (main.py -> X-Slice-Log header).
        self.log_tail = ""

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc is not None:
            _kill_group(self.proc)


@dataclass
class Job:
    dir: Path
    model: Path
    settings: list[Path]
    filaments: list[Path]


def new_job_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="slice-"))


def cleanup(job_dir: Path) -> None:
    shutil.rmtree(job_dir, ignore_errors=True)


async def run_slice(
    *,
    cli: str,
    job: Job,
    bed_type: str,
    auto_orient: bool,
    arrange: bool,
    plate: int | None,
    timeout_s: float,
    use_xvfb: bool = False,
    handle: JobHandle | None = None,
) -> bytes:
    """Runs the CLI in its own session; kills the whole process group on
    timeout. Returns the `.gcode.3mf` bytes. Does NOT delete `job.dir`."""
    (job.dir / "out").mkdir(exist_ok=True)
    if handle is not None and handle.cancelled:
        raise SliceCancelled("cancelled", None, "")
    argv = build_argv(
        cli=cli,
        work=job.dir,
        model=job.model,
        settings=job.settings,
        filaments=job.filaments,
        bed_type=bed_type,
        auto_orient=auto_orient,
        arrange=arrange,
        plate=plate,
        use_xvfb=use_xvfb,
    )
    # Private HOME per job: Orca writes config/cache under $HOME, and sharing
    # one across jobs lets a job read or poison another's state.
    home = job.dir / "home"
    home.mkdir(exist_ok=True)
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    if libs := os.environ.get("ORCA_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = libs
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
        start_new_session=True,
        cwd=job.dir,
    )
    if handle is not None:
        handle.proc = proc
        if handle.cancelled:
            _kill_group(proc)
    buf = bytearray()

    async def pump() -> None:
        # Keep only the newest bytes so a timeout still has a log to show.
        assert proc.stdout is not None
        while chunk := await proc.stdout.read(65536):
            buf.extend(chunk)
            if len(buf) > 2 * LOG_TAIL_BYTES:
                del buf[:-LOG_TAIL_BYTES]

    try:
        await asyncio.wait_for(asyncio.gather(pump(), proc.wait()), timeout=timeout_s)
    except asyncio.TimeoutError:
        _kill_group(proc)
        with contextlib.suppress(Exception):
            await proc.wait()
        tail = _tail(bytes(buf))
        if handle is not None:
            handle.log_tail = tail
        raise SliceTimeout(f"slice exceeded {timeout_s:.0f}s", None, tail) from None
    except BaseException:
        _kill_group(proc)
        # Reap without blocking a cancellation.
        asyncio.ensure_future(proc.wait())
        raise
    tail = _tail(bytes(buf))
    if handle is not None:
        handle.log_tail = tail
    if handle is not None and handle.cancelled:
        raise SliceCancelled("cancelled", proc.returncode, tail)
    result = job.dir / "out" / OUT_NAME
    # Orca's own explanation of a failure lives in result.json; keep it on
    # both paths (the CLI can also fail with exit 0).
    rc_file = job.dir / "out" / "result.json"
    info: dict = {}
    if rc_file.is_file():
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(rc_file.read_text())
            if isinstance(loaded, dict):
                info = loaded
    detail = str(info.get("error_string") or "").strip()
    if proc.returncode != 0:
        msg = f"slicer exited {proc.returncode}"
        raise SliceFailed(f"{msg}: {detail}" if detail else msg, proc.returncode, tail)
    code = info.get("return_code", 0)
    if isinstance(code, int) and code != 0:
        raise SliceFailed(f"slicer exited {code}: {detail or 'slice failed'}", code, tail)
    if not result.is_file():
        raise SliceFailed("slicer produced no output", proc.returncode, tail)
    return result.read_bytes()
