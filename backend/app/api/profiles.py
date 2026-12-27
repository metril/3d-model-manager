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
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.config import Settings, get_settings
from app.db import get_db
from app.models import File, Printer, PrintRecipe, SlicerPipeline, SlicerProfile
from app.models.enums import Fanout, ProfileKind, ProfileSource
from app.schemas.slicing import (
    HistoryEntryOut,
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
from app.services import ownership, profile_ops, recipe_ops, slicer_history
from app.services import queue as queue_service
from app.services.mcp_guard import deny_over_mcp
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


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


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
        stmt = stmt.where(
            SlicerProfile.name.ilike(profile_ops.ilike_escape(q.strip()), escape="\\")
        )
    rows = list((await db.execute(stmt)).scalars().all())
    total = len(rows)

    printer_key, nozzle, source = await profile_ops.resolve_scope(
        db, settings, ctx, printer_id, nozzle_mm
    )
    rows = sort_profiles(rows, printer_key, nozzle)
    scoped = printer_id is not None or nozzle_mm is not None or layer_height_mm is not None
    kept: list[tuple[SlicerProfile, ProfileOut]] = []
    for row in rows:
        out = profile_ops.profile_out(row, with_data=full)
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
    await profile_ops.stamp_profiles(db, ctx, [(o, r) for r, o in kept])
    items = [o for _, o in kept]
    return ProfileListOut(
        items=items,
        total=total,
        nozzle_source=source,
        nozzle_mm=nozzle if scoped else None,
    )


@router.get("/profiles/compare", response_model=ProfileCompareOut)
async def compare_profiles(ids: str, db: AsyncSession = Depends(get_db)) -> ProfileCompareOut:
    profiles = await profile_ops.load_many(db, ids)
    return ProfileCompareOut(
        kind=profiles[0].kind,
        profiles=[ProfileParentOut(id=p.id, name=p.name) for p in profiles],
        rows=await profile_ops.compare_rows(db, profiles),
    )


@router.get("/profiles/{profile_id}/settings", response_model=ProfileSettingsOut)
async def get_profile_settings(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileSettingsOut:
    profile = await profile_ops.get_or_404(db, profile_id)
    return await profile_ops.settings_out(db, ctx, profile)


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
    return await profile_ops.update_settings(db, ctx, profile_id, payload)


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
    return await profile_ops.save_as(db, ctx, profile_id, payload)


@router.get("/profiles/{profile_id}/history", response_model=list[HistoryEntryOut])
async def get_profile_history(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[dict]:
    return await slicer_history.entries(db, await profile_ops.get_or_404(db, profile_id))


@router.post(
    "/profiles/{profile_id}/history/{version}/restore",
    response_model=ProfileSettingsOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def restore_profile_version(
    profile_id: int,
    version: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileSettingsOut:
    return await profile_ops.restore_for_person(db, ctx, profile_id, version)


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
async def get_profile(
    profile_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> ProfileOut:
    profile = await profile_ops.get_or_404(db, profile_id)
    return await profile_ops.profile_full(db, ctx, profile)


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
    return await profile_ops.create(db, ctx, payload)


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
    return await profile_ops.update(db, ctx, profile_id, payload)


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
    profile = await profile_ops.get_or_404(db, profile_id)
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
    return await recipe_ops.listing(
        db,
        settings,
        ctx,
        printer_id=printer_id,
        nozzle_mm=nozzle_mm,
        layer_height_mm=layer_height_mm,
        compatible_only=compatible_only,
        q=q,
    )


@router.get("/recipes/{recipe_id}", response_model=RecipeOut)
async def get_recipe(
    recipe_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> RecipeOut:
    recipe = await recipe_ops.get_or_404(db, recipe_id)
    return (await recipe_ops.outs(db, ctx, [recipe]))[0]


@router.get("/recipes/{recipe_id}/history", response_model=list[HistoryEntryOut])
async def get_recipe_history(
    recipe_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> list[dict]:
    return await slicer_history.entries(db, await recipe_ops.get_or_404(db, recipe_id))


@router.post(
    "/recipes/{recipe_id}/history/{version}/restore",
    response_model=RecipeOut,
    dependencies=[Depends(require_perm("inventory:write"))],
)
async def restore_recipe_version(
    recipe_id: int,
    version: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
) -> RecipeOut:
    return await recipe_ops.restore_for_person(db, ctx, recipe_id, version)


GENERATED_KEY = "tdmm_generated_by"  # in ``SlicerProfile.data``: made by recipe-from-file


@router.get("/recipes/{recipe_id}/settings")
async def get_recipe_settings(recipe_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """The values a recipe prints with: its process profile and each filament
    profile, inherits-resolved, in the embedded-settings summary shape."""
    from app.services.file_settings import recipe_settings_summary

    recipe = await recipe_ops.get_or_404(db, recipe_id)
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
    return await recipe_ops.create(db, ctx, payload)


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
        apply_meta(row, await profile_ops.derive_meta(db, kind, pname, data, None, None))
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
    return (await recipe_ops.outs(db, ctx, [recipe]))[0]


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
    return await recipe_ops.update(db, ctx, recipe_id, payload)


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
    recipe = await recipe_ops.get_or_404(db, recipe_id)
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
