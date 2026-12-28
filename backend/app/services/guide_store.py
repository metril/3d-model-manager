"""Steps as rows: what is derived from one, its place in the document, and what
it refers to (``guide_uses``). The rules are in ``services.guides``."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence

from sqlalchemy import ColumnElement, Text, any_, bindparam, cast, delete, insert, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import GuideStep, GuideUse

BATCH = 200
BATCH_BYTES = 1024 * 1024  # of steps written at a time
# Positions are apart, so that a step goes between two without moving others.
GAP = 1 << 20
FIRST = 1 << 40

# Sections in document order, as the table ``sec(id, ord)``. Materialized:
# joined directly, the head would be decoded again for every row.
WITH_SECTIONS = (
    "with sec as materialized (select value->>'id' as id, ordinality as ord "
    "from revision_guides, jsonb_array_elements(doc->'sections') with ordinality "
    "where revision_id = :revision) "
)


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def places_of(step: dict) -> Iterable[tuple[dict, dict]]:
    """``(action, place)``, in order."""
    for action in step["actions"]:
        for place in action.get("places") or ():
            yield action, place


def summarise(step: dict) -> dict:
    placed: dict[str, int] = {}
    for _, place in places_of(step):
        placed[place["item"]] = placed.get(place["item"], 0) + len(place["at"])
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
        "placed": [{"item": k, "count": n} for k, n in placed.items()],
    }


def motion(step: dict) -> list[dict]:
    keys = ("id", "adds", "moves", "places", "camera")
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
        # After the action's moves: ``seq`` then says which of two comes first.
        for place in action.get("places") or ():
            out.append(("place", place["id"], len(place["at"]), action["id"]))
            out.append(("placed", place["item"], len(place["at"]), action["id"]))
    return out + [("placement", ref, None, None) for ref in sorted(placements)]


def among(column, values) -> ColumnElement[bool]:
    """``column in values`` as one parameter, however many there are."""
    return column == any_(bindparam(None, list(values), type_=ARRAY(Text), unique=True))


_JSON = ("content", "summary", "motion")


def insert_steps():
    """For rows of ``step_row``: their JSON is already text."""
    return insert(GuideStep.__table__).values(
        {name: cast(bindparam(f"json_{name}", type_=Text), JSONB) for name in _JSON}
    )


def step_row(revision_id: int, section_id: str, position: int, step: dict, version: int) -> dict:
    """Encodes the step: call it off the event loop."""
    content = dumps(step)
    return {
        "revision_id": revision_id,
        "step_id": step["id"],
        "section_id": section_id,
        "position": position,
        "json_content": content,
        "json_summary": dumps(summarise(step)),
        "json_motion": dumps(motion(step)),
        "size": len(content.encode()),
        "version": version,
    }


def use_rows(revision_id: int, steps: Sequence[dict]) -> list[dict]:
    return [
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


async def add_uses(db: AsyncSession, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH * 5):
        await db.execute(insert(GuideUse), rows[i : i + BATCH * 5])


async def drop_uses(db: AsyncSession, revision_id: int, step_ids: list[str] | None = None) -> None:
    stmt = delete(GuideUse).where(GuideUse.revision_id == revision_id)
    if step_ids is not None:
        stmt = stmt.where(among(GuideUse.step_id, step_ids))
    await db.execute(stmt)


async def drop_steps(db: AsyncSession, revision_id: int, step_ids: list[str]) -> None:
    await db.execute(
        delete(GuideStep).where(
            GuideStep.revision_id == revision_id, among(GuideStep.step_id, step_ids)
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
        where.append("(sec.ord, s.position) > (cast(:ord as bigint), cast(:position as bigint))")
        params |= {"ord": after[0], "position": after[1]}
    if ids is not None:
        where.append("s.step_id = any(:ids)")
        params["ids"] = ids
    tail = ""
    if limit is not None:
        tail, params["limit"] = " limit :limit", limit
    sql = (
        f"{WITH_SECTIONS}select sec.ord, s.position, {columns} from guide_steps s "
        f"join sec on sec.id = s.section_id where {' and '.join(where)} "
        f"order by sec.ord, s.position{tail}"
    )
    return (await db.execute(text(sql), params)).all()
