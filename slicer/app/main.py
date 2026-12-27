"""Slicer sidecar HTTP API: /health, /profiles, /slice (multipart contract
defined by backend `slicer_client._build_slice_request`)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile

from app import runner
from app.profiles import KINDS, ProfileError, ProfileIndex
from app.sanitize import QUIET_KEYS, UnsafeModel, sanitize_model

logger = logging.getLogger("uvicorn.error")


def _env(*names: str, default: str = "") -> str:
    """First set env var among `names` (the BAMBU_* names are legacy aliases)."""
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    return default


SLICER_DIR = Path(_env("SLICER_DIR", "BAMBU_DIR", default="/opt/orca"))
CLI = _env("SLICER_CLI", "BAMBU_CLI", default=str(SLICER_DIR / "bin" / "orca-slicer"))
SLICER_NAME = "OrcaSlicer"
VERSION = _env("SLICER_VERSION", "BAMBU_VERSION", default="unknown")
# Vendor preset folders under resources/profiles to index (comma list).
VENDORS = [v.strip() for v in _env("SLICER_PROFILE_VENDORS", default="BBL").split(",") if v.strip()]
PROFILES_DIR = Path(_env("SLICER_PROFILES_DIR", default=str(SLICER_DIR / "resources/profiles")))
MAX_JOBS = int(os.environ.get("SLICER_MAX_JOBS", "1"))
JOB_TIMEOUT_S = float(os.environ.get("SLICER_JOB_TIMEOUT_S", "600"))
MAX_UPLOAD = int(os.environ.get("SLICER_MAX_UPLOAD_MB", "200")) * 1024 * 1024
USE_XVFB = os.environ.get("SLICER_USE_XVFB", "0") == "1"
MODEL_SUFFIXES = {".stl", ".3mf", ".obj", ".step", ".stp", ".amf"}

app = FastAPI(title="tdmm-slicer")
app.state.index = ProfileIndex(PROFILES_DIR, VENDORS)
app.state.sem = asyncio.Semaphore(MAX_JOBS)
app.state.running = 0
app.state.jobs = {}  # job_id -> runner.JobHandle, for DELETE /jobs/{id}


def _mem_limit() -> int | None:
    """Container memory cap in bytes (cgroup v2, then v1), None if unlimited."""
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(path).read_text().strip()
        except OSError:
            continue
        if raw.isdigit() and int(raw) < (1 << 50):
            return int(raw)
    return None


def _err(status: int, error: str, message: str, exit_code=None, log_tail="", headers=None):
    return JSONResponse(
        {"error": error, "message": message, "exit_code": exit_code, "log_tail": log_tail},
        status_code=status,
        headers=headers,
    )


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "slicer_name": SLICER_NAME,
        "slicer_version": VERSION,
        "version": VERSION,
        "busy": app.state.running >= MAX_JOBS,
        "max_concurrency": MAX_JOBS,
        "running": app.state.running,
        "job_timeout_s": JOB_TIMEOUT_S,
        "mem_limit": _mem_limit(),
        "bambu_version": VERSION,  # deprecated alias of slicer_version
    }


@app.delete("/jobs/{job_id}")
async def cancel_job(job_id: str):
    """Kill the CLI subprocess of a running /slice job; its /slice request then
    answers 499 `cancelled`. 404 when no such job is running."""
    handle: runner.JobHandle | None = app.state.jobs.get(job_id)
    if handle is None:
        return _err(404, "not_found", f"no running job {job_id!r}")
    handle.cancel()
    return {"status": "cancelled", "job_id": job_id}


@app.get("/profiles")
async def profiles(flatten: int = 0):
    ix: ProfileIndex = app.state.index
    out = []
    for kind in KINDS:
        out += ix.entries(kind, flatten=bool(flatten))
    return out


# Multipart framing + the small JSON parts on top of the model itself.
_UPLOAD_SLACK = 1 << 20


async def _read_part(part: UploadFile, limit: int) -> bytes:
    data = bytearray()
    while chunk := await part.read(1 << 20):
        data += chunk
        if len(data) > limit:
            raise OverflowError
    return bytes(data)


async def _spool_part(part: UploadFile, dest: Path, limit: int) -> None:
    """Copy an upload part to `dest` chunk by chunk (never the whole model in
    memory)."""
    size = 0
    with dest.open("wb") as fh:
        while chunk := await part.read(1 << 20):
            size += len(chunk)
            if size > limit:
                raise OverflowError
            fh.write(chunk)


def _load_json(raw: bytes, what: str):
    try:
        return json.loads(raw)
    except ValueError:
        raise runner.BadRequest(f"{what} is not valid JSON") from None


@app.post("/slice")
async def slice_(request: Request):
    sem: asyncio.Semaphore = app.state.sem
    # Require a declared length: a chunked body would bypass the size cap below
    # (the backend client always sends one).
    try:
        declared = int(request.headers.get("content-length") or -1)
    except ValueError:
        declared = -1
    if declared < 0:
        return _err(411, "length_required", "Content-Length header required")
    if declared > MAX_UPLOAD + _UPLOAD_SLACK:
        return _err(413, "too_large", f"upload exceeds {MAX_UPLOAD} bytes")
    if sem.locked():
        return _err(429, "busy", "slicer is busy", headers={"Retry-After": "15"})
    await sem.acquire()
    counted = False
    job_dir: Path | None = None
    job_id = (request.headers.get("x-job-id") or "").strip()[:128]
    handle = runner.JobHandle()
    try:
        app.state.running += 1
        counted = True
        job_dir = runner.new_job_dir()
        if job_id:
            app.state.jobs[job_id] = handle
        try:
            form = await request.form(max_part_size=MAX_UPLOAD)
        except Exception:
            return _err(413, "too_large", f"upload exceeds {MAX_UPLOAD} bytes")
        model = form.get("model")
        if not isinstance(model, UploadFile):
            return _err(400, "bad_request", "missing 'model' file")
        try:
            raw = {}
            for key in ("printer_profile", "process_profile", "filament_profiles"):
                part = form.get(key)
                if not isinstance(part, UploadFile):
                    if key == "process_profile":
                        continue  # optional: slice with the model file's own process settings
                    return _err(400, "bad_request", f"missing {key!r} file")
                raw[key] = _load_json(await _read_part(part, MAX_UPLOAD), key)
            raw_options = form.get("options") or "{}"
            if not isinstance(raw_options, str):
                return _err(400, "bad_request", "'options' must be a form field, not a file")
            options = _load_json(raw_options.encode(), "options")
            if not isinstance(options, dict):
                return _err(400, "bad_request", "options must be a JSON object")
            plate_raw = options.get("plate")
            try:
                plate = int(plate_raw) if plate_raw not in (None, "", False) else None
            except (TypeError, ValueError):
                return _err(400, "bad_request", "options.plate must be an integer")
            if plate is not None and plate < 0:
                return _err(400, "bad_request", "options.plate must be >= 0 (0/omitted = all plates)")
            bed_type = str(form.get("bed_type") or "textured_plate")
        except OverflowError:
            return _err(413, "too_large", f"upload exceeds {MAX_UPLOAD} bytes")
        except runner.BadRequest as exc:
            return _err(400, "bad_request", str(exc))

        suffix = Path(model.filename or "").suffix.lower()
        if suffix not in MODEL_SUFFIXES:
            return _err(400, "bad_request", f"unsupported model type {suffix!r}")
        job_model = job_dir / f"model{suffix}"
        try:
            await _spool_part(model, job_model, MAX_UPLOAD)
        except OverflowError:
            return _err(413, "too_large", f"upload exceeds {MAX_UPLOAD} bytes")
        # The model may carry its own scripts/print hosts, whatever the base.
        try:
            removed = await asyncio.to_thread(sanitize_model, job_model)
        except UnsafeModel as exc:
            return _err(400, "bad_request", str(exc))
        note = ""
        if removed:
            logger.warning("removed embedded settings from upload: %s", ", ".join(removed))
        if told := [k for k in removed if k not in QUIET_KEYS]:
            note = (
                "Removed from the file's own settings before slicing (they can run programs "
                f"or contact other machines): {', '.join(told)}\n"
            )
        # No process profile (absent or `{}`): Orca keeps the 3MF's embedded
        # process settings; printer + filament profiles still apply.
        use_process = bool(raw.get("process_profile"))
        if not isinstance(raw["printer_profile"], dict) or not isinstance(
            raw.get("process_profile") or {}, dict
        ):
            return _err(400, "bad_request", "printer/process profile must be JSON objects")
        fils = raw["filament_profiles"]
        if isinstance(fils, dict):
            fils = [fils]
        if not isinstance(fils, list) or not all(isinstance(f, dict) for f in fils):
            return _err(400, "bad_request", "filament_profiles must be a JSON list of objects")
        try:
            runner.bed_type_name(bed_type)
            ix: ProfileIndex = app.state.index
            flat = {"printer": ix.flatten_dict("printer", raw["printer_profile"])}
            if use_process:
                flat["process"] = ix.flatten_dict("process", raw["process_profile"])
            flat_fils = [ix.flatten_dict("filament", f) for f in fils]
        except (ProfileError, runner.BadRequest) as exc:
            return _err(400, "bad_profile", str(exc))

        settings = []
        for i, (kind, data) in enumerate(flat.items()):
            path = job_dir / f"{kind}.json"
            path.write_text(json.dumps(data))
            settings.append(path)
        filaments = []
        for i, data in enumerate(flat_fils):
            path = job_dir / f"filament{i}.json"
            path.write_text(json.dumps(data))
            filaments.append(path)

        try:
            out = await runner.run_slice(
                cli=CLI,
                job=runner.Job(job_dir, job_model, settings, filaments),
                bed_type=bed_type,
                auto_orient=bool(options.get("auto_orient")),
                arrange=bool(options.get("arrange")),
                plate=plate,
                timeout_s=JOB_TIMEOUT_S,
                use_xvfb=USE_XVFB,
                handle=handle,
            )
        except runner.SliceCancelled as exc:
            return _err(499, "cancelled", "slice cancelled", None, exc.log_tail)
        except runner.SliceTimeout as exc:
            return _err(504, "timeout", exc.message, None, exc.log_tail)
        except runner.SliceFailed as exc:
            return _err(422, "slice_failed", exc.message, exc.exit_code, note + exc.log_tail)
        # Header values can't hold newlines, so the log tail rides base64'd.
        # Capped well under typical 8-64 KiB header limits.
        log_b64 = base64.b64encode(note.encode() + handle.log_tail.encode()[-(4096 - len(note)) :]).decode()
        return Response(
            out, media_type="application/octet-stream", headers={"X-Slice-Log": log_b64}
        )
    finally:
        if job_id and app.state.jobs.get(job_id) is handle:
            del app.state.jobs[job_id]
        if job_dir is not None:
            runner.cleanup(job_dir)
        if counted:
            app.state.running -= 1
        sem.release()
