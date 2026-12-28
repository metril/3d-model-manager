"""Steps as rows: what is derived from one, its place in the document, and what
it refers to (``guide_uses``). The rules are in ``services.guides``."""

from __future__ import annotations

import json
from collections.abc import Sequence

from sqlalchemy import delete, insert, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import GuideStep, GuideUse

BATCH = 200

# Sections in document order, as the table ``sec(id, ord)``.
SECTIONS = (
    "(select value->>'id' as id, ordinality as ord from revision_guides, "
    "jsonb_array_elements(doc->'sections') with ordinality "
    "where revision_id = :revision) sec"
)


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def summarise(step: dict) -> dict:
    named: dict[str, set[int] | None] = {}
    for action in step["actions"]:
        for entry in (*action["adds"], *action["moves"]):
            cid, picked = entry["component"], entry["placements"]
            if picked is None or named.get(cid, set()) is None:
                named[cid] = None
            else:
                named.setdefault(cid, set()).update(picked)
    return {
        "id": step["id"],
        "title": step["title"],
        "minutes": step["minutes"],
        "difficulty": step["difficulty"],
        "action_count": len(step["actions"]),
        "actions": [a["id"] for a in step["actions"]],
        "parts": step["parts"],
        "hardware": [{"item": h["item"], "quantity": h["quantity"]} for h in step["hardware"]],
        "photos": [p["path"] for p in step["photos"]],
        "components": {k: None if v is None else sorted(v) for k, v in named.items()},
    }


def motion(step: dict) -> list[dict]:
    keys = ("id", "adds", "moves", "camera")
    return [{k: action[k] for k in keys} for action in step["actions"]]


def uses(step: dict) -> list[tuple[str, str, object, str | None]]:
    """``(kind, ref, quantity, action id)`` in the order warnings report them.
    A component's quantity is the highest placement named, else -1."""
    out: list[tuple] = [("photo", p["path"], None, None) for p in step["photos"]]
    out += [("part", p["part"], p["quantity"], None) for p in step["parts"]]
    out += [("item", h["item"], repr(h["quantity"]), None) for h in step["hardware"]]
    placements: set[str] = set()
    for action in step["actions"]:
        out.append(("action", action["id"], None, action["id"]))
        highest: dict[str, int] = {}
        for entry in (*action["adds"], *action["moves"]):
            cid = entry["component"]
            picked = entry["placements"] or []
            highest[cid] = max(highest.get(cid, -1), *picked, -1)
            placements.update(f"{p}:{cid}" for p in picked)
        out += [("component", cid, n, action["id"]) for cid, n in highest.items()]
    return out + [("placement", ref, None, None) for ref in sorted(placements)]


def step_row(revision_id: int, section_id: str, position: int, step: dict, version: int) -> dict:
    content = dumps(step)
    return {
        "revision_id": revision_id,
        "step_id": step["id"],
        "section_id": section_id,
        "position": position,
        "content": step,
        "summary": summarise(step),
        "motion": motion(step),
        "size": len(content.encode()),
        "version": version,
    }


async def add_uses(db: AsyncSession, revision_id: int, steps: Sequence[dict]) -> None:
    rows = [
        {
            "revision_id": revision_id,
            "step_id": step["id"],
            "kind": kind,
            "ref": ref,
            "quantity": quantity,
            "action_id": action,
            "seq": seq,
        }
        for step in steps
        for seq, (kind, ref, quantity, action) in enumerate(uses(step))
    ]
    for i in range(0, len(rows), BATCH * 5):
        await db.execute(insert(GuideUse), rows[i : i + BATCH * 5])


async def drop_uses(db: AsyncSession, revision_id: int, step_ids: list[str] | None = None) -> None:
    stmt = delete(GuideUse).where(GuideUse.revision_id == revision_id)
    if step_ids is not None:
        stmt = stmt.where(GuideUse.step_id.in_(step_ids))
    await db.execute(stmt)


async def drop_steps(db: AsyncSession, revision_id: int, step_ids: list[str]) -> None:
    await db.execute(
        delete(GuideStep).where(
            GuideStep.revision_id == revision_id, GuideStep.step_id.in_(step_ids)
        )
    )


async def ordered(
    db: AsyncSession,
    revision_id: int,
    columns: str,
    *,
    after: tuple[int, int] | None = None,
    ids: list[str] | None = None,
    limit: int | None = None,
) -> list:
    """Steps in document order, each row led by ``(section ord, position)``."""
    where = ["s.revision_id = :revision"]
    params: dict = {"revision": revision_id}
    if after is not None:
        where.append("(sec.ord, s.position) > (:ord, :position)")
        params |= {"ord": after[0], "position": after[1]}
    if ids is not None:
        where.append("s.step_id = any(:ids)")
        params["ids"] = ids
    tail = ""
    if limit is not None:
        tail, params["limit"] = " limit :limit", limit
    sql = (
        f"select sec.ord, s.position, {columns} from guide_steps s "
        f"join {SECTIONS} on sec.id = s.section_id where {' and '.join(where)} "
        f"order by sec.ord, s.position{tail}"
    )
    return (await db.execute(text(sql), params)).all()
