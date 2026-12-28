"""Guide answers for MCP: compact JSON that leaves out what is empty, and never
more than ``BUDGET`` characters, with a cursor to go on. The rules are in
``services.guides``."""

from __future__ import annotations

import json

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import guide_store as store
from app.services import guides
from app.services.guide_store import dumps
from app.services.library_ops import Actor

# Clients cut off or set aside answers above 50,000 characters.
BUDGET = 45_000
_CHUNK = 20  # steps read at a time


def compact(value):
    """Without nulls, empty texts, empty lists and empty objects."""
    if isinstance(value, dict):
        out = ((k, compact(v)) for k, v in value.items())
        return {k: v for k, v in out if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [compact(v) for v in value]
    return value


def _lists(ctx: guides.Context) -> dict[str, list]:
    return {
        "notes": compact(ctx.head["notes"]),
        "parts": [compact(p.model_dump(mode="json")) for p in ctx.parts],
        # The catalogue entry is left out: the name and id say which it is.
        "items": [compact(i.model_dump(mode="json", exclude={"hardware"})) for i in ctx.items],
        "tools": compact(ctx.head["tools"]),
    }


def _slim(summary: dict) -> dict:
    out = {k: summary[k] for k in ("id", "title", "minutes", "difficulty")}
    return compact(out | {"actions": summary["action_count"]})


async def _outline(db, ctx, count: int | None, cursor: str | None, note: str | None) -> str:
    """The lists, then sections and their steps, as one stream in pages."""
    rows = await store.ordered(db, ctx.revision_id, "s.section_id, s.summary")
    steps: dict[str, list] = {}
    for _, _, section, summary in rows:
        steps.setdefault(section, []).append(summary)
    entries = [(name, entry) for name, values in _lists(ctx).items() for entry in values]
    for section in ctx.head["sections"]:
        entries.append(("section", section))
        entries += [("step", _slim(s) | {"_in": section}) for s in steps.get(section["id"], ())]
    key = guides._cursor(cursor, ctx.version, 1)
    start = key[0] if key else 0

    out: dict = {"version": ctx.version}
    if start == 0:
        out |= compact({"warning_count": count, "note": note})
        out["steps"] = len(rows)
    used = len(dumps(out)) + 100
    for n in range(start, len(entries)):
        kind, entry = entries[n]
        entry = dict(entry)
        parent = entry.pop("_in", None)
        size = len(dumps(entry)) + 1
        if used + size > BUDGET and n > start:
            out["next_cursor"] = f"{ctx.version}.{n}"
            break
        used += size
        if kind == "section":
            out.setdefault("sections", []).append(entry)
        elif kind == "step":
            sections = out.setdefault("sections", [])
            if not sections or sections[-1]["id"] != parent["id"]:
                sections.append(dict(parent))  # continued from the page before
            sections[-1].setdefault("steps", []).append(entry)
        else:
            out.setdefault(kind, []).append(entry)
    return dumps(out)


def _cut(step: dict, first: int) -> tuple[dict, int | None]:
    """A step that alone is too long: as many actions from ``first`` as fit."""
    actions = step.get("actions", [])
    out = {k: v for k, v in step.items() if k != "actions"}
    if first:  # the rest was in the answer before
        out = {k: out[k] for k in ("id", "section", "version")}
    used, taken = len(dumps(out)) + 200, []
    for action in actions[first:]:
        size = len(dumps(action)) + 1
        if used + size > BUDGET and taken:
            break
        used += size
        taken.append(action)
    end = first + len(taken)
    out |= {"actions": taken, "actions_from": first, "action_count": len(actions)}
    return out, end if end < len(actions) else None


async def _steps(db, ctx, ids: list[str] | None, cursor: str | None, limit: int | None) -> str:
    version, revision_id = ctx.version, ctx.revision_id
    out: dict = {"version": version}
    if ids is not None:
        if cursor is not None or limit is not None:
            raise guides._invalid("step_ids", "send step_ids, or cursor and limit, not both")
        if len(ids) > 200:
            raise guides._invalid("step_ids", "at most 200 step_ids")
    limit = guides._limit(limit, 50, 200)
    first = 0
    after = None
    if cursor is not None:
        fields = 3 if cursor.count(".") == 3 else 2
        key = guides._cursor(cursor, version, fields)
        first = key[2] if fields == 3 else 0
        after = (key[0], key[1] - 1) if fields == 3 else (key[0], key[1])
    steps: list[dict] = []
    used, full = 100, False
    while not full:
        rows = await store.ordered(
            db, revision_id, guides._STEP_OUT, after=after, ids=ids, limit=_CHUNK
        )
        for ord_, position, raw in rows:
            step = compact(json.loads(raw))
            size = len(dumps(step)) + 1
            if first or (not steps and used + size > BUDGET):
                step, more = _cut(step, first)
                steps.append(step)
                if more is not None:
                    out["next_cursor"] = f"{version}.{ord_}.{position}.{more}"
                    full = True
                    break
                first, used = 0, used + len(dumps(step))
                after = (ord_, position)
                continue
            if used + size > BUDGET or (ids is None and len(steps) == limit):
                if ids is None:
                    out["next_cursor"] = f"{version}.{after[0]}.{after[1]}"
                full = True
                break
            used += size
            steps.append(step)
            after = (ord_, position)
        if len(rows) < _CHUNK:
            break
    out["steps"] = steps
    if ids is not None:
        got = {s["id"] for s in steps}
        stmt_ids = [i for i in ids if i not in got]
        if stmt_ids:
            known = {r[2] for r in await store.ordered(db, revision_id, "s.step_id", ids=stmt_ids)}
            if left := [i for i in stmt_ids if i in known]:
                out["remaining"] = left
            if unknown := [i for i in stmt_ids if i not in known]:
                out["unknown"] = unknown
    return dumps(out)


async def _warnings(db, ctx, cursor: str | None, limit: int | None) -> str:
    limit = guides._limit(limit, 100, guides.MAX_WARNINGS)
    while True:
        found, next_ = await guides.warnings_page(db, ctx, cursor, limit)
        values = [compact(w.model_dump(mode="json")) for w in found]
        out = dumps(compact({"version": ctx.version, "next_cursor": next_}) | {"warnings": values})
        if len(out) <= BUDGET or limit == 1:
            return out
        limit //= 2


async def _full(db, ctx, size: int) -> str | None:
    """The whole guide, when it fits."""
    if size > 3 * BUDGET:
        return None
    steps = await guides._by_section(db, ctx.revision_id, "s.content::text")
    warnings = await guides.capped_warnings(db, ctx)

    def build() -> str:
        sections = [
            s | {"steps": [compact(json.loads(x)) for x in steps.get(s["id"], ())]}
            for s in ctx.head["sections"]
        ]
        out = {"version": ctx.version} | compact(
            _lists(ctx)
            | {"sections": sections}
            | {"warnings": [w.model_dump(mode="json") for w in warnings]}
        )
        return dumps(out)

    out = await anyio.to_thread.run_sync(build)
    return out if len(out) <= BUDGET else None


async def get(
    db: AsyncSession,
    settings,
    actor: Actor,
    version_id: int,
    *,
    outline: bool,
    step_ids: list[str] | None,
    cursor: str | None,
    limit: int | None,
    warnings: bool,
) -> str:
    model, revision_id, row = await guides.open_guide(db, actor, version_id)
    ctx = await guides._context(db, actor, model, revision_id, row.version, row.doc)
    if warnings:
        return await _warnings(db, ctx, cursor, limit)
    if not outline and (step_ids is not None or cursor is not None or limit is not None):
        return await _steps(db, ctx, step_ids, cursor, limit)
    note = None
    if not outline:
        async with guides.large(row.size):
            if whole := await _full(db, ctx, row.size):
                return whole
        note = "Too long to send whole: this is the outline. Read steps with step_ids or limit."
    _, inputs, count = await guides._read_tag(db, revision_id, row)
    if count is None:
        await guides._count_later(settings, revision_id, inputs)
    return await _outline(db, ctx, count, cursor, note)


def saved(result: guides.Saved) -> str:
    """The ids, not the steps that the caller has just sent."""
    out = {"version": result.version}
    out |= compact(
        {"steps": [json.loads(s)["id"] for s in result.steps], "removed": result.removed}
    )
    warnings = [compact(w.model_dump(mode="json")) for w in result.warnings]
    while len(dumps(warnings)) > BUDGET // 2:
        warnings = warnings[: len(warnings) // 2]
    if warnings:
        out["warnings"] = warnings
    return dumps(out)
