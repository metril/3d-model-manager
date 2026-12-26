"""Session routes for the web app: read an assembly, read and edit design
source details. No session route writes an assembly. (Parts files are served
by ``app.api.blobs``.)"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library_assemblies import etag, expected, read_body
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.assemblies import AssemblyOut, DesignSourceOut
from app.services import assemblies, design_sources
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
