"""Session routes for the web app: read and write assembly guides."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library_assemblies import etag, expected, read_body
from app.api.ext_library_guides import csv_response
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.guides import GuideOut
from app.services import guides
from app.services.library_ops import session_actor

router = APIRouter(tags=["guides"])


@router.get("/revisions/{revision_id}/guide", response_model=GuideOut)
async def get_guide(
    revision_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    """404 ``no_guide``; an emptied guide's ETag comes with it."""
    out = await guides.get_guide(db, settings, session_actor(ctx), revision_id)
    if guides.is_empty(out):
        raise guides.no_guide(revision_id, {"ETag": f'"v{out.version}"'})
    etag(response, out.version)
    return out


@router.put(
    "/revisions/{revision_id}/guide",
    response_model=GuideOut,
    dependencies=[Depends(require_perm("library:write"))],
)
async def put_guide(
    revision_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    version = expected(request)
    actor = session_actor(ctx)  # read before the commit
    await db.commit()
    out = await guides.put_guide(
        db, settings, actor, revision_id, await read_body(request), version
    )
    etag(response, out.version)
    return out


@router.get("/revisions/{revision_id}/guide/parts.csv", response_class=Response)
async def get_parts_csv(
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return csv_response(await guides.parts_csv(db, settings, session_actor(ctx), revision_id))
