"""Session routes for the web app: read and write assembly guides."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_perm, require_session
from app.api.ext_library import LibraryRoute
from app.api.ext_library_assemblies import expected, picture_response, read_body
from app.api.ext_library_guides import csv_response, ready, whole_guide
from app.config import Settings, get_settings
from app.db import get_db
from app.schemas.builds import (
    BuildFinishIn,
    BuildFinishOut,
    BuildOut,
    BuildPutIn,
    FinishedBuilds,
)
from app.schemas.guides import (
    GUIDE_MAX_BODY,
    CommentIn,
    CommentOut,
    CommentPage,
    CommentPatch,
    GuideMotionOut,
    GuideOut,
    GuideOutlineOut,
    GuidePatchOut,
    GuideProgressOut,
    GuideStepsOut,
    GuideTickIn,
    GuideWarningsOut,
)
from app.schemas.projects import FromGuideIn, FromGuideOut
from app.services import (
    guide_builds,
    guide_comments,
    guide_progress,
    guides,
    projects,
    step_views,
)
from app.services.library_ops import session_actor

# Errors carry their ``code``, extras and headers, as the library API's do.
router = APIRouter(tags=["guides"], route_class=LibraryRoute)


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
    return await whole_guide(request, db, actor, revision_id, comments=True)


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
    answer = await guides.read_outline(db, settings, actor, revision_id, since, comments=True)
    return await ready(request, *answer)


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
    answer = await guides.read_steps(db, actor, revision_id, ids, cursor, limit, since)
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
    answer = await guides.read_motion(db, actor, revision_id, cursor, limit, since)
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
    answer = await guides.read_warnings(db, actor, revision_id, cursor, limit, since)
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
    await guides.replace_guide(db, actor, revision_id, body, version)
    return await whole_guide(request, db, actor, revision_id, comments=True)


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
    saved = await guides.change_guide(db, actor, revision_id, body, version)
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


# One's own build of the model: reading it is enough.


async def _build_answer(request: Request, out: BuildOut) -> Response:
    return await ready(request, *guide_builds.answer(out, request.headers.get("if-none-match")))


@router.get("/revisions/{revision_id}/guide/build", response_model=BuildOut)
async def get_build(
    revision_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    out = await guide_builds.read(db, settings, session_actor(ctx), revision_id)
    return await _build_answer(request, out)


@router.get("/revisions/{revision_id}/guide/build/to-buy.csv", response_class=Response)
async def get_to_buy_csv(
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    actor = session_actor(ctx)
    return csv_response(await guide_builds.to_buy_csv(db, settings, actor, revision_id))


@router.get("/revisions/{revision_id}/guide/builds", response_model=FinishedBuilds)
async def list_finished_builds(
    revision_id: int,
    cursor: int | None = None,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_builds.finished(db, session_actor(ctx), revision_id, cursor, limit)


@router.put("/revisions/{revision_id}/guide/build", response_model=BuildOut)
async def put_build(
    revision_id: int,
    body: BuildPutIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    out = await guide_builds.put(db, settings, session_actor(ctx), revision_id, body)
    return await ready(request, *guide_builds.answer(out, None))


@router.post("/revisions/{revision_id}/guide/build/finish", response_model=BuildFinishOut)
async def finish_build(
    revision_id: int,
    body: BuildFinishIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_builds.finish(db, settings, session_actor(ctx), revision_id, body)


@router.post("/guide-builds/{build_id}/undo", response_model=BuildOut)
async def undo_build(
    build_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    out = await guide_builds.undo(db, settings, session_actor(ctx), build_id)
    return await ready(request, *guide_builds.answer(out, None))


# Comments: anyone who may write and can read the model.

_WRITE = [Depends(require_perm("library:write"))]


@router.get("/revisions/{revision_id}/guide/comments", response_model=CommentPage)
async def list_comments(
    revision_id: int,
    state: Literal["open", "resolved", "all"] = "open",
    step_id: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    actor = session_actor(ctx)
    return await guide_comments.page(db, actor, revision_id, state, step_id, cursor, limit)


@router.post(
    "/revisions/{revision_id}/guide/comments",
    response_model=CommentOut,
    status_code=201,
    dependencies=_WRITE,
)
async def add_comment(
    revision_id: int,
    body: CommentIn,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_comments.add(db, settings, session_actor(ctx), revision_id, body)


@router.patch("/guide-comments/{comment_id}", response_model=CommentOut, dependencies=_WRITE)
async def change_comment(
    comment_id: int,
    body: CommentPatch,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    return await guide_comments.change(db, settings, session_actor(ctx), comment_id, body)


@router.delete("/guide-comments/{comment_id}", status_code=204, dependencies=_WRITE)
async def delete_comment(
    comment_id: int,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: AuthContext = Depends(require_session),
):
    await guide_comments.remove(db, settings, session_actor(ctx), comment_id)


@router.post(
    "/projects/{project_id}/items/from-guide",
    response_model=FromGuideOut,
    dependencies=_WRITE,
)
async def add_items_from_guide(
    project_id: int,
    body: FromGuideIn,
    db: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_session),
):
    return await projects.add_from_guide(db, ctx, session_actor(ctx), project_id, body)
