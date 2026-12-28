"""Session routes of hardware packs: import, the library, export."""

from __future__ import annotations

from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.hardware_import import (
    CHOICE_MAX_BODY,
    ExportCount,
    ExportFiles,
    ExportIn,
    ImportOut,
    ImportRowPage,
    LibraryOut,
    MappingOut,
    RowStatus,
)
from app.services import hardware_export
from app.services import hardware_imports as imports
from app.services.assemblies import parse_body
from app.services.hardware_import.kinds import app_kinds
from app.services.http_names import content_disposition_attachment

router = APIRouter(tags=["hardware"], route_class=LibraryRoute)

_WRITE = [Depends(require_perm("inventory:write"))]
_ADMIN = [Depends(require_perm("admin"))]
# ids are bigint: beyond it is a 422, not a database error
ImportId = Annotated[int, Path(ge=1, lt=2**63)]


def _viewer(ctx: AuthContext) -> tuple[int, bool]:
    return ctx.user.id, ctx.is_admin


def schema_response() -> FileResponse:
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "data" / "hardware_pack_profile.json"
    return FileResponse(path, media_type="application/schema+json")


async def export_response(settings: Settings, where: list, files: bool | str) -> FileResponse:
    wanted = hardware_export.files_of(files)
    path = await anyio.to_thread.run_sync(hardware_export.build, settings, where, wanted)
    return FileResponse(
        path,
        media_type="application/zip",
        headers={
            "Cache-Control": "private, no-cache",
            "Content-Disposition": content_disposition_attachment("hardware-pack.zip"),
        },
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


async def export_selection(
    db: AsyncSession, settings: Settings, wanted: ExportIn, user_id: int
) -> FileResponse | ExportCount:
    """The pack of what is asked for, or with ``count`` what it would hold."""
    where = hardware_export.selection(wanted, user_id)
    if wanted.count:
        return await hardware_export.count(db, where, hardware_export.files_of(wanted.files))
    await db.commit()
    return await export_response(settings, where, wanted.files)


def only(ids: list[int] | None) -> list:
    return hardware_export.selection(ExportIn(ids=ids), 0)


@router.get("/hardware/pack-schema")
async def get_pack_schema(ctx: AuthContext = Depends(require_session)):
    return schema_response()


@router.get("/hardware/pack-kinds")
async def get_pack_kinds(ctx: AuthContext = Depends(require_session)):
    """The app's own kinds, for choosing what a column is."""
    return [k.data for k in app_kinds().values()]


@router.delete("/hardware/pack-kinds/{kind_id}", status_code=204, dependencies=_ADMIN)
async def delete_pack_kind(
    kind_id: str,
    db: AsyncSession = Depends(get_db),
):
    """A kind a pack brought that no entry is of."""
    await imports.remove_kind(db, kind_id)


@router.post("/hardware/export", response_model=None)
async def export_ticked(
    request: Request,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    """As GET, for more entries than a query string holds, and for groups and searches."""
    await db.commit()
    body = await read_body(request, CHOICE_MAX_BODY)
    wanted = parse_body(ExportIn, body, CHOICE_MAX_BODY)
    return await export_selection(db, settings, wanted, ctx.user.id)


@router.get("/hardware/export")
async def export_hardware(
    ids: Annotated[list[Annotated[int, Field(ge=1, lt=2**63)]] | None, Query()] = None,
    files: bool | ExportFiles = True,
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await export_response(settings, only(ids), files)


@router.get("/hardware/packs", response_model=LibraryOut)
async def list_packs(
    refresh: bool = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.library(db, settings, refresh)


@router.get("/hardware/imports", response_model=list[ImportOut])
async def list_imports(
    db: AsyncSession = Depends(get_db), ctx: AuthContext = Depends(require_session)
):
    return await imports.listed(db, ctx.user.id)


@router.post(
    "/hardware/imports",
    response_model=ImportOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_WRITE,
)
async def create_import(
    request: Request,
    filename: str = "pack",
    mapping_id: ImportId | None = None,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.create(
        db, settings, _viewer(ctx), filename, request, mapping_id=mapping_id
    )


@router.post(
    "/hardware/imports/from-library",
    response_model=ImportOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_WRITE,
)
async def import_from_library(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    viewer = _viewer(ctx)
    await db.commit()
    body = await read_body(request)
    return await imports.create_from_library(db, settings, viewer, body)


@router.get("/hardware/imports/{import_id}", response_model=ImportOut)
async def get_import(
    import_id: ImportId,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.get(db, _viewer(ctx), import_id)


@router.get("/hardware/imports/{import_id}/entries", response_model=ImportRowPage)
async def list_import_rows(
    import_id: ImportId,
    status: RowStatus | None = None,
    kind: str | None = None,
    q: str | None = None,
    kept: bool = False,
    cursor: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    wanted = {"status_": status, "kind": kind, "q": q, "kept": kept}
    return await imports.rows(db, _viewer(ctx), import_id, **wanted, cursor=cursor, limit=limit)


@router.put("/hardware/imports/{import_id}/mapping", response_model=ImportOut, dependencies=_WRITE)
async def set_import_mapping(
    import_id: ImportId,
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    viewer = _viewer(ctx)
    await db.commit()
    return await imports.set_mapping(db, viewer, import_id, await read_body(request))


@router.post("/hardware/imports/{import_id}/apply", response_model=ImportOut, dependencies=_WRITE)
async def apply_import(
    import_id: ImportId,
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    viewer = _viewer(ctx)
    await db.commit()
    # A selection of many thousand rows is small all the same.
    return await imports.apply(db, viewer, import_id, await read_body(request))


@router.post("/hardware/imports/{import_id}/cancel", response_model=ImportOut, dependencies=_WRITE)
async def cancel_import(
    import_id: ImportId,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.cancel(db, _viewer(ctx), import_id)


@router.post("/hardware/imports/{import_id}/resume", response_model=ImportOut, dependencies=_WRITE)
async def resume_import(
    import_id: ImportId,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.resume(db, _viewer(ctx), import_id)


@router.post("/hardware/imports/{import_id}/undo", response_model=ImportOut, dependencies=_WRITE)
async def undo_import(
    import_id: ImportId,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await imports.undo(db, _viewer(ctx), import_id)


@router.delete("/hardware/imports/{import_id}", status_code=204, dependencies=_WRITE)
async def delete_import(
    import_id: ImportId,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    await imports.remove(db, settings, _viewer(ctx), import_id)
    return Response(status_code=204)


@router.get("/hardware/mappings", response_model=list[MappingOut])
async def list_mappings(
    db: AsyncSession = Depends(get_db), ctx: AuthContext = Depends(require_session)
):
    return await imports.mappings(db, ctx.user.id)


@router.put("/hardware/mappings", response_model=MappingOut, dependencies=_WRITE)
async def save_mapping(
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    user_id = ctx.user.id
    await db.commit()
    return await imports.save_mapping(db, user_id, await read_body(request))


@router.delete("/hardware/mappings/{mapping_id}", status_code=204, dependencies=_WRITE)
async def delete_mapping(
    mapping_id: ImportId,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    await imports.delete_mapping(db, ctx.user.id, mapping_id)
    return Response(status_code=204)
