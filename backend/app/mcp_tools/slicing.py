"""The ``slice`` scope: slice a file of one's own model and read the result.
Nothing here queues or prints."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any, Literal

import anyio
from fastapi import FastAPI
from mcp.server.mcpserver import Context, Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools.common import body_param, read, request_state, write
from app.mcp_tools.library import _fit
from app.models import File, PrintRecipe, SliceJob
from app.schemas.slice_overrides import SliceOverrides
from app.schemas.slicing import SliceJobIn
from app.services import assemblies, derivatives, library, slice_jobs
from app.services.library_ops import _DIRS, Actor, OpError

SCOPE = "slice"
_MAX_COMPARE = 6
_METRICS = (
    "print_time_s",
    "filament_g",
    "filament_m",
    "filament_types",
    "layer_height",
    "nozzle",
    "printer_model",
    "plate_count",
)


async def _own_job(db: AsyncSession, actor: Actor, job_id: str) -> SliceJob:
    try:
        job = await db.get(SliceJob, uuid.UUID(job_id))
    except ValueError:
        job = None
    if job is None or job.created_by_user_id != actor.user_id:
        raise OpError(404, "not_found", f"you have no slice job {job_id!r}: start_slice makes one")
    return job


async def _summary(db: AsyncSession, job: SliceJob) -> tuple[dict, File | None]:
    """What a slice job says about itself, and its result file."""
    out = await slice_jobs.job_out(db, job)
    sliced = (
        await library.get_live_file(db, job.sliced_file_id)
        if job.sliced_file_id is not None
        else None
    )
    recipe = await db.get(PrintRecipe, job.recipe_id) if job.recipe_id is not None else None
    options = job.options or {}
    meta = job.meta or {}
    source = (sliced.source_meta or {}) if sliced is not None else {}
    data = {
        "id": str(job.id),
        "state": job.state,
        "started_by_you_over_mcp": job.via != "app",
        "file_id": job.file_id,
        "file_name": out.file_name,
        "model_id": out.model_id,
        "recipe_id": job.recipe_id,
        "recipe_name": recipe.name if recipe else None,
        "plate": job.plate,
        "base": "file" if options.get("base") == "file" else "recipe",
        "overrides": options.get("overrides") or {},
        "printer_id": options.get("printer_id"),
        # Slicer errors can name server paths: keep only the file names.
        "error": _DIRS.sub("", job.error or "")[:500] or None,
        "sliced_file_id": sliced.id if sliced else None,
        **{k: meta.get(k) for k in _METRICS},
        "plates": meta.get("plates"),
        "warnings": [
            f"the sliced result does not carry the requested value of {key}"
            for key in source.get("override_mismatch") or []
        ],
    }
    return data, sliced


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        "Start slicing a file of one of your own models. base 'recipe' (default) needs "
        "recipe_id; base 'file' keeps the 3MF's own settings. overrides changes single "
        "settings for this slice only. Returns the job id at once: poll get_slice. Refused: "
        "others' models, a part that does not fit the printer, over 2 running or 20 slices "
        "an hour. Nothing is queued or printed, and the result is "
        "only printed when a person picks that file.",
        title="Start slicing",
        idempotent=False,
    )
    async def start_slice(
        ctx: Context,
        file_id: int,
        recipe_id: int | None = None,
        base: Literal["recipe", "file"] = "recipe",
        plate: int | None = None,
        overrides: body_param(SliceOverrides) | None = None,
        printer_id: int | None = None,
    ) -> dict[str, Any]:
        auth = request_state(ctx)["mcp_auth"]

        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            if not 0 < file_id < 2**63 or any(
                v is not None and not 0 < v < 2**31 for v in (recipe_id, plate, printer_id)
            ):
                raise OpError(422, "invalid", "ids and plate must be positive")
            if base == "recipe" and recipe_id is None:
                raise OpError(422, "invalid", "give recipe_id (see list_recipes), or base 'file'")
            payload = assemblies.parse_body(
                SliceJobIn,
                {
                    "recipe_id": recipe_id,
                    "base": base,
                    "plate": plate,
                    "overrides": overrides,
                    "printer_id": printer_id,
                },
            )
            actor.model_id = await slice_jobs.require_mcp_start(
                db,
                file_id,
                printer_id,
                user_id=actor.user_id,
                printer_acl=auth.ctx.printer_acl,
            )
            job = await slice_jobs.create_job(db, settings, file_id, payload, actor.user_id)
            return {"id": str(job.id), "state": job.state, "model_id": job.model_id}

        return await write(app, ctx, "start_slice", op)

    @tool(
        "One of your slice jobs: state, print time (seconds), filament grams, warnings and, "
        "when done, a picture of the sliced plate. While state is queued or running, call "
        "again after a few seconds.",
        title="Get a slice",
        read_only=True,
        structured=False,
    )
    async def get_slice(ctx: Context, job_id: str) -> list:
        async def op(db: AsyncSession, settings: Settings, actor: Actor):
            job = await _own_job(db, actor, job_id)
            data, sliced = await _summary(db, job)
            picture = None
            if sliced is not None:
                plates = data["plates"] or []
                index = job.plate or min((p["index"] for p in plates), default=1)
                picture = derivatives.plate_thumb_path(settings, sliced.blob_hash, index)
            return data, picture

        data, picture = await read(app, ctx, op)
        out: list = [json.dumps(data)]
        if picture is not None:
            try:
                png = await anyio.Path(picture).read_bytes()
            except FileNotFoundError:
                out.append("No picture of the plate (yet).")
            else:
                out.append(Image(data=await anyio.to_thread.run_sync(_fit, png), format="png"))
        return out

    @tool(
        "Stop a queued or running slice that you started over MCP. A finished job is returned "
        "unchanged, and its file is kept. Slices started in the app are refused: cancel those "
        "there.",
        title="Cancel a slice",
        idempotent=True,
    )
    async def cancel_slice(ctx: Context, job_id: str) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            job = await _own_job(db, actor, job_id)
            if job.via == "app":
                raise OpError(
                    403, "not_yours", "this slice was started in the app: cancel it there"
                )
            out = await slice_jobs.cancel_job(db, settings, job.id)
            actor.model_id = out.model_id
            return {"id": str(out.id), "state": out.state}

        return await write(app, ctx, "cancel_slice", op)

    @tool(
        f"Compare 2 to {_MAX_COMPARE} of your finished slices: time, filament, and each "
        "setting that differs between the results (values in the order of job_ids).",
        title="Compare slices",
        read_only=True,
    )
    async def compare_slices(ctx: Context, job_ids: list[str]) -> dict[str, Any]:
        async def op(db: AsyncSession, settings: Settings, actor: Actor) -> dict[str, Any]:
            if not 2 <= len(job_ids) <= _MAX_COMPARE:
                raise OpError(422, "invalid", f"give 2 to {_MAX_COMPARE} job ids")
            slices, effective = [], []
            for job_id in job_ids:
                job = await _own_job(db, actor, job_id)
                if job.state != "done":
                    raise OpError(
                        409, "not_done", f"slice {job_id} is {job.state}: compare finished ones"
                    )
                data, sliced = await _summary(db, job)
                slices.append(data)
                effective.append(((sliced.source_meta or {}) if sliced else {}).get("effective"))
            keys = sorted({k for e in effective if e for k in e})
            differences = {}
            for k in keys:
                values = [(e or {}).get(k) for e in effective]
                if len({json.dumps(v) for v in values}) > 1:
                    differences[k] = values
            return {"slices": slices, "setting_differences": differences}

        return await read(app, ctx, op)
