"""Session routes for the web app: read and write assembly guides."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library_assemblies import expected, picture_response, read_body
from app.api.ext_library_guides import csv_response, ready, whole_guide
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.guides import (
    GUIDE_MAX_BODY,
    GuideMotionOut,
    GuideOut,
    GuideOutlineOut,
    GuidePatchOut,
    GuideProgressOut,
    GuideStepsOut,
    GuideTickIn,
    GuideWarningsOut,
)
from app.services import guide_progress, guides, step_views
from app.services.library import OpError
from app.services.library_ops import session_actor

router = APIRouter(tags=["guides"])


def _refused(exc: OpError) -> JSONResponse:
    """With the code, and what an editor needs after a 412."""
    body = {"detail": str(exc.detail), "code": exc.code} | getattr(exc, "extra", {})
    return JSONResponse(body, exc.status_code, exc.headers)


@router.get("/revisions/{revision_id}/guide", response_model=GuideOut)
async def get_guide(
    revision_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    """404 ``no_guide``; an emptied guide's ETag comes with it."""
    actor = session_actor(ctx)
    _, _, row = await guides.open_guide(db, actor, revision_id)
    if guides.is_blank(row.doc):
        raise guides.no_guide(revision_id, {"ETag": f'"v{row.version}"'})
    return await whole_guide(request, db, actor, revision_id)


@router.get("/revisions/{revision_id}/guide/outline", response_model=GuideOutlineOut)
async def get_outline(
    revision_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    since = request.headers.get("if-none-match")
    actor = session_actor(ctx)
    return await ready(request, *await guides.read_outline(db, settings, actor, revision_id, since))


@router.get("/revisions/{revision_id}/guide/steps", response_model=GuideStepsOut)
async def get_steps(
    revision_id: int,
    request: Request,
    ids: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    since = request.headers.get("if-none-match")
    actor = session_actor(ctx)
    try:
        answer = await guides.read_steps(db, actor, revision_id, ids, cursor, limit, since)
    except OpError as exc:
        return _refused(exc)
    return await ready(request, *answer)


@router.get("/revisions/{revision_id}/guide/motion", response_model=GuideMotionOut)
async def get_motion(
    revision_id: int,
    request: Request,
    cursor: str | None = None,
    limit: int | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    since = request.headers.get("if-none-match")
    actor = session_actor(ctx)
    try:
        answer = await guides.read_motion(db, actor, revision_id, cursor, limit, since)
    except OpError as exc:
        return _refused(exc)
    return await ready(request, *answer)


@router.get("/revisions/{revision_id}/guide/warnings", response_model=GuideWarningsOut)
async def get_warnings(
    revision_id: int,
    request: Request,
    cursor: str | None = None,
    limit: int | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    since = request.headers.get("if-none-match")
    actor = session_actor(ctx)
    try:
        answer = await guides.read_warnings(db, actor, revision_id, cursor, limit, since)
    except OpError as exc:
        return _refused(exc)
    return await ready(request, *answer)


@router.put(
    "/revisions/{revision_id}/guide",
    response_model=GuideOut,
    dependencies=[Depends(require_perm("library:write"))],
)
async def put_guide(
    revision_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    version = expected(request)
    actor = session_actor(ctx)  # read before the commit
    await db.commit()
    body = await read_body(request, GUIDE_MAX_BODY)
    try:
        await guides.replace_guide(db, actor, revision_id, body, version)
    except OpError as exc:
        return _refused(exc)
    return await whole_guide(request, db, actor, revision_id)


@router.patch(
    "/revisions/{revision_id}/guide",
    response_model=GuidePatchOut,
    dependencies=[Depends(require_perm("library:write"))],
)
async def patch_guide(
    revision_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    version = expected(request)
    actor = session_actor(ctx)
    await db.commit()
    body = await read_body(request, GUIDE_MAX_BODY)
    try:
        saved = await guides.change_guide(db, actor, revision_id, body, version)
    except OpError as exc:
        return _refused(exc)
    return await ready(request, f'"v{saved.version}"', guides.saved_json(saved))


@router.get("/revisions/{revision_id}/guide/parts.csv", response_class=Response)
async def get_parts_csv(
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return csv_response(await guides.parts_csv(db, settings, session_actor(ctx), revision_id))


@router.get("/revisions/{revision_id}/guide/actions/{action_id}/image", response_class=Response)
async def get_step_image(
    revision_id: int,
    action_id: str,
    request: Request,
    end: bool = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    actor = session_actor(ctx)
    image = await step_views.lookup(db, settings, actor, revision_id, action_id, end)
    return await picture_response(request, image)


# Progress ticks are the caller's own, so reading the model is enough.


@router.get("/revisions/{revision_id}/guide/progress", response_model=GuideProgressOut)
async def get_progress(
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_progress.get(db, session_actor(ctx), revision_id)


@router.put("/revisions/{revision_id}/guide/progress", response_model=GuideProgressOut)
async def put_progress(
    revision_id: int,
    tick: GuideTickIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_progress.tick(db, settings, session_actor(ctx), revision_id, tick)


@router.delete("/revisions/{revision_id}/guide/progress", status_code=204)
async def reset_progress(
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    await guide_progress.reset(db, settings, session_actor(ctx), revision_id)
