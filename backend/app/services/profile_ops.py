"""Slicer profiles: the reads and writes of ``app.api.profiles`` and of the MCP
profile tools.

The AI's writes (``ai_save``, ``ai_restore``) change a profile in place only
when it is the person's own and nothing that could still print reads it;
otherwise they save a copy. ``lock_usage`` makes that check and the write one
step: nobody can queue, save a recipe or start a slice in between."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import null, or_, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import AuthContext, visible_printer_ids
from app.config import Settings
from app.models import (
    File,
    PrintBatch,
    PrintQueueEntry,
    PrintRecipe,
    Revision,
    SliceJob,
    SlicerPipeline,
    SlicerProfile,
    SlicerVersion,
)
from app.models.enums import ProfileKind, ProfileSource, QueueState
from app.pipeline.sanitize3mf import UNSAFE_KEYS
from app.schemas.slice_overrides import filament_overrides
from app.schemas.slicing import (
    ProfileIn,
    ProfileOut,
    ProfileParentOut,
    ProfileSaveAsIn,
    ProfileSettingsOut,
    ProfileSettingsPatch,
    ProfileUpdate,
)
from app.services import file_settings, ownership, setting_rules, slicer_history
from app.services import profile_settings as ps
from app.services.profile_names import ai_name, has_hidden, without_hidden
from app.services.profile_scope import scope_for_printer
from app.services.profile_sections import KNOWN_KEYS, section_for, sections_payload
from app.services.redis_pool import get_async_redis
from app.services.setting_rules import Limits, RuleError
from app.services.slicer_profiles import (
    apply_meta,
    compat_entries,
    derive_profile_meta,
    profile_in_scope,
    sort_profiles,
)

MAX_CHANGES = 40
PAGE = 40
_MAX_VALUE = 1500
_MAX_ANSWER = 30_000
_LOCK_WAIT_S = 3.0
# Listed first when a copy brings more than fits.
_RISKY = re.compile("temp|speed|accel|jerk|flow|volumetric|machine_")
# Tables whose writers wait while the AI decides whether something is in use.
_USERS = "print_recipes, slicer_pipelines, print_batches, print_queue, slice_jobs"
# Failed and skipped prints aren't finished: a person can retry or resume them.
_FINISHED = (QueueState.DONE,)


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail)


def ilike_escape(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# -- reads and writes shared with REST -------------------------------------


def profile_out(profile: SlicerProfile, *, with_data: bool) -> ProfileOut:
    return ProfileOut(
        id=profile.id,
        name=profile.name,
        kind=profile.kind,
        printer_model=profile.printer_model,
        nozzle_mm=profile.nozzle_mm,
        source=profile.source,
        printer_model_key=profile.printer_model_key,
        compat=profile.compat,
        layer_height_mm=profile.layer_height_mm,
        cloud_source=profile.cloud_source,
        created_by_user_id=profile.created_by_user_id,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
        data=profile.data if with_data else None,
    )


async def stamp_profiles(
    db: AsyncSession, ctx: AuthContext, pairs: list[tuple[Any, SlicerProfile]]
) -> None:
    await ownership.stamp(
        db,
        ctx,
        [(o, ownership.profile_owner(row)) for o, row in pairs],
        perm="inventory:write",
    )
    await slicer_history.stamp(db, SlicerVersion.profile_id, [(o, row.id) for o, row in pairs])


async def profile_full(db: AsyncSession, ctx: AuthContext, profile: SlicerProfile) -> ProfileOut:
    out = profile_out(profile, with_data=True)
    await stamp_profiles(db, ctx, [(out, profile)])
    return out


async def get_or_404(db: AsyncSession, profile_id: int) -> SlicerProfile:
    profile = await db.get(SlicerProfile, profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "profile not found")
    return profile


async def resolve_scope(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    printer_id: int | None,
    nozzle_mm: float | None,
) -> tuple[str | None, float | None, str | None]:
    """`(printer_key, nozzle, nozzle_source)` for the list endpoints. Without a
    printer only an explicit nozzle override scopes anything."""
    if printer_id is None:
        return None, nozzle_mm, ("override" if nozzle_mm is not None else None)
    visible = visible_printer_ids(ctx)
    if visible is not None and printer_id not in visible:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
    client = get_async_redis(settings.redis_url)
    try:
        return await scope_for_printer(db, client, printer_id, nozzle_mm)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found") from None
    finally:
        await client.aclose()


async def derive_meta(
    db: AsyncSession,
    kind: ProfileKind,
    name: str,
    data: dict,
    printer_model: str | None,
    nozzle_mm: float | None,
):
    """Scope metadata for an API-written profile; `inherits` parents and
    `compatible_printers` entries resolve against local rows."""
    refs = {str(data["inherits"])} if data.get("inherits") else set()
    refs |= {str(x) for x in data.get("compatible_printers") or [] if isinstance(x, str)}
    by_kind_name: dict[tuple[ProfileKind, str], SlicerProfile] = {}
    if refs:
        found = (
            (
                await db.execute(
                    select(SlicerProfile).where(
                        SlicerProfile.name.in_(refs),
                        SlicerProfile.kind.in_([kind, ProfileKind.PRINTER]),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_kind_name = {(r.kind, r.name): r for r in found}

    def parent_lookup(pname: str):
        row = by_kind_name.get((kind, pname))
        return compat_entries(row) if row is not None else None

    def machine_lookup(mname: str):
        row = by_kind_name.get((ProfileKind.PRINTER, mname))
        return (row.printer_model, row.nozzle_mm) if row is not None else None

    return derive_profile_meta(
        kind,
        data,
        name=name,
        parent_lookup=parent_lookup,
        machine_lookup=machine_lookup,
        printer_model=printer_model,
        nozzle_mm=nozzle_mm,
    )


async def refresh_meta(db: AsyncSession, profile: SlicerProfile) -> None:
    apply_meta(
        profile,
        await derive_meta(
            db,
            profile.kind,
            profile.name,
            profile.data,
            profile.printer_model,
            profile.nozzle_mm,
        ),
    )


async def settings_out(
    db: AsyncSession, ctx: AuthContext, profile: SlicerProfile
) -> ProfileSettingsOut:
    chain = await ps.parent_chain(db, profile)
    built = ps.build_settings(profile, chain)
    inherits = (profile.data or {}).get("inherits")
    parent = chain[0] if chain else None
    out = ProfileSettingsOut(
        id=profile.id,
        name=profile.name,
        kind=profile.kind,
        source=profile.source,
        read_only=ps.is_system(profile),
        inherits=inherits if isinstance(inherits, str) else None,
        parent=ProfileParentOut(id=parent.id, name=parent.name) if parent else None,
        sections=sections_payload(profile.kind),
        **built,
    )
    await stamp_profiles(db, ctx, [(out, profile)])
    return out


async def load_many(db: AsyncSession, ids: str | list[int]) -> list[SlicerProfile]:
    """2 to 8 profiles of one kind, in the order asked."""
    try:
        parts = ids.split(",") if isinstance(ids, str) else ids
        wanted = list(dict.fromkeys(int(x) for x in parts if str(x).strip()))
    except ValueError:
        raise _unprocessable("ids must be integers") from None
    if len(wanted) < 2 or len(wanted) > 8:
        raise _unprocessable("compare 2 to 8 profiles")
    rows = {
        p.id: p
        for p in (await db.execute(select(SlicerProfile).where(SlicerProfile.id.in_(wanted))))
        .scalars()
        .all()
    }
    if len(rows) != len(wanted):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "profile not found")
    profiles = [rows[i] for i in wanted]
    if len({p.kind for p in profiles}) != 1:
        raise _unprocessable("profiles must all be the same kind")
    return profiles


async def compare_rows(db: AsyncSession, profiles: list[SlicerProfile]) -> list[dict]:
    resolved = []
    for p in profiles:
        eff, _parent = ps.resolved_pair(p, await ps.parent_chain(db, p))
        resolved.append((p, eff))
    return ps.compare(resolved)


async def _checked_edit(
    db: AsyncSession, profile: SlicerProfile, payload: ProfileSettingsPatch
) -> dict:
    """Validated new ``data`` for ``profile`` with ``payload`` applied."""
    chain = await ps.parent_chain(db, profile)
    effective, parent_eff = ps.resolved_pair(profile, chain)
    error = ps.validate_edit(effective, profile.kind, payload.set, payload.reset)
    if error:
        raise _unprocessable(error)
    return ps.apply_edit(profile.data or {}, parent_eff, payload.set, payload.reset)


async def update_settings(
    db: AsyncSession, ctx: AuthContext, profile_id: int, payload: ProfileSettingsPatch
) -> ProfileSettingsOut:
    profile = await get_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "edit")
    await db.run_sync(slicer_history.lock, profile)
    before = slicer_history.snapshot(profile)
    if ps.is_system(profile):
        raise _conflict("system profiles are read-only; save as a new profile")
    profile.data = await _checked_edit(db, profile, payload)
    await refresh_meta(db, profile)
    await db.run_sync(slicer_history.record, profile, before, ctx.user.id)
    await db.commit()
    await db.refresh(profile)
    return await settings_out(db, ctx, profile)


def _new_row(src: SlicerProfile, name: str, data: dict, user_id: int) -> SlicerProfile:
    return SlicerProfile(
        name=name,
        kind=src.kind,
        printer_model=src.printer_model,
        nozzle_mm=src.nozzle_mm,
        data=data,
        source=ProfileSource.BUILTIN,
        created_by_user_id=user_id,
    )


async def _name_taken(db: AsyncSession, kind: ProfileKind, name: str) -> bool:
    found = await db.execute(
        select(SlicerProfile.id).where(SlicerProfile.kind == kind, SlicerProfile.name == name)
    )
    return found.first() is not None


async def _copy_base(db: AsyncSession, src: SlicerProfile, name: str) -> tuple[dict, dict | None]:
    """``(data, parent settings)`` of a new user profile made from ``src``: it
    inherits the source's parent (or the source itself when that is a system
    preset)."""
    chain = await ps.parent_chain(db, src)
    effective, parent_eff = ps.resolved_pair(src, chain)
    parent_name = src.name if ps.is_system(src) else (src.data or {}).get("inherits")
    base = dict(src.data or {})
    base["name"] = name
    if parent_name:
        base["inherits"] = parent_name
    return base, effective if ps.is_system(src) else parent_eff


async def save_as(
    db: AsyncSession, ctx: AuthContext, profile_id: int, payload: ProfileSaveAsIn
) -> ProfileSettingsOut:
    """New user profile from ``profile_id`` plus the given overrides."""
    src = await get_or_404(db, profile_id)
    if await _name_taken(db, src.kind, payload.name):
        raise _conflict("a profile with that name exists")
    effective, _ = ps.resolved_pair(src, await ps.parent_chain(db, src))
    error = ps.validate_edit(effective, src.kind, payload.set, payload.reset)
    if error:
        raise _unprocessable(error)
    base, parent_eff = await _copy_base(db, src, payload.name)
    data = ps.apply_edit(base, parent_eff, payload.set, payload.reset)
    profile = _new_row(src, payload.name, data, ctx.user.id)
    apply_meta(
        profile,
        await derive_meta(db, src.kind, payload.name, data, src.printer_model, src.nozzle_mm),
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return await settings_out(db, ctx, profile)


async def create(db: AsyncSession, ctx: AuthContext, payload: ProfileIn) -> ProfileOut:
    profile = SlicerProfile(
        name=payload.name,
        kind=payload.kind,
        printer_model=payload.printer_model,
        nozzle_mm=payload.nozzle_mm,
        data=payload.data,
        source=ProfileSource.BUILTIN,
        created_by_user_id=ctx.user.id,
    )
    await refresh_meta(db, profile)
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return await profile_full(db, ctx, profile)


async def update(
    db: AsyncSession, ctx: AuthContext, profile_id: int, payload: ProfileUpdate
) -> ProfileOut:
    profile = await get_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "edit")
    changes = payload.model_dump(exclude_unset=True)
    await db.run_sync(slicer_history.lock, profile)
    before = slicer_history.snapshot(profile)
    for field, value in changes.items():
        setattr(profile, field, value)
    if changes.keys() & {"name", "data", "printer_model", "nozzle_mm"}:
        await refresh_meta(db, profile)
    if changes and profile.source is ProfileSource.SYNCED:
        profile.source = ProfileSource.BUILTIN  # user-edited: a re-sync must not overwrite it
    await db.run_sync(slicer_history.record, profile, before, ctx.user.id)
    await db.commit()
    await db.refresh(profile)
    return await profile_full(db, ctx, profile)


# -- is something that could still print reading it? -----------------------


async def lock_usage[T](db: AsyncSession, model: type[T], row_id: int) -> T:
    """The row and every table that can use it, locked until commit: nobody else
    edits it, queues, slices or saves a recipe, a batch or a pipeline.

    Nothing is waited for while something is held (``NOWAIT``, then everything is
    let go and tried again), so this is never part of a deadlock and nobody
    lines up behind it; a busy library means 409 here, never for a person."""
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            async with db.begin_nested():
                row = await db.get(
                    model,
                    row_id,
                    with_for_update={"nowait": True, "key_share": True},
                    populate_existing=True,
                )
                if row is None:
                    what = "recipe" if model is PrintRecipe else "profile"
                    raise HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found")
                await db.execute(text(f"LOCK TABLE {_USERS} IN SHARE ROW EXCLUSIVE MODE NOWAIT"))
            return row
        except DBAPIError:
            if time.monotonic() >= deadline:
                await db.rollback()
                raise _conflict("the library is busy; try again in a moment") from None
            await asyncio.sleep(0.05)


async def _unfinished(db: AsyncSession) -> list[tuple[int | None, dict]]:
    """``(recipe id, slice options)`` of every queue entry, open batch and slice
    job that may still slice."""
    entries = await db.execute(
        select(PrintQueueEntry.recipe_id, PrintQueueEntry.slice_options).where(
            PrintQueueEntry.state.not_in(_FINISHED)
        )
    )
    batches = await db.execute(
        select(PrintBatch.recipe_id, PrintBatch.options).where(
            PrintBatch.status.in_(("draft", "active", "dispatching"))
        )
    )
    jobs = await db.execute(
        select(SliceJob.recipe_id, SliceJob.options).where(
            SliceJob.state.in_(("queued", "running"))
        )
    )
    return [(r, o or {}) for r, o in [*entries.all(), *batches.all(), *jobs.all()]]


async def recipes_in_use(db: AsyncSession, recipe_ids: set[int]) -> str | None:
    """Why editing one of these recipes would change a print not yet sliced."""
    if not recipe_ids:
        return None
    if any(recipe_id in recipe_ids for recipe_id, _ in await _unfinished(db)):
        return "an unfinished print, batch or slice uses it"
    if await db.scalar(
        select(SlicerPipeline.id).where(SlicerPipeline.recipe_id.in_(recipe_ids)).limit(1)
    ):
        return "a saved pipeline uses it"
    return None


async def profile_in_use(db: AsyncSession, profile: SlicerProfile, user_id: int) -> str | None:
    """Why ``profile`` must not change in place: another person or a print that
    isn't sliced yet reads it, directly or through a child profile or recipe."""
    rows = (
        await db.execute(
            select(
                SlicerProfile.id,
                SlicerProfile.name,
                SlicerProfile.created_by_user_id,
                SlicerProfile.data["inherits"].astext,
            ).where(SlicerProfile.kind == profile.kind)
        )
    ).all()
    family, names = {profile.id}, {profile.name}
    grew = True
    while grew:
        grew = False
        for pid, name, owner, inherits in rows:
            if pid not in family and inherits in names:
                if owner != user_id:
                    return "another person's profile inherits from it"
                family.add(pid)
                names.add(name)
                grew = True
    recipes: set[int] = set()
    for recipe in await db.scalars(select(PrintRecipe)):
        used = {recipe.printer_profile_id, recipe.process_profile_id}
        used |= set(recipe.filament_profile_ids or [])
        if family & used:
            if recipe.created_by_user_id != user_id:
                return "another person's recipe uses it"
            recipes.add(recipe.id)
    if reason := await recipes_in_use(db, recipes):
        return reason
    for _, options in await _unfinished(db):
        if family & set(filament_overrides(options.get("overrides")).values()):
            return "an unfinished print, batch or slice uses it"
        # With the file's own settings, printer and filament profiles are picked by name.
        from_file = options.get("file_settings") or options.get("base") == "file"
        if from_file and profile.kind is not ProfileKind.PROCESS:
            return "an unfinished print picks profiles to match its file"
    return None


def not_own(profile: SlicerProfile, user_id: int) -> str | None:
    """Why the AI may not change it in place; no admin bypass."""
    if ps.is_system(profile):
        return "it is a system preset"
    if profile.created_by_user_id != user_id:
        return "it is another person's profile"
    return None


# -- the limits of a profile -----------------------------------------------


async def limits_of(db: AsyncSession, profile: SlicerProfile) -> Limits:
    chain = await ps.parent_chain(db, profile)
    line = [profile, *chain]
    shipped = None
    for i, row in enumerate(line):
        if row.source is ProfileSource.SYNCED:
            shipped = ps.flatten([r.data for r in reversed(line[i:])])
            break
    effective = ps.resolved_pair(profile, chain)[0]
    printers: list[dict] = []
    nozzles = [c["nozzle_mm"] for c in compat_entries(profile) or [] if c.get("nozzle_mm")]
    if profile.kind is ProfileKind.PROCESS:
        listed = effective.get("compatible_printers") or (shipped or {}).get("compatible_printers")
        names = {str(n) for n in listed or []}
        rows = (
            await db.scalars(
                select(SlicerProfile).where(
                    SlicerProfile.kind == ProfileKind.PRINTER, SlicerProfile.name.in_(names)
                )
            )
        ).all()
        # A listed printer that isn't imported can't be printed on from here.
        for row in rows:
            printers.append(ps.resolved_pair(row, await ps.parent_chain(db, row))[0])
    return Limits(shipped, printers, min(nozzles) if nozzles else None)


def _refused(errors: dict[str, str]) -> HTTPException:
    return _unprocessable(
        "nothing was saved: " + "; ".join(f"{key}: {why}" for key, why in errors.items())
    )


async def _ai_values(
    db: AsyncSession, profile: SlicerProfile, set_: dict[str, Any], reset: list[str]
) -> tuple[dict[str, Any], list[str], dict | None, list[dict]]:
    """``(set, reset, parent settings, changes)``, every value checked."""
    if len(set_) + len(reset) > MAX_CHANGES:
        raise _unprocessable(f"at most {MAX_CHANGES} changes at a time")
    chain = await ps.parent_chain(db, profile)
    effective, parent_eff = ps.resolved_pair(profile, chain)
    limits = await limits_of(db, profile)
    errors: dict[str, str] = {}
    values: dict[str, Any] = {}
    resets: list[str] = []
    changes: list[dict] = []
    kind = profile.kind
    for key, value in set_.items():
        rule = setting_rules.rule_for(kind, key)
        current = effective.get(key)
        try:
            if key in reset:
                raise RuleError("in both set and reset")
            if rule is None:
                raise RuleError(setting_rules.refusal(key))
            if rule.type == "gcode":
                new = setting_rules.append_gcode(kind, key, value, current, limits)
            else:
                new = setting_rules.check(kind, key, value, current, limits)
        except RuleError as exc:
            errors[key] = str(exc)
            continue
        if new != current:
            values[key] = new
            changes.append({"key": key, "before": current, "after": new})
    for key in dict.fromkeys(reset):
        if key in set_:
            continue
        rule = setting_rules.rule_for(kind, key)
        current = effective.get(key)
        try:
            if rule is None:
                raise RuleError(setting_rules.refusal(key))
            if rule.type == "gcode":
                raise RuleError("G-code can only gain lines; a person can reset it in the app")
            target = (parent_eff or {}).get(key)
            if target is None:
                if rule.cls != "normal":
                    raise RuleError("there is no inherited value to go back to")
            # A parent can be anyone's profile: only the preset's own value is trusted.
            elif target != current and not setting_rules.may_inherit(
                key, target, (limits.shipped or {}).get(key)
            ):
                setting_rules.check(kind, key, target, current, limits)
        except RuleError as exc:
            errors[key] = str(exc)
            continue
        if key in (profile.data or {}) and target != current:
            resets.append(key)
            changes.append({"key": key, "before": current, "after": target})
    if errors:
        raise _refused(errors)
    return values, resets, parent_eff, changes


async def _awaited_names(db: AsyncSession, settings: Settings) -> set[str]:
    """Profile names that waiting prints with their file's own settings look up."""
    queued = PrintQueueEntry.state.not_in(_FINISHED)
    open_batch = PrintBatch.status.in_(("draft", "active", "dispatching"))
    running = SliceJob.state.in_(("queued", "running"))
    refs = []
    for columns, where in (
        (
            (
                PrintQueueEntry.file_id,
                PrintQueueEntry.model_id,
                PrintQueueEntry.recipe_id,
                PrintQueueEntry.slice_options,
            ),
            queued,
        ),
        (
            (PrintBatch.file_id, PrintBatch.model_id, PrintBatch.recipe_id, PrintBatch.options),
            open_batch,
        ),
        ((SliceJob.file_id, null(), SliceJob.recipe_id, SliceJob.options), running),
    ):
        refs += (await db.execute(select(*columns).where(where))).all()
    recipe_options = dict((await db.execute(select(PrintRecipe.id, PrintRecipe.options))).all())
    files, models = set(), set()
    for file_id, model_id, recipe_id, options in refs:
        merged = {**(recipe_options.get(recipe_id) or {}), **(options or {})}
        if not (merged.get("file_settings") or merged.get("base") == "file"):
            continue
        if file_id is not None:
            files.add(file_id)
        elif model_id is not None:
            models.add(model_id)
    if not files and not models:
        return set()
    rows = await db.scalars(
        select(File)
        .join(Revision, Revision.id == File.revision_id)
        .where(or_(File.id.in_(files), Revision.model_id.in_(models)))
        .options(selectinload(File.blob))
    )
    names: set[str] = set()
    for embedded in (await file_settings.embedded_for_files(db, settings, rows.all())).values():
        if not embedded:
            continue
        names.add(embedded.get("printer_settings_id"))
        names |= {f.get("settings_id") for f in embedded.get("filaments") or []}
    return names - {None}


async def _free_name(db: AsyncSession, kind: ProfileKind, wanted: str, awaited: set[str]) -> str:
    wanted = without_hidden(wanted)
    n = 1
    while (name := ai_name(wanted, n)) in awaited or await _name_taken(db, kind, name):
        n += 1
    return name


async def _owner_name(db: AsyncSession, user_id: int | None) -> str | None:
    return (await ownership.usernames(db, [user_id])).get(user_id)


async def _came_along(db: AsyncSession, row: SlicerProfile, chosen: set[str]) -> dict:
    """What a copy holds that the AI did not set and may not be safe: G-code,
    values beyond the limits and values with no limit, as far as they differ
    from the shipped preset (all of them when there is none)."""
    limits = await limits_of(db, row)
    effective = ps.resolved_pair(row, await ps.parent_chain(db, row))[0]
    shipped = limits.shipped or {}
    found: dict[str, list[str]] = {"gcode": [], "outside": [], "no_limit": []}
    for key, value in sorted(effective.items(), key=lambda kv: (not _RISKY.search(kv[0]), kv[0])):
        if key in chosen or not _visible_key(key) or value == shipped.get(key):
            continue
        if key.endswith("_gcode"):
            if value not in ("", [], [""], None):
                found["gcode"].append(key)
        elif verdict := setting_rules.judge(row.kind, key, value, limits):
            found[verdict].append(key)
    return {
        "outside_limits": found["outside"][:MAX_CHANGES],
        "gcode": found["gcode"][:MAX_CHANGES],
        "no_limit": found["no_limit"][:MAX_CHANGES],
        "no_limit_more": max(len(found["no_limit"]) - MAX_CHANGES, 0),
        "no_preset": limits.shipped is None,
    }


def check_new_name(name: str) -> str:
    """``name`` trimmed, or 422."""
    if has_hidden(name) or not 0 < len(name.strip()) <= 120:
        raise _unprocessable(
            "name must be 1 to 120 characters, without line breaks or invisible characters"
        )
    return name.strip()


async def ai_save(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    source_id: int,
    set_: dict[str, Any],
    reset: list[str],
    name: str | None,
) -> dict:
    """Edit ``source_id`` in place, or copy it (``name`` given, or an edit
    isn't allowed there)."""
    if name is None and not set_ and not reset:
        raise _unprocessable("give settings to change, or a name for a copy")
    if name is not None:
        name = check_new_name(name)
    src = await get_or_404(db, source_id)
    # Read before any lock: it opens files.
    awaited = set() if src.kind is ProfileKind.PROCESS else await _awaited_names(db, settings)
    reason = None
    if name is None:
        # A system preset or another person's always ends in a copy: no lock for that.
        reason = not_own(src, user_id)
        if reason is None:
            src = await lock_usage(db, SlicerProfile, source_id)
            reason = not_own(src, user_id) or await profile_in_use(db, src, user_id)
        if reason is None:
            values, resets, parent_eff, changes = await _ai_values(db, src, set_, reset)
            if changes:
                before = slicer_history.snapshot(src)
                src.data = ps.apply_edit(src.data or {}, parent_eff, values, resets)
                await refresh_meta(db, src)
                await db.run_sync(slicer_history.record, src, before, user_id)
            await db.commit()
            return {"id": src.id, "name": src.name, "saved_as_copy": False, "changed": changes}
    elif await _name_taken(db, src.kind, ai_name(name)):
        raise _conflict(f"a profile named {ai_name(name)!r} exists; choose another name")
    elif ai_name(name) in awaited:
        raise _conflict(
            f"a waiting print picks a profile named {ai_name(name)!r}; choose another name"
        )
    # Kept as plain values: a rollback expires the row.
    source_name, source_owner = src.name, ownership.profile_owner(src)
    new_name = ai_name(name) if name else await _free_name(db, src.kind, source_name, awaited)
    base, _ = await _copy_base(db, src, new_name)
    # A copy carries no scripts, hosts or app bookkeeping.
    removed = sorted(k for k in base if k in UNSAFE_KEYS and base[k] not in ("", [], [""], None))
    base = {k: v for k, v in base.items() if k not in UNSAFE_KEYS and not k.startswith("tdmm_")}
    system = ps.is_system(src)
    row = _new_row(src, new_name, base, user_id)
    await refresh_meta(db, row)
    values, resets, parent_eff, changes = await _ai_values(db, row, set_, reset)
    if reason is not None and not changes:
        await db.rollback()
        return {"id": source_id, "name": source_name, "saved_as_copy": False, "changed": []}
    row.data = ps.apply_edit(base, parent_eff, values, resets)
    await refresh_meta(db, row)
    copied_from = {
        "id": source_id,
        "name": source_name,
        "owner": None if system else await _owner_name(db, source_owner),
        "system": system,
        **await _came_along(db, row, set(values) | set(resets)),
    }
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise _conflict("a profile with that name exists; choose another name") from None
    await db.run_sync(slicer_history.record_created, row, user_id, copied_from)
    await db.commit()
    out = {
        "id": row.id,
        "name": row.name,
        "saved_as_copy": True,
        "changed": changes,
        "copied_from": copied_from,
    }
    if reason:
        out["reason"] = f"{reason}, so the original is unchanged"
    if removed:
        out["not_copied"] = removed
    return out


# -- restore ---------------------------------------------------------------


def _restored_data(current: dict, snapshot: dict) -> dict:
    """The snapshot's settings. Scripts and hosts are never in a snapshot, so
    the ones on the profile now stay."""
    kept = {k: v for k, v in (current or {}).items() if k in UNSAFE_KEYS}
    return {**copy.deepcopy(snapshot), **kept}


async def _check_restore(db: AsyncSession, profile: SlicerProfile, snap: dict) -> None:
    """A restore over MCP is an edit: each setting it changes must be one the AI
    could set now."""
    if any(snap[f] != getattr(profile, f) for f in ("name", "printer_model", "nozzle_mm")):
        raise _unprocessable("this version renames or retargets the profile: undo it in the app")
    target = _new_row(
        profile,
        profile.name,
        _restored_data(profile.data, snap["data"]),
        profile.created_by_user_id,
    )
    effective = ps.resolved_pair(profile, await ps.parent_chain(db, profile))[0]
    wanted, parent_eff = ps.resolved_pair(target, await ps.parent_chain(db, target))
    limits = await limits_of(db, target)
    now = slicer_history.snapshot(profile)["data"]
    errors: dict[str, str] = {}
    # Also what changes without being stored differently on either side.
    moved = {k for k in effective.keys() | wanted.keys() if effective.get(k) != wanted.get(k)}
    for key in sorted(now.keys() | snap["data"].keys() | moved):
        if key not in moved and now.get(key) == snap["data"].get(key):
            continue
        rule = setting_rules.rule_for(profile.kind, key)
        old, new = effective.get(key), wanted.get(key)
        try:
            if rule is None:
                raise RuleError(setting_rules.refusal(key))
            if old == new:
                continue
            if rule.type == "gcode":
                if not (
                    setting_rules.only_appended(profile.kind, key, old, new, limits)
                    or setting_rules.only_appended(profile.kind, key, new, old, limits)
                ):
                    raise RuleError("would change existing G-code lines")
            elif new is None:
                if rule.cls != "normal":
                    raise RuleError("would remove the value")
            elif not setting_rules.may_inherit(key, new, (limits.shipped or {}).get(key)):
                setting_rules.check(profile.kind, key, new, old, limits)
        except RuleError as exc:
            errors[key] = str(exc)
    if errors:
        raise _unprocessable(
            "undo it in the app; AI may not set: "
            + "; ".join(f"{key}: {why}" for key, why in errors.items())
        )


async def restore(
    db: AsyncSession, user_id: int, profile: SlicerProfile, version: int, *, ai: bool
) -> None:
    """Put ``profile``, already locked, back to what ``version`` replaced."""
    snap = await slicer_history.version_of(db, SlicerVersion.profile_id, profile.id, version)
    if ai:
        await _check_restore(db, profile, snap)
    if snap["name"] != profile.name and await _name_taken(db, profile.kind, snap["name"]):
        raise _conflict(f"another profile is now named {snap['name']!r}")
    before = slicer_history.snapshot(profile)
    profile.data = _restored_data(profile.data, snap["data"])
    profile.name = snap["name"]
    profile.printer_model = snap["printer_model"]
    profile.nozzle_mm = snap["nozzle_mm"]
    await refresh_meta(db, profile)
    await db.run_sync(slicer_history.record, profile, before, user_id)
    await db.commit()


async def ai_restore(db: AsyncSession, user_id: int, profile_id: int, version: int) -> dict:
    def theirs(row: SlicerProfile) -> None:
        if reason := not_own(row, user_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"{reason}: you can't restore it")

    theirs(await get_or_404(db, profile_id))
    profile = await lock_usage(db, SlicerProfile, profile_id)
    theirs(profile)
    if reason := await profile_in_use(db, profile, user_id):
        raise _conflict(f"{reason}: save a copy with save_profile instead")
    await restore(db, user_id, profile, version, ai=True)
    return {"id": profile.id, "name": profile.name, "restored_version": version}


async def restore_for_person(
    db: AsyncSession, ctx: AuthContext, profile_id: int, version: int
) -> ProfileSettingsOut:
    profile = await get_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "edit")
    await db.run_sync(slicer_history.lock, profile)
    await restore(db, ctx.user.id, profile, version, ai=False)
    await db.refresh(profile)
    return await settings_out(db, ctx, profile)


# -- what the AI reads -----------------------------------------------------


def _visible_key(key: str) -> bool:
    return key not in ps.META_KEYS and key not in UNSAFE_KEYS and not key.startswith("tdmm_")


def short(value: Any, limit: int = _MAX_VALUE) -> Any:
    """``value`` with every long string in it cut."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "… (cut)"
    if isinstance(value, list):
        return [short(v, limit) for v in value]
    if isinstance(value, dict):
        return {k: short(v, limit) for k, v in value.items()}
    return value


def fit(answer: dict) -> dict:
    """``answer`` under about 30 KB: long values are cut harder until it is."""
    for limit in (_MAX_VALUE, 400, 150, 60):
        out = short(answer, limit)
        if len(json.dumps(out, ensure_ascii=False, default=str).encode()) <= _MAX_ANSWER:
            break
    return out


async def ai_find(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    user_id: int,
    kind: ProfileKind | None,
    query: str | None,
    printer_id: int | None,
    page: int,
) -> dict:
    stmt = select(SlicerProfile)
    if kind is not None:
        stmt = stmt.where(SlicerProfile.kind == kind)
    if query and query.strip():
        stmt = stmt.where(SlicerProfile.name.ilike(ilike_escape(query.strip()), escape="\\"))
    rows = list((await db.scalars(stmt)).all())
    key, nozzle, _ = await resolve_scope(db, settings, ctx, printer_id, None)
    if printer_id is not None:
        rows = [r for r in rows if profile_in_scope(r, key, nozzle)]
    rows = sort_profiles(rows, key, nozzle)
    start = (max(page, 1) - 1) * 50
    shown = rows[start : start + 50]
    items = [profile_out(r, with_data=False) for r in shown]
    await stamp_profiles(db, ctx, list(zip(items, shown, strict=True)))
    return {
        "total": len(rows),
        "page": max(page, 1),
        "items": [
            {
                "id": r.id,
                "name": r.name,
                "kind": r.kind.value,
                "printer_model": r.printer_model,
                "nozzle_mm": r.nozzle_mm,
                "layer_height_mm": r.layer_height_mm,
                "system": ps.is_system(r),
                "yours": not_own(r, user_id) is None,
                "changed_by_ai": out.changed_by_ai,
            }
            for r, out in zip(shown, items, strict=True)
        ],
    }


async def ai_detail(
    db: AsyncSession,
    user_id: int,
    profile_id: int,
    search: str | None,
    section: str | None,
    page: int,
    history: bool,
) -> dict:
    profile = await get_or_404(db, profile_id)
    chain = await ps.parent_chain(db, profile)
    effective, parent_eff = ps.resolved_pair(profile, chain)
    limits = await limits_of(db, profile)
    keys = {k for k in effective if _visible_key(k)}
    rules = setting_rules.RULES[profile.kind]
    if search or section:  # editable settings the profile doesn't state yet
        keys |= {k for k in rules if k in KNOWN_KEYS[profile.kind]}
    rows = []
    sections: dict[str, None] = {}
    for key in keys:
        tab, group = section_for(profile.kind, key)
        sections.setdefault(f"{tab} / {group}")
        if search and search.lower() not in f"{key} {setting_rules.label(key)}".lower():
            continue
        if section and section.lower() not in f"{tab} / {group}".lower():
            continue
        rule = setting_rules.rule_for(profile.kind, key)
        allowed = setting_rules.describe(rule, key, limits) if rule else None
        editable = rule is not None and not (allowed or "").startswith("read-only")
        row = {
            "key": key,
            "label": setting_rules.label(key),
            "section": f"{tab} / {group}",
            "value": short(effective.get(key)),
            "inherited_value": short((parent_eff or {}).get(key)),
            "unit": rule.unit if rule else None,
            "editable": editable,
        }
        if rule:
            row["allowed"] = allowed
        rows.append(row)
    rows.sort(key=lambda r: (not r["editable"], r["section"], r["key"]))
    page = max(page, 1)
    reason = not_own(profile, user_id) or await profile_in_use(db, profile, user_id)
    out = {
        "id": profile.id,
        "name": profile.name,
        "kind": profile.kind.value,
        "inherits": (profile.data or {}).get("inherits") or None,
        "edit_in_place": reason is None,
        "why_copy": reason,
        "sections": sorted(sections),
        "total": len(rows),
        "page": page,
        "settings": rows[(page - 1) * PAGE : page * PAGE],
    }
    if history:
        out["history"] = [
            {**e, "changes": e["changes"][:10], "more_changes": max(len(e["changes"]) - 10, 0)}
            for e in await slicer_history.entries(db, profile, limit=5)
        ]
    return out


async def ai_compare(db: AsyncSession, ids: list[int], page: int) -> dict:
    profiles = await load_many(db, ids)
    rows = [
        {"key": r["key"], "values": {str(i): v for i, v in r["values"].items()}}
        for r in await compare_rows(db, profiles)
        if not r["all_equal"] and _visible_key(r["key"])
    ]
    page = max(page, 1)
    return {
        "profiles": [{"id": p.id, "name": p.name} for p in profiles],
        "differences": len(rows),
        "page": page,
        "rows": rows[(page - 1) * PAGE : page * PAGE],
    }
