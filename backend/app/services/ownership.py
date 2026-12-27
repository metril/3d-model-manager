"""Who may change what: people edit only their own items, admins everything.

Rows with no owner (scanner adoptions, outside prints, deleted users) are
admin-only. Shared lists (suppliers, locations, materials, colours, stock
settings, synced slicer presets) may be added to by anyone holding the usual
permission; only admins change or delete them. Workers never call this: the
checks belong to what a user asks for.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SlicerProfile, User
from app.models.enums import ProfileSource
from app.services.permissions import Perm

if TYPE_CHECKING:
    from app.api.deps import AuthContext


def owns(ctx: AuthContext, owner_id: int | None) -> bool:
    """Admin, or the person who added the row."""
    return ctx.is_admin or (owner_id is not None and owner_id == ctx.user.id)


def can_edit(ctx: AuthContext, owner_id: int | None, perm: Perm | None = None) -> bool:
    """``owns`` plus, when given, the permission the change needs."""
    return (perm is None or ctx.can(perm)) and owns(ctx, owner_id)


def refusal(what: str, action: str) -> str:
    return f"Only the person who added this {what} or an admin can {action} it."


def require_edit(ctx: AuthContext, owner_id: int | None, what: str, action: str) -> None:
    if not owns(ctx, owner_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, refusal(what, action))


def require_shared_admin(ctx: AuthContext, what: str, action: str) -> None:
    """403 unless admin: changing a shared list changes it for everyone."""
    if not ctx.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Only an admin can {action} shared {what}.")


def is_shared(profile: SlicerProfile) -> bool:
    """Synced presets belong to everyone, whoever clicked Sync."""
    return profile.source is ProfileSource.SYNCED


def profile_owner(profile: SlicerProfile) -> int | None:
    return None if is_shared(profile) else profile.created_by_user_id


def require_profile_edit(ctx: AuthContext, profile: SlicerProfile, action: str) -> None:
    if is_shared(profile):
        require_shared_admin(ctx, "presets", action)
    else:
        require_edit(ctx, profile.created_by_user_id, "profile", action)


def profile_editor(ctx: AuthContext) -> Callable[[SlicerProfile], bool]:
    """``may this user overwrite that row?`` for imports running in a thread
    (captures plain values, not the request's ORM objects)."""
    admin, user_id = ctx.is_admin, ctx.user.id
    return lambda row: admin or (not is_shared(row) and row.created_by_user_id == user_id)


def split_editable[T](ctx: AuthContext, rows: Sequence[T]) -> tuple[list[T], list[T]]:
    """``(mine, others)`` for bulk actions over rows with an owner column."""
    mine: list[T] = []
    others: list[T] = []
    for row in rows:
        (mine if owns(ctx, row.created_by_user_id) else others).append(row)  # type: ignore[attr-defined]
    return mine, others


async def usernames(db: AsyncSession, ids: Iterable[int | None]) -> dict[int, str]:
    """``{user id: username}`` for a whole list response in one query."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = await db.execute(select(User.id, User.username).where(User.id.in_(wanted)))
    return {uid: name for uid, name in rows.all()}


async def stamp(
    db: AsyncSession,
    ctx: AuthContext,
    pairs: Sequence[tuple[Any, int | None]],
    perm: Perm | None = None,
) -> None:
    """Fill ``can_edit`` and ``created_by_username`` on ``(response, owner id)``
    pairs. An owner of ``None`` means admin only."""
    names = await usernames(db, [owner for _, owner in pairs])
    for out, owner in pairs:
        out.can_edit = can_edit(ctx, owner, perm)
        out.created_by_username = names.get(owner) if owner is not None else None


async def stamp_shared(
    db: AsyncSession, ctx: AuthContext, pairs: Sequence[tuple[Any, int | None]]
) -> None:
    """``stamp`` for shared lists: only admins edit; the creator is still named."""
    names = await usernames(db, [creator for _, creator in pairs])
    for out, creator in pairs:
        out.can_edit = ctx.is_admin
        out.created_by_username = names.get(creator) if creator is not None else None
