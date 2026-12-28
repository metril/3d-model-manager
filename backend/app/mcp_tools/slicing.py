"""The ``slice`` scope: slice a file of one's own model and read the result.
Nothing here queues or prints."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Annotated, Any, Literal

import anyio
from fastapi import FastAPI
from mcp.server.mcpserver import Context, Image
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools import answers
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


JobId = Annotated[str, Field(description="Slice job id, from start_slice")]


def register(tool: Callable, app: FastAPI) -> None:
    @tool(
        "Slice a file of one of your own models, to learn print time and filament or to make a "
        "printable file for the person. base 'recipe' (default) needs recipe_id; base 'file' "
        "keeps the 3MF's own settings (3MF with project settings only). Returns the job id at "
        "once: poll get_slice. Refused: others' models, a part that does not fit the "
        "recipe's printer, more than 2 running or 20 slices an hour. Nothing is queued or "
        "printed: the result is only printed when a person picks that file.",
        title="Start slicing",
        idempotent=False,
    )
    async def start_slice(
        ctx: Context,
        file_id: Annotated[int, Field(description="Model file to slice, from get_version")],
        recipe_id: Annotated[
            int | None, Field(description="From list_recipes; needed with base 'recipe'")
        ] = None,
        base: Annotated[
            Literal["recipe", "file"],
            Field(description="Where the settings come from"),
        ] = "recipe",
        plate: Annotated[
            int | None, Field(description="One plate of a 3MF, from 1; leave out for all")
        ] = None,
        overrides: Annotated[
            body_param(SliceOverrides) | None,
            Field(description="Settings changed for this slice only; saved profiles stay"),
        ] = None,
        printer_id: Annotated[
            int | None,
            Field(
                description="Printer the slice is for: an id from the printers of "
                "list_recipes, with can_print. Usually left out"
            ),
        ] = None,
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
        "One of your slice jobs: state (queued, running, done, failed, cancelled), error, "
        "print_time_s, filament_g, filament_m, per-plate figures, warnings (requested "
        "settings the result does not carry), sliced_file_id and, when done, a picture of "
        "the sliced plate. While queued or running, call again after a few seconds.",
        title="Get a slice",
        read_only=True,
    )
    async def get_slice(ctx: Context, job_id: JobId) -> list:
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
        out: list = [answers.text(answers.shape(data, ("warnings",)))]
        if picture is not None:
            try:
                png = await anyio.Path(picture).read_bytes()
            except FileNotFoundError:
                out.append("No picture of the plate (yet).")
            else:
                out.append(Image(data=await anyio.to_thread.run_sync(_fit, png), format="png"))
        return out

    @tool(
        "Stop a queued or running slice that you started over MCP; the work done so far is lost "
        "and it cannot be resumed (no undo: start_slice again). A finished job is returned "
        "unchanged, and its file is kept. Slices started in the app are refused: cancel those "
        "there. Returns id and state.",
        title="Cancel a slice",
        destructive=True,
        idempotent=True,
    )
    async def cancel_slice(ctx: Context, job_id: JobId) -> dict[str, Any]:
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
        f"Compare 2 to {_MAX_COMPARE} of your finished slices: returns each job as get_slice "
        "does (without pictures) in slices, and setting_differences: each setting that "
        "differs between the sliced results, its values in the order of job_ids. To compare "
        "profiles instead, use compare_profiles.",
        title="Compare slices",
        read_only=True,
    )
    async def compare_slices(
        ctx: Context,
        job_ids: Annotated[list[str], Field(description="2 to 6 ids of finished slice jobs")],
    ) -> dict[str, Any]:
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
                slices.append(answers.compact(data))
                effective.append(((sliced.source_meta or {}) if sliced else {}).get("effective"))
            keys = sorted({k for e in effective if e for k in e})
            differences = {}
            for k in keys:
                values = [(e or {}).get(k) for e in effective]
                if len({json.dumps(v) for v in values}) > 1:
                    differences[k] = values
            return {"slices": slices, "setting_differences": differences}

        return await read(app, ctx, op)
