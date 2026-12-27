"""Slicer profiles, print recipes, and sidecar health (P6 "slicer, profiles,
recipes and dispatch" plan, Task 4).

``slicer_status_router`` carries ``GET /slicer/health`` on its own small
router (prefix ``/slicer``) mounted on ``protected_router`` -- a plain
session-gated endpoint, deliberately NOT added to ``app.api.slicer``'s
``router``, which is bearer-token only (Bambu Studio post-processing
intake) and would otherwise make this endpoint carry the wrong auth plane.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    require_perm,
    require_session,
    visible_printer_ids,
)
from app.config import Settings, get_settings
from app.db import get_db
from app.models import File, Printer, PrintRecipe, SlicerPipeline, SlicerProfile
from app.models.enums import Fanout, ProfileKind, ProfileSource
from app.schemas.slicing import (
    ProfileCompareOut,
    ProfileImportOut,
    ProfileIn,
    ProfileListOut,
    ProfileOut,
    ProfileParentOut,
    ProfileSaveAsIn,
    ProfileSettingsOut,
    ProfileSettingsPatch,
    ProfileUpdate,
    RecipeFromSettingsIn,
    RecipeIn,
    RecipeOut,
    RecipeUpdate,
    SlicerHealthOut,
)
from app.services import ownership, slicer_history
from app.services import profile_settings as ps
from app.services import queue as queue_service
from app.services.mcp_guard import deny_over_mcp
from app.services.print_plan import recipe_compatibility_reason, recipe_scope_reason
from app.services.profile_scope import scope_for_printer
from app.services.profile_sections import sections_payload
from app.services.redis_pool import get_async_redis
from app.services.server_config import get_server_config
from app.services.slicer_client import (
    SlicerError,
    SlicerProtocolError,
    SlicerUnavailable,
    client_from_config,
)
from app.services.slicer_profiles import (
    ProfileImportError,
    apply_meta,
    dedup_stock_profiles,
    derive_profile_meta,
    filter_for_models,
    has_vendor_manifest,
    parse_bundle,
    profile_in_scope,
    profile_preferred,
    resolve,
    scope_mismatch_reason,
    sort_profiles,
    upsert_profiles,
    usable_models,
)

# I7: a hand-entered or scripted bundle upload shouldn't be able to exhaust
# worker memory/disk -- a legitimate Bambu Studio BBL export is a few MB at
# most.
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

router = APIRouter(tags=["profiles"])
slicer_status_router = APIRouter(prefix="/slicer", tags=["slicer"])


def _profile_out(profile: SlicerProfile, *, with_data: bool) -> ProfileOut:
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


async def _stamp_profiles(
    db: AsyncSession, ctx: AuthContext, pairs: list[tuple[ProfileOut, SlicerProfile]]
) -> None:
    await ownership.stamp(
        db,
        ctx,
        [(o, ownership.profile_owner(row)) for o, row in pairs],
        perm="inventory:write",
    )


async def _profile_full(db: AsyncSession, ctx: AuthContext, profile: SlicerProfile) -> ProfileOut:
    out = _profile_out(profile, with_data=True)
    await _stamp_profiles(db, ctx, [(out, profile)])
    return out


async def _get_profile_or_404(db: AsyncSession, profile_id: int) -> SlicerProfile:
    profile = await db.get(SlicerProfile, profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "profile not found")
    return profile


async def _recipe_outs(
    db: AsyncSession, ctx: AuthContext, rows: Sequence[PrintRecipe]
) -> list[RecipeOut]:
    """``RecipeOut`` rows with their process profile's name + layer height,
    resolved with one query for all recipes (no N+1)."""
    ids = {r.process_profile_id for r in rows} | {r.printer_profile_id for r in rows}
    found_rows: dict[int, tuple[str, float | None, float | None]] = {}
    if ids:
        found = await db.execute(
            select(
                SlicerProfile.id,
                SlicerProfile.name,
                SlicerProfile.layer_height_mm,
                SlicerProfile.nozzle_mm,
            ).where(SlicerProfile.id.in_(ids))
        )
        found_rows = {pid: (name, lh, nz) for pid, name, lh, nz in found.all()}
    out = []
    for row in rows:
        item = RecipeOut.model_validate(row, from_attributes=True)
        proc = found_rows.get(row.process_profile_id)
        printer = found_rows.get(row.printer_profile_id)
        item.process_profile_name = proc[0] if proc else None
        item.process_layer_height_mm = proc[1] if proc else None
        item.printer_profile_name = printer[0] if printer else None
        item.printer_nozzle_mm = printer[2] if printer else None
        out.append(item)
    await ownership.stamp(db, ctx, [(o, o.created_by_user_id) for o in out], perm="inventory:write")
    return out


async def _get_recipe_or_404(db: AsyncSession, recipe_id: int) -> PrintRecipe:
    recipe = await db.get(PrintRecipe, recipe_id)
    if recipe is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "recipe not found")
    return recipe


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def _ilike_escape(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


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


async def _derive_meta(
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
        from app.services.slicer_profiles import compat_entries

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


@router.get("/profiles", response_model=ProfileListOut)
async def list_profiles(
    kind: ProfileKind | None = None,
    printer_model: str | None = None,
    full: bool = False,
    printer_id: int | None = None,
    nozzle_mm: float | None = None,
    layer_height_mm: float | None = None,
    q: str | None = None,
    show_all: bool = False,
    dedup: bool = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> ProfileListOut:
    """Profiles, optionally scoped to a printer (+ nozzle, + layer height for
    process profiles). `total` counts rows matching `kind`/`q` before scope
    filtering; `show_all=1` keeps out-of-scope rows, flagged `in_scope=false`
    with a `scope_reason`. Rows come back sorted (kind, printer-affinity matches
    first as `preferred`, user before stock, vendor, material, name); `dedup=1`
    drops a stock row that has a user copy (the copy gets `overrides_stock`)."""
    stmt = select(SlicerProfile).order_by(SlicerProfile.kind, SlicerProfile.name)
    if kind is not None:
        stmt = stmt.where(SlicerProfile.kind == kind)
    if printer_model is not None:
        stmt = stmt.where(SlicerProfile.printer_model == printer_model)
    if q and q.strip():
        stmt = stmt.where(SlicerProfile.name.ilike(_ilike_escape(q.strip()), escape="\\"))
    rows = list((await db.execute(stmt)).scalars().all())
    total = len(rows)

    printer_key, nozzle, source = await resolve_scope(db, settings, ctx, printer_id, nozzle_mm)
    rows = sort_profiles(rows, printer_key, nozzle)
    scoped = printer_id is not None or nozzle_mm is not None or layer_height_mm is not None
    kept: list[tuple[SlicerProfile, ProfileOut]] = []
    for row in rows:
        out = _profile_out(row, with_data=full)
        if printer_key is not None:
            out.preferred = profile_preferred(row, printer_key, nozzle)
        if scoped:
            ok = profile_in_scope(row, printer_key, nozzle, layer_height_mm)
            if not ok and not show_all:
                continue
            out.in_scope = ok
            if not ok:
                out.scope_reason = scope_mismatch_reason(row, printer_key, nozzle) or (
                    "layer height differs"
                )
        kept.append((row, out))
    if dedup:
        # After scoping: a stock row is hidden only by a user copy that is listed too.
        survivors, overriding = dedup_stock_profiles([r for r, _ in kept])
        alive = {r.id for r in survivors}
        kept = [(r, o) for r, o in kept if r.id in alive]
        for _, o in kept:
            if o.id in overriding:
                o.overrides_stock = True
    await _stamp_profiles(db, ctx, [(o, r) for r, o in kept])
    items = [o for _, o in kept]
    return ProfileListOut(
        items=items,
        total=total,
        nozzle_source=source,
        nozzle_mm=nozzle if scoped else None,
    )


async def _settings_out(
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
    await ownership.stamp(
        db, ctx, [(out, ownership.profile_owner(profile))], perm="inventory:write"
    )
    return out


@router.get("/profiles/compare", response_model=ProfileCompareOut)
async def compare_profiles(ids: str, db: AsyncSession = Depends(get_db)) -> ProfileCompareOut:
    try:
        wanted = list(dict.fromkeys(int(x) for x in ids.split(",") if x.strip()))
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "ids must be integers") from None
    if len(wanted) < 2 or len(wanted) > 8:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "compare 2 to 8 profiles")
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
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "profiles must all be the same kind"
        )
    resolved = []
    for p in profiles:
        eff, _parent = ps.resolved_pair(p, await ps.parent_chain(db, p))
        resolved.append((p, eff))
    return ProfileCompareOut(
        kind=profiles[0].kind,
        profiles=[ProfileParentOut(id=p.id, name=p.name) for p in profiles],
        rows=ps.compare(resolved),
    )


@router.get("/profiles/{profile_id}/settings", response_model=ProfileSettingsOut)
async def get_profile_settings(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileSettingsOut:
    return await _settings_out(db, ctx, await _get_profile_or_404(db, profile_id))


async def _checked_edit(
    db: AsyncSession, profile: SlicerProfile, payload: ProfileSettingsPatch
) -> dict:
    """Validated new ``data`` for ``profile`` with ``payload`` applied."""
    chain = await ps.parent_chain(db, profile)
    effective, parent_eff = ps.resolved_pair(profile, chain)
    error = ps.validate_edit(effective, profile.kind, payload.set, payload.reset)
    if error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, error)
    return ps.apply_edit(profile.data or {}, parent_eff, payload.set, payload.reset)


@router.patch(
    "/profiles/{profile_id}/settings",
    response_model=ProfileSettingsOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def update_profile_settings(
    profile_id: int,
    payload: ProfileSettingsPatch,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileSettingsOut:
    profile = await _get_profile_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "edit")
    await db.run_sync(slicer_history.lock, profile)
    before = slicer_history.snapshot(profile)
    if ps.is_system(profile):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "system profiles are read-only; save as a new profile"
        )
    profile.data = await _checked_edit(db, profile, payload)
    apply_meta(
        profile,
        await _derive_meta(
            db, profile.kind, profile.name, profile.data, profile.printer_model, profile.nozzle_mm
        ),
    )
    await db.run_sync(slicer_history.record, profile, before, ctx.user.id)
    await db.commit()
    await db.refresh(profile)
    return await _settings_out(db, ctx, profile)


@router.post(
    "/profiles/{profile_id}/settings/save-as",
    status_code=status.HTTP_201_CREATED,
    response_model=ProfileSettingsOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def save_profile_settings_as(
    profile_id: int,
    payload: ProfileSaveAsIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileSettingsOut:
    """New user profile from ``profile`` plus the given overrides. It inherits
    the source's parent (or the source itself when that is a system preset)."""
    src = await _get_profile_or_404(db, profile_id)
    clash = await db.execute(
        select(SlicerProfile.id).where(
            SlicerProfile.kind == src.kind, SlicerProfile.name == payload.name
        )
    )
    if clash.first() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a profile with that name exists")
    chain = await ps.parent_chain(db, src)
    effective, _ = ps.resolved_pair(src, chain)
    error = ps.validate_edit(effective, src.kind, payload.set, payload.reset)
    if error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, error)
    parent_name = src.name if ps.is_system(src) else (src.data or {}).get("inherits")
    base = dict(src.data or {})
    base["name"] = payload.name
    if parent_name:
        base["inherits"] = parent_name
    parent_eff = effective if ps.is_system(src) else ps.resolved_pair(src, chain)[1]
    data = ps.apply_edit(base, parent_eff, payload.set, payload.reset)
    profile = SlicerProfile(
        name=payload.name,
        kind=src.kind,
        printer_model=src.printer_model,
        nozzle_mm=src.nozzle_mm,
        data=data,
        source=ProfileSource.BUILTIN,
        created_by_user_id=ctx.user.id,
    )
    apply_meta(
        profile,
        await _derive_meta(db, src.kind, payload.name, data, src.printer_model, src.nozzle_mm),
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return await _settings_out(db, ctx, profile)


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
async def get_profile(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileOut:
    return await _profile_full(db, ctx, await _get_profile_or_404(db, profile_id))


@router.post(
    "/profiles",
    status_code=status.HTTP_201_CREATED,
    response_model=ProfileOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def create_profile(
    payload: ProfileIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileOut:
    profile = SlicerProfile(
        name=payload.name,
        kind=payload.kind,
        printer_model=payload.printer_model,
        nozzle_mm=payload.nozzle_mm,
        data=payload.data,
        source=ProfileSource.BUILTIN,
        created_by_user_id=ctx.user.id,
    )
    apply_meta(
        profile,
        await _derive_meta(
            db,
            payload.kind,
            payload.name,
            payload.data,
            payload.printer_model,
            payload.nozzle_mm,
        ),
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return await _profile_full(db, ctx, profile)


@router.patch(
    "/profiles/{profile_id}",
    response_model=ProfileOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def update_profile(
    profile_id: int,
    payload: ProfileUpdate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileOut:
    profile = await _get_profile_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "edit")
    changes = payload.model_dump(exclude_unset=True)
    await db.run_sync(slicer_history.lock, profile)
    before = slicer_history.snapshot(profile)
    for field, value in changes.items():
        setattr(profile, field, value)
    if changes.keys() & {"name", "data", "printer_model", "nozzle_mm"}:
        apply_meta(
            profile,
            await _derive_meta(
                db,
                profile.kind,
                profile.name,
                profile.data,
                profile.printer_model,
                profile.nozzle_mm,
            ),
        )
    if changes and profile.source is ProfileSource.SYNCED:
        profile.source = ProfileSource.BUILTIN  # user-edited: a re-sync must not overwrite it
    await db.run_sync(slicer_history.record, profile, before, ctx.user.id)
    await db.commit()
    await db.refresh(profile)
    return await _profile_full(db, ctx, profile)


@router.delete(
    "/profiles/{profile_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def delete_profile(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> None:
    deny_over_mcp()
    profile = await _get_profile_or_404(db, profile_id)
    ownership.require_profile_edit(ctx, profile, "delete")

    recipes = (await db.execute(select(PrintRecipe))).scalars().all()
    for recipe in recipes:
        if (
            recipe.printer_profile_id == profile_id
            or recipe.process_profile_id == profile_id
            or profile_id in (recipe.filament_profile_ids or [])
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"profile is used by recipe {recipe.name!r}"
            )

    await db.delete(profile)
    await db.commit()


@router.post(
    "/profiles/import",
    response_model=ProfileImportOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def import_profiles(
    request: Request,
    printer_model: str | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileImportOut:
    content_type = request.headers.get("content-type", "")

    if content_type.startswith("multipart/form-data"):
        content_length = request.headers.get("content-length")
        if content_length is not None and int(content_length) > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"upload exceeds the {_MAX_UPLOAD_BYTES} byte limit",
            )
        form = await request.form()
        bundle = form.get("bundle")
        if bundle is None or not hasattr(bundle, "read"):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "multipart upload must include a 'bundle' file",
            )
        data = await bundle.read()
        if len(data) > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"upload exceeds the {_MAX_UPLOAD_BYTES} byte limit",
            )
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "bundle.zip"
            zip_path.write_bytes(data)
            result = await _import_from_path(db, ctx, zip_path, printer_model)
        return result

    try:
        payload: dict[str, Any] = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid JSON: {exc}") from None

    if not isinstance(payload, dict):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "the JSON body must be an object"
        )

    if payload.get("from_sidecar"):
        cfg = await get_server_config(db, get_settings())
        if not cfg.slicer_enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, "slicer_disabled")
        client = client_from_config(cfg)
        if client is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no slicer sidecar configured")
        try:
            profiles = await anyio.to_thread.run_sync(lambda: client.profiles(flatten=True))
        except SlicerUnavailable as exc:  # unreachable or busy
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
        except SlicerError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
        finally:
            client.close()
        if profiles is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "slicer sidecar doesn't expose its own profiles"
            )
        if not payload.get("all"):
            models = (await db.execute(select(Printer.model))).scalars().all()
            wanted = usable_models(list(models))
            profiles = filter_for_models(profiles, wanted)
            if wanted and not any(p.get("kind") == "printer" for p in profiles):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "No sidecar profiles match your printer models ("
                    + ", ".join(sorted(set(wanted)))
                    + "). Tick 'All Bambu printers' to sync everything.",
                )
        return await _import_from_dicts(db, ctx, profiles, source=ProfileSource.SYNCED)

    path = payload.get("path")
    if path:
        if not ctx.is_admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "path import is admin-only")
        bundle_path = Path(path)
        if not has_vendor_manifest(bundle_path):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"{path!r} has no <Vendor>.json manifest"
            )
        return await _import_from_path(db, ctx, bundle_path, printer_model)

    raise HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "expected a multipart 'bundle' file, or a JSON {path} or {from_sidecar: true} body",
    )


async def _import_from_path(
    db: AsyncSession, ctx: AuthContext, bundle_path: Path, printer_model: str | None
) -> ProfileImportOut:
    try:
        parsed = await anyio.to_thread.run_sync(parse_bundle, bundle_path, printer_model)
    except ProfileImportError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None

    from app.tasks import base

    user_id, editable = ctx.user.id, ownership.profile_editor(ctx)

    def _run() -> dict:
        with base.sync_session() as session:
            return upsert_profiles(session, parsed, user_id, editable=editable)

    result = await anyio.to_thread.run_sync(_run)
    await db.commit()  # release this request's own txn before the caller sees fresh rows
    return ProfileImportOut(**result)


async def _import_from_dicts(
    db: AsyncSession,
    ctx: AuthContext,
    raw_profiles: list[dict],
    source: ProfileSource | None = None,
) -> ProfileImportOut:
    """Imports the sidecar's `/profiles?flatten=1` items (``kind``/``name``/
    ``printer_model``/``nozzle_mm``/``data``), skipping malformed ones.
    ``source=SYNCED`` makes it a non-destructive sync (see ``upsert_profiles``)."""
    from app.services.slicer_profiles import ParsedProfile

    parsed = []
    for raw in raw_profiles:
        try:
            kind = ProfileKind(raw["kind"])
            name = str(raw["name"])
        except (KeyError, ValueError):
            continue
        parsed.append(
            ParsedProfile(
                kind=kind,
                name=name,
                printer_model=raw.get("printer_model"),
                nozzle_mm=raw.get("nozzle_mm"),
                data=raw.get("data", raw),
            )
        )

    from app.tasks import base

    user_id = ctx.user.id
    # A sync only ever refreshes shared (synced) rows, which anyone may do.
    editable = None if source is ProfileSource.SYNCED else ownership.profile_editor(ctx)

    def _run() -> dict:
        with base.sync_session() as session:
            return upsert_profiles(session, parsed, user_id, source, editable=editable)

    result = await anyio.to_thread.run_sync(_run)
    await db.commit()
    return ProfileImportOut(**result)


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------


async def _validate_recipe(
    db: AsyncSession, ctx: AuthContext, data: dict[str, Any], *, existing: PrintRecipe | None
) -> None:
    merged = {
        "printer_profile_id": existing.printer_profile_id if existing else None,
        "process_profile_id": existing.process_profile_id if existing else None,
        "filament_profile_ids": existing.filament_profile_ids if existing else [],
        "fanout": existing.fanout if existing else Fanout.SINGLE,
        "n": existing.n if existing else None,
        "target_printer_id": existing.target_printer_id if existing else None,
    }
    merged.update({k: v for k, v in data.items() if k in merged})

    printer_profile = await db.get(SlicerProfile, merged["printer_profile_id"])
    if printer_profile is None or printer_profile.kind != ProfileKind.PRINTER:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "printer_profile_id must be a kind=printer profile",
        )

    process_profile = await db.get(SlicerProfile, merged["process_profile_id"])
    if process_profile is None or process_profile.kind != ProfileKind.PROCESS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "process_profile_id must be a kind=process profile",
        )

    for filament_id in merged["filament_profile_ids"] or []:
        if filament_id is None:
            continue
        filament_profile = await db.get(SlicerProfile, filament_id)
        if filament_profile is None or filament_profile.kind != ProfileKind.FILAMENT:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"filament_profile_ids[{filament_id}] must be a kind=filament profile",
            )

    if merged["fanout"] == Fanout.FIRST_N and not (merged["n"] and merged["n"] >= 1):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "fanout=first_n requires n >= 1")

    target_printer_id = merged["target_printer_id"]
    if target_printer_id is not None:
        printer = await db.get(Printer, target_printer_id)
        if printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "target printer not found")
        ctx.require_printer(target_printer_id, "print")


@router.get("/recipes", response_model=list[RecipeOut])
async def list_recipes(
    printer_id: int | None = None,
    nozzle_mm: float | None = None,
    layer_height_mm: float | None = None,
    compatible_only: bool = False,
    q: str | None = None,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
) -> list[RecipeOut]:
    stmt = select(PrintRecipe).order_by(PrintRecipe.name)
    if q and q.strip():
        stmt = stmt.where(PrintRecipe.name.ilike(_ilike_escape(q.strip()), escape="\\"))
    rows = (await db.execute(stmt)).scalars().all()
    out = await _recipe_outs(db, ctx, rows)
    scoped = printer_id is not None or nozzle_mm is not None or layer_height_mm is not None
    if not scoped:
        return out
    # resolve_scope first: an invisible printer is a 404 just like a missing one.
    printer_key, nozzle, _source = await resolve_scope(db, settings, ctx, printer_id, nozzle_mm)
    printer = None
    if printer_id is not None:
        printer = await db.get(Printer, printer_id)
        if printer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "printer not found")
        ctx.require_printer(printer_id, "print")
    profiles = {p.id: p for p in (await db.execute(select(SlicerProfile))).scalars().all()}
    names = {pid: name for pid, name in (await db.execute(select(Printer.id, Printer.name))).all()}
    kept: list[RecipeOut] = []
    for recipe, item in zip(rows, out, strict=True):
        reason = None
        if printer is not None:
            printer_profile = profiles.get(recipe.printer_profile_id)
            reason = recipe_compatibility_reason(
                recipe,
                printer_profile.printer_model if printer_profile else None,
                printer,
                names.get(recipe.target_printer_id),
            )
        reason = reason or recipe_scope_reason(
            recipe, printer_key, nozzle, profiles, layer_height_mm
        )
        item.compatible = reason is None
        item.incompatible_reason = reason
        if reason is None or not compatible_only:
            kept.append(item)
    return kept


@router.get("/recipes/{recipe_id}", response_model=RecipeOut)
async def get_recipe(
    recipe_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> RecipeOut:
    recipe = await _get_recipe_or_404(db, recipe_id)
    return (await _recipe_outs(db, ctx, [recipe]))[0]


GENERATED_KEY = "tdmm_generated_by"  # in ``SlicerProfile.data``: made by recipe-from-file


@router.get("/recipes/{recipe_id}/settings")
async def get_recipe_settings(recipe_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """The values a recipe prints with: its process profile and each filament
    profile, inherits-resolved, in the embedded-settings summary shape."""
    from app.services.file_settings import recipe_settings_summary

    recipe = await _get_recipe_or_404(db, recipe_id)
    wanted = [recipe.printer_profile_id, recipe.process_profile_id] + [
        i for i in recipe.filament_profile_ids or [] if i is not None
    ]
    rows = {
        r.id: r
        for r in (await db.scalars(select(SlicerProfile).where(SlicerProfile.id.in_(wanted))))
    }

    async def _resolved(row: SlicerProfile) -> dict:
        data = row.data or {}
        if not data.get("inherits"):
            return data
        # Fetch the inherits chain by name, one level per query.
        by_name = {row.name: data}
        pending = {str(data["inherits"])}
        while pending - by_name.keys():
            found = await db.execute(
                select(SlicerProfile.name, SlicerProfile.data).where(
                    SlicerProfile.kind == row.kind,
                    SlicerProfile.name.in_(pending - by_name.keys()),
                )
            )
            got = {n: d or {} for n, d in found}
            if not got:
                break
            by_name.update(got)
            pending = {str(d["inherits"]) for d in got.values() if d.get("inherits")}
        try:
            return resolve(row.name, by_name)
        except ProfileImportError:
            return data

    process = rows.get(recipe.process_profile_id)
    printer = rows.get(recipe.printer_profile_id)
    filaments: list[tuple[str | None, dict | None]] = []
    for fid in recipe.filament_profile_ids or []:
        row = rows.get(fid) if fid is not None else None
        filaments.append((row.name, await _resolved(row)) if row is not None else (None, None))
    return recipe_settings_summary(
        await _resolved(process) if process is not None else {},
        filaments,
        printer.name if printer is not None else None,
        process.name if process is not None else None,
    )


@router.post(
    "/recipes",
    status_code=status.HTTP_201_CREATED,
    response_model=RecipeOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def create_recipe(
    payload: RecipeIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> RecipeOut:
    data = payload.model_dump()
    await _validate_recipe(db, ctx, data, existing=None)
    recipe = PrintRecipe(**data, created_by_user_id=ctx.user.id)
    db.add(recipe)
    await db.commit()
    await db.refresh(recipe)
    return (await _recipe_outs(db, ctx, [recipe]))[0]


async def create_recipe_from_file_settings(
    db: AsyncSession,
    settings: Settings,
    ctx: AuthContext,
    file: File,
    payload: RecipeFromSettingsIn,
) -> RecipeOut:
    """One transaction: a custom process profile from the file's embedded
    settings (+ overrides), filament profiles per slot (override, else the
    synced one named like the slot, else a custom one cut from the file), and a
    recipe over the resolved printer profile."""
    from app.models import Blob
    from app.pipeline import plates3mf
    from app.schemas.slice_overrides import (
        filament_overrides,
        layer_height_problem,
    )
    from app.services import file_settings as fs

    name = payload.name
    overrides = payload.overrides.explicit() if payload.overrides else {}
    blob = await db.get(Blob, file.blob_hash)
    embedded = await fs.embedded_for_file(db, settings, file, blob) if blob is not None else None
    if embedded is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "file_settings_unavailable: only a 3MF with project settings can be saved as a recipe",
        )
    printer = None
    if payload.printer_id is not None:
        printer = await db.get(Printer, payload.printer_id)
        if printer is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"printer {payload.printer_id} not found"
            )
        ctx.require_printer(payload.printer_id, "print")
    printer_profile = await db.run_sync(lambda s: fs.resolve_printer_profile(s, printer, embedded))
    if printer_profile is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "file_settings_printer_profile_unresolved: no synced printer profile matches "
            + (
                f"{printer.name} (model + nozzle)"
                if printer is not None
                else f"the file's printer {embedded.get('printer_settings_id')!r}"
            ),
        )
    reason = fs.unusable_reason(embedded, printer_profile) or layer_height_problem(
        overrides, printer_profile.nozzle_mm or embedded.get("nozzle_mm")
    )
    if reason is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, reason)
    if await db.scalar(select(PrintRecipe.id).where(PrintRecipe.name == name)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "recipe_name_taken")

    try:
        cfg = await fs.project_config_for_file(db, settings, file)
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "file_settings_unavailable: the file's project settings could not be read",
        ) from None
    ov_filaments = filament_overrides(overrides)

    async def _new_profile(kind: ProfileKind, pname: str, data: dict) -> SlicerProfile:
        taken = await db.scalar(
            select(SlicerProfile.id).where(SlicerProfile.kind == kind, SlicerProfile.name == pname)
        )
        if taken is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"profile_name_taken: a {kind.value} profile named {pname!r} already exists",
            )
        row = SlicerProfile(
            name=pname,
            kind=kind,
            data=data,
            source=ProfileSource.BUILTIN,
            created_by_user_id=ctx.user.id,
        )
        apply_meta(row, await _derive_meta(db, kind, pname, data, None, None))
        db.add(row)
        generated.append(row)
        return row

    generated: list[SlicerProfile] = []
    synced = (
        await db.execute(
            select(SlicerProfile.kind, SlicerProfile.name, SlicerProfile.data).where(
                SlicerProfile.source == ProfileSource.SYNCED
            )
        )
    ).all()
    process_profiles = {n: d or {} for k, n, d in synced if k == ProfileKind.PROCESS}
    other_keys = {key for k, _n, d in synced if k != ProfileKind.PROCESS for key in (d or {})}
    keys = fs.process_key_set(cfg, process_profiles, embedded.get("print_settings_id"), other_keys)
    process_data = fs.build_process_data(cfg, keys, overrides)
    process = await _new_profile(
        ProfileKind.PROCESS,
        name,
        {
            "name": name,
            "type": "process",
            "inherits": "",
            "compatible_printers": [printer_profile.name],
            **process_data,
        },
    )
    filament_rows: list[SlicerProfile] = []
    for f in embedded.get("filaments") or []:
        slot = f["slot"]
        row = None
        if slot in ov_filaments:
            row = await db.get(SlicerProfile, ov_filaments[slot])
            if row is None or row.kind != ProfileKind.FILAMENT:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"filament profile {ov_filaments[slot]} not found",
                )
        elif f.get("settings_id"):
            row = (
                await db.scalars(
                    select(SlicerProfile).where(
                        SlicerProfile.kind == ProfileKind.FILAMENT,
                        SlicerProfile.name == f["settings_id"],
                    )
                )
            ).first()
        if row is None:
            # Generated names never block a save: a survivor from an earlier,
            # deleted recipe (still used elsewhere) keeps its name; pick the next free one.
            base_fname = f"{name} · filament {slot + 1}"
            fname, n = base_fname, 1
            while await db.scalar(
                select(SlicerProfile.id).where(
                    SlicerProfile.kind == ProfileKind.FILAMENT, SlicerProfile.name == fname
                )
            ):
                n += 1
                fname = f"{base_fname} ({n})"
            data = plates3mf.embedded_filament_profile(cfg, slot)
            data.update({"name": fname, "inherits": "", "compatible_printers": []})
            row = await _new_profile(ProfileKind.FILAMENT, fname, data)
        filament_rows.append(row)
    await db.flush()
    filament_ids = [r.id for r in filament_rows]
    bed = cfg.get("curr_bed_type")
    recipe = PrintRecipe(
        name=name,
        printer_profile_id=printer_profile.id,
        process_profile_id=process.id,
        filament_profile_ids=filament_ids,
        bed_type=bed if isinstance(bed, str) and bed else "textured_plate",
        options={},
        fanout=Fanout.SINGLE,
        created_by_user_id=ctx.user.id,
    )
    db.add(recipe)
    try:
        await db.flush()
        for row in generated:
            row.data = {**row.data, GENERATED_KEY: {"recipe_from_file": recipe.id}}
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_slicer_profiles_kind_name" in str(exc.orig):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"profile_name_taken: a profile named {name!r} already exists",
            ) from None
        raise HTTPException(status.HTTP_409_CONFLICT, "recipe_name_taken") from None
    await db.refresh(recipe)
    return (await _recipe_outs(db, ctx, [recipe]))[0]


@router.patch(
    "/recipes/{recipe_id}",
    response_model=RecipeOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def update_recipe(
    recipe_id: int,
    payload: RecipeUpdate,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> RecipeOut:
    recipe = await _get_recipe_or_404(db, recipe_id)
    ownership.require_edit(ctx, recipe.created_by_user_id, "recipe", "edit")
    changes = payload.model_dump(exclude_unset=True)
    await db.run_sync(slicer_history.lock, recipe)
    before = slicer_history.snapshot(recipe)
    await _validate_recipe(db, ctx, changes, existing=recipe)
    target = ("target_printer_id", "target_printer_model", "printer_profile_id")
    if any(f in changes and changes[f] != getattr(recipe, f) for f in target):
        await queue_service.requeue_retargeted(db, recipe_id, ctx)
    for field, value in changes.items():
        setattr(recipe, field, value)
    await db.run_sync(slicer_history.record, recipe, before, ctx.user.id)
    await db.commit()
    await db.refresh(recipe)
    return (await _recipe_outs(db, ctx, [recipe]))[0]


@router.delete(
    "/recipes/{recipe_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def delete_recipe(
    recipe_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> None:
    deny_over_mcp()
    recipe = await _get_recipe_or_404(db, recipe_id)
    ownership.require_edit(ctx, recipe.created_by_user_id, "recipe", "delete")
    used_by = await db.scalar(
        select(SlicerPipeline.name).where(SlicerPipeline.recipe_id == recipe_id).limit(1)
    )
    if used_by is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"recipe is used by pipeline {used_by!r}")
    await queue_service.requeue_retargeted(db, recipe_id, ctx)  # they lose its target
    await db.delete(recipe)
    await db.flush()
    mine = {i for i in [recipe.process_profile_id, *(recipe.filament_profile_ids or [])] if i}
    others = (await db.execute(select(PrintRecipe))).scalars().all()
    still_used = {recipe.printer_profile_id}
    for o in others:
        still_used |= {o.printer_profile_id, o.process_profile_id}
        still_used |= {i for i in o.filament_profile_ids or [] if i is not None}
    for row in await db.scalars(select(SlicerProfile).where(SlicerProfile.id.in_(mine))):
        if (
            row.id not in still_used
            and GENERATED_KEY in (row.data or {})
            and ownership.owns(ctx, row.created_by_user_id)  # may be another's, reused here
        ):
            await db.delete(row)
    await db.commit()


# ---------------------------------------------------------------------------
# Sidecar health
# ---------------------------------------------------------------------------


@slicer_status_router.get("/health", response_model=SlicerHealthOut)
async def slicer_health(
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings)
) -> SlicerHealthOut:
    cfg = await get_server_config(db, settings)
    client = client_from_config(cfg)
    if client is None:
        return SlicerHealthOut(configured=False, ok=False)

    try:
        # M4: `abandon_on_cancel=True` lets `fail_after`'s timeout actually
        # give up waiting on the worker thread instead of blocking until
        # that thread call returns on its own -- the thread itself may
        # still run to completion in the background, but this request no
        # longer waits on it.
        with anyio.fail_after(3.0):
            result = await anyio.to_thread.run_sync(client.health, abandon_on_cancel=True)
    except TimeoutError:
        return SlicerHealthOut(configured=True, ok=False, error="timed out")
    except SlicerProtocolError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    except SlicerError as exc:
        return SlicerHealthOut(configured=True, ok=False, error=str(exc))
    finally:
        client.close()

    return SlicerHealthOut(
        configured=True,
        ok=result["ok"],
        version=result["version"] or None,
        busy=result["busy"],
        running=result["running"],
        max_concurrency=result["max_concurrency"],
        job_timeout_s=result["job_timeout_s"],
        mem_limit=result["mem_limit"],
        slicer_name=result["slicer_name"],
        slicer_version=result["slicer_version"],
    )
