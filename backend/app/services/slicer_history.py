"""History of slicer profiles and print recipes: one row per edit, holding
what the edit replaced, who made it and how it arrived. Host settings and
scripts are never stored. About ``KEEP`` versions stay (see ``_prune``)."""

from __future__ import annotations

import copy
from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models import PrintRecipe, SlicerProfile, SlicerVersion
from app.models.enums import ProfileSource
from app.pipeline.sanitize3mf import UNSAFE_KEYS
from app.services.mcp_guard import current_origin
from app.services.ownership import usernames
from app.services.profile_sanitize import sanitize_profile

KEEP = 50
_FIELDS: dict[type, tuple[str, ...]] = {
    SlicerProfile: ("name", "kind", "printer_model", "nozzle_mm", "data", "source"),
    PrintRecipe: (
        "name",
        "printer_profile_id",
        "process_profile_id",
        "filament_profile_ids",
        "bed_type",
        "options",
        "target_printer_id",
        "target_printer_model",
        "fanout",
        "n",
    ),
}


def lock(session: Session, row: SlicerProfile | PrintRecipe) -> None:
    """Re-read ``row`` under a row lock, before ``snapshot``, so that edits of
    one row take turns. ``FOR NO KEY UPDATE``: queueing a recipe isn't held up."""
    session.refresh(row, with_for_update={"key_share": True})


def snapshot(row: SlicerProfile | PrintRecipe) -> dict:
    """The row's content, cleaned. Take it before changing the row."""
    out = {f: copy.deepcopy(getattr(row, f)) for f in _FIELDS[type(row)]}
    if isinstance(out.get("data"), dict):
        data = {k: v for k, v in out["data"].items() if k not in UNSAFE_KEYS}
        out["data"] = sanitize_profile(data)[0]
    return out


def record(
    session: Session,
    row: SlicerProfile | PrintRecipe,
    before: dict,
    user_id: int | None,
) -> None:
    """Add a version if ``row`` no longer matches ``before``; the caller holds
    ``lock`` and commits. A row still ``synced`` is a copy of the slicer's own."""
    if snapshot(row) == before or getattr(row, "source", None) is ProfileSource.SYNCED:
        return
    _add(session, row, before, user_id)


def record_created(
    session: Session,
    row: SlicerProfile | PrintRecipe,
    user_id: int | None,
    copied_from: dict | None = None,
) -> None:
    """Note who made a new row over MCP, and from what: nothing came before it."""
    _add(session, row, {"copied_from": copied_from} if copied_from else {}, user_id)


def _is_creation(snap: dict) -> bool:
    return not snap or "copied_from" in snap


def _add(
    session: Session, row: SlicerProfile | PrintRecipe, before: dict, user_id: int | None
) -> None:
    owner = "profile_id" if isinstance(row, SlicerProfile) else "recipe_id"
    mine = getattr(SlicerVersion, owner) == row.id
    version = (session.scalar(select(func.max(SlicerVersion.version)).where(mine)) or 0) + 1
    origin = current_origin()
    session.add(
        SlicerVersion(
            **{owner: row.id},
            version=version,
            snapshot=before,
            user_id=user_id,
            via=origin.via,
            via_id=origin.via_id,
            via_label=origin.via_label,
        )
    )
    _prune(session, mine)


def _prune(session: Session, mine) -> None:
    """Down to ``KEEP``, never losing the person's undo to AI edits: the first
    AI version stays for good. An AI edit only pushes out AI edits that follow
    another one (so what a person had before each run of them stays, even past
    ``KEEP``); a person's edit pushes those out first, then the oldest."""
    rows = session.execute(
        select(SlicerVersion.version, SlicerVersion.via).where(mine).order_by(SlicerVersion.version)
    ).all()
    excess = len(rows) - KEEP
    if excess <= 0:
        return
    by_ai = rows[-1].via != "app"
    first_ai = next((v for v, via in rows if via != "app"), None)
    repeats, others = [], []
    after_ai = False
    for version, via in rows[:-1]:
        is_ai = via != "app"
        if version != first_ai:
            if is_ai and after_ai:
                repeats.append(version)
            elif not by_ai:
                others.append(version)
        after_ai = is_ai
    drop = (repeats + others)[:excess]
    session.execute(delete(SlicerVersion).where(mine, SlicerVersion.version.in_(drop)))


async def stamp(db: AsyncSession, owner, pairs: list[tuple[object, int]]) -> None:
    """Fill ``changed_by`` and ``changed_by_ai`` of ``(response, row id)`` pairs
    from each row's newest version; ``owner`` is the version's foreign key."""
    ids = [row_id for _, row_id in pairs]
    if not ids:
        return
    newest = await db.execute(
        select(owner, SlicerVersion.user_id, SlicerVersion.via)
        .where(owner.in_(ids))
        .order_by(owner, SlicerVersion.version.desc())
        .distinct(owner)
    )
    found = {row_id: (user_id, via) for row_id, user_id, via in newest.all()}
    names = await usernames(db, [user_id for user_id, _ in found.values()])
    for out, row_id in pairs:
        if row_id in found:
            user_id, via = found[row_id]
            out.changed_by = names.get(user_id)
            out.changed_by_ai = via != "app"


async def version_of(db: AsyncSession, owner, row_id: int, version: int) -> dict:
    """What ``version`` replaced."""
    found = await db.scalar(
        select(SlicerVersion.snapshot).where(owner == row_id, SlicerVersion.version == version)
    )
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    if _is_creation(found):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "nothing came before this version"
        )
    return found


async def recent_changes(
    db: AsyncSession, recipe_ids: Sequence[int], *, limit: int
) -> dict[int, list[tuple[int, str, bool, list[str]]]]:
    """``entries`` for many recipes in one query, newest first and without
    names: ``(version, at, by_ai, changed keys)``, creations left out."""
    if not recipe_ids:
        return {}
    ranked = (
        select(
            SlicerVersion.id,
            func.row_number()
            .over(partition_by=SlicerVersion.recipe_id, order_by=SlicerVersion.version.desc())
            .label("rank"),
        )
        .where(SlicerVersion.recipe_id.in_(recipe_ids))
        .subquery()
    )
    rows = await db.execute(
        select(PrintRecipe, SlicerVersion)
        .join(SlicerVersion, SlicerVersion.recipe_id == PrintRecipe.id)
        .join(ranked, ranked.c.id == SlicerVersion.id)
        .where(ranked.c.rank <= limit)
        .order_by(PrintRecipe.id, SlicerVersion.version.desc())
    )
    out: dict[int, list[tuple[int, str, bool, list[str]]]] = {}
    # Per recipe: the state and version that follow the one being read.
    newer: dict[int, tuple[dict, int]] = {}
    for recipe, v in rows.tuples():
        after, above = newer.get(recipe.id) or (snapshot(recipe), None)
        newer[recipe.id] = (v.snapshot, v.version)
        if _is_creation(v.snapshot):
            continue
        # Pruned versions in between: the changes are not all this author's.
        gap = above is not None and above != v.version + 1
        keys = [c["key"] for c in _changes(v.snapshot, after)]
        entry = (v.version, v.created_at.isoformat(), not gap and v.via != "app", keys)
        out.setdefault(recipe.id, []).append(entry)
    return out


def _changes(before: dict, after: dict) -> list[dict]:
    out = []
    for field, old in before.items():
        new = after.get(field)
        if old == new:
            continue
        if field != "data":
            out.append({"key": field, "before": old, "after": new})
            continue
        for key in sorted((old or {}).keys() | (new or {}).keys()):
            a, b = (old or {}).get(key), (new or {}).get(key)
            if a != b:
                out.append({"key": key, "before": a, "after": b})
    return out


async def entries(
    db: AsyncSession, row: SlicerProfile | PrintRecipe, *, limit: int | None = None
) -> list[dict]:
    """Newest first: who changed what. ``version`` is what a restore takes."""
    owner = SlicerVersion.profile_id if isinstance(row, SlicerProfile) else SlicerVersion.recipe_id
    rows = (
        await db.scalars(
            select(SlicerVersion)
            .where(owner == row.id)
            .order_by(SlicerVersion.version.desc())
            .limit(limit)
        )
    ).all()
    names = await usernames(db, [v.user_id for v in rows])
    after = snapshot(row)
    out = []
    newer = None
    for v in rows:
        created = _is_creation(v.snapshot)
        # Pruned versions in between: the changes are not all this author's.
        gap = not created and newer is not None and newer != v.version + 1
        out.append(
            {
                "version": v.version,
                "at": v.created_at.isoformat(),
                "by": None if gap else names.get(v.user_id),
                "by_ai": not gap and v.via != "app",
                "via_label": None if gap else v.via_label,
                "created": created,
                "gap": gap,
                "copied_from": v.snapshot.get("copied_from"),
                "changes": [] if created else _changes(v.snapshot, after),
            }
        )
        after, newer = v.snapshot, v.version
    return out
