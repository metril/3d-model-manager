"""Session routes for the web app: read an assembly, colour its parts, read and
edit design source details. No other session route writes an assembly. (Parts
files are served by ``app.api.blobs``.)"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library_assemblies import etag, expected, read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.assemblies import AssemblyHolesOut, AssemblyOut, DesignSourceOut
from app.services import assemblies, design_sources, part_holes
from app.services.library import OpError
from app.services.library_ops import session_actor

router = APIRouter(tags=["assemblies"])


@router.get("/revisions/{revision_id}/assembly", response_model=AssemblyOut)
async def get_assembly(
    revision_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """204 when the version has no assembly, or an empty one."""
    try:
        out = await assemblies.get_assembly(db, settings, session_actor(ctx), revision_id)
    except OpError as exc:
        if exc.code != "no_assembly":
            raise
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    if assemblies.is_empty(out):
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    etag(response, out.version)
    return out


@router.patch(
    "/revisions/{revision_id}/assembly/colors",
    response_model=AssemblyOut,
    dependencies=[Depends(require_perm("library:write"))],
)
async def set_part_colors(
    revision_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    actor = session_actor(ctx)  # read before the commit
    await db.commit()
    out = await assemblies.set_colors(db, settings, actor, revision_id, await read_body(request))
    etag(response, out.version)
    return out


@router.get("/revisions/{revision_id}/assembly/holes", response_model=AssemblyHolesOut)
async def get_assembly_holes(
    revision_id: int,
    component: Annotated[list[str] | None, Query()] = None,
    min_d: float | None = None,
    max_d: float | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await part_holes.page(
        db, settings, session_actor(ctx), revision_id, component, min_d, max_d, cursor, limit
    )


@router.get("/files/{file_id}/design-source", response_model=DesignSourceOut)
async def get_design_source(
    file_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """204 when the file is not a design source."""
    try:
        out = await design_sources.get_design_source(db, settings, session_actor(ctx), file_id)
    except OpError as exc:
        if exc.code != "no_design_source":
            raise
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    etag(response, out.version)
    return out


@router.put(
    "/files/{file_id}/design-source",
    response_model=DesignSourceOut,
    dependencies=[Depends(require_perm("library:write"))],
)
async def put_design_source(
    file_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    version = expected(request)
    actor = session_actor(ctx)  # read before the commit
    await db.commit()
    out = await design_sources.put_design_source(
        db, settings, actor, file_id, await read_body(request), version
    )
    etag(response, out.version)
    return out
