"""Ticks on a guide: each person's own, so reading the model is enough. A change
is announced on ``/api/events`` to that person's sessions only."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import GuideProgress
from app.schemas.guides import GuideProgressOut, GuideTickIn
from app.services import events, guides
from app.services.library_ops import Actor, readable_version

EVENT = "guide_progress.updated"


async def _guide(db: AsyncSession, actor: Actor, revision_id: int) -> dict:
    """The read check, then the guide; 404 ``no_guide``."""
    await readable_version(db, actor, revision_id)
    row = await guides._row(db, revision_id)
    if row is None or not any(row.doc[k] for k in ("notes", "parts", "items", "tools", "sections")):
        raise guides.no_guide(revision_id)
    return row.doc


def _ids(doc: dict) -> dict[str, set[str]]:
    return {
        "step": {step["id"] for *_, step in guides._steps(doc)},
        "part": {p["id"] for p in doc["parts"]},
        "item": {i["id"] for i in doc["items"]},
        "tool": {t["id"] for t in doc["tools"]},
    }


def _mine(actor: Actor, revision_id: int) -> tuple:
    return GuideProgress.revision_id == revision_id, GuideProgress.user_id == actor.user_id


async def _out(db: AsyncSession, actor: Actor, revision_id: int, doc: dict) -> GuideProgressOut:
    """Ids that are no longer in the guide are left out."""
    known = _ids(doc)
    out = GuideProgressOut()
    rows = await db.execute(
        select(GuideProgress.kind, GuideProgress.item_id)
        .where(*_mine(actor, revision_id))
        .order_by(GuideProgress.done_at, GuideProgress.item_id)
    )
    for kind, item_id in rows:
        if item_id in known[kind]:
            getattr(out, kind).append(item_id)
    return out


async def _announce(settings: Settings, actor: Actor, revision_id: int) -> None:
    payload = {"type": EVENT, "revision_id": revision_id, "user_id": actor.user_id}
    await events.publish_event(settings.redis_url, payload)


async def get(db: AsyncSession, actor: Actor, revision_id: int) -> GuideProgressOut:
    return await _out(db, actor, revision_id, await _guide(db, actor, revision_id))


async def tick(
    db: AsyncSession, settings: Settings, actor: Actor, revision_id: int, body: GuideTickIn
) -> GuideProgressOut:
    """Idempotent. An id that is not in the guide is not stored."""
    doc = await _guide(db, actor, revision_id)
    stmt = None
    if not body.done:
        stmt = delete(GuideProgress).where(
            *_mine(actor, revision_id),
            GuideProgress.kind == body.kind,
            GuideProgress.item_id == body.id,
        )
    elif body.id in _ids(doc)[body.kind]:
        stmt = (
            insert(GuideProgress)
            .values(revision_id=revision_id, user_id=actor.user_id, kind=body.kind, item_id=body.id)
            .on_conflict_do_nothing()
        )
    changed = stmt is not None and (await db.execute(stmt)).rowcount > 0
    out = await _out(db, actor, revision_id, doc)
    await db.commit()
    if changed:
        await _announce(settings, actor, revision_id)
    return out


async def reset(db: AsyncSession, settings: Settings, actor: Actor, revision_id: int) -> None:
    """Start over."""
    await readable_version(db, actor, revision_id)
    result = await db.execute(delete(GuideProgress).where(*_mine(actor, revision_id)))
    await db.commit()
    if result.rowcount:
        await _announce(settings, actor, revision_id)
