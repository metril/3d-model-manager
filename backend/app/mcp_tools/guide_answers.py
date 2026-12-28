"""Guide answers for MCP: compact JSON that leaves out what is empty, and never
more than ``BUDGET`` characters, with a cursor to go on. The rules are in
``services.guides``."""

from __future__ import annotations

import json

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import guide_builds, guide_comments, guides, part_holes
from app.services import guide_store as store
from app.services.guide_store import dumps
from app.services.library_ops import Actor

# Clients cut off or set aside answers above 50,000 characters.
BUDGET = 45_000
_CHUNK = 20  # steps read at a time
_PIECE = 20_000  # characters of a step too long for one answer; escaping doubles
_IDS = 200  # ids listed in an answer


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
            out["next_cursor"] = f"o.{ctx.version}.{n}"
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


async def _steps(db, ctx, ids: list[str] | None, cursor: str | None, limit: int | None) -> str:
    """Whole steps while they fit. One that alone is too long comes as pieces of
    its JSON text, one per answer: cursor ``v.ord.pos.piece.only``."""
    version, revision_id = ctx.version, ctx.revision_id
    out: dict = {"version": version}
    if ids is not None:
        if cursor is not None or limit is not None:
            raise guides._invalid("step_ids", "send step_ids, or cursor and limit, not both")
        if len(ids) > _IDS:
            raise guides._invalid("step_ids", f"at most {_IDS} step_ids")
    limit = guides._limit(limit, 50, 200)
    piece, only, after = None, False, None
    if cursor is not None:
        fields = 4 if cursor.count(".") == 4 else 2
        key = guides._cursor(cursor, version, fields)
        after = (key[0], key[1])
        if fields == 4:  # the step itself again
            piece, only, after = key[2], bool(key[3]), (key[0], key[1] - 1)
    steps: list[dict] = []
    # What else the answer may hold: the ids left over.
    used = 100 + (len(dumps(ids)) if ids is not None else 0)
    full = False
    while not full:
        rows = await store.ordered(
            db, revision_id, guides._STEP_OUT, after=after, ids=ids, limit=_CHUNK
        )
        for ord_, position, raw in rows:
            step = compact(json.loads(raw))
            text = dumps(step)
            if piece is not None or (not steps and used + len(text) > BUDGET):
                k = piece or 0
                pieces = -(-len(text) // _PIECE)
                steps.append(
                    {
                        "id": step["id"],
                        "piece": k + 1,
                        "pieces": pieces,
                        "json": text[k * _PIECE : (k + 1) * _PIECE],
                    }
                )
                alone = only or ids is not None
                if k + 1 < pieces:
                    out["next_cursor"] = f"{version}.{ord_}.{position}.{k + 1}.{int(alone)}"
                elif not alone:
                    out["next_cursor"] = f"{version}.{ord_}.{position}"
                full = True
                break
            if used + len(text) > BUDGET or (ids is None and len(steps) == limit):
                if ids is None:
                    out["next_cursor"] = f"{version}.{after[0]}.{after[1]}"
                full = True
                break
            used += len(text) + 1
            steps.append(step)
            after = (ord_, position)
        if len(rows) < _CHUNK:
            break
    out["steps"] = steps
    if ids is not None:
        got = {s["id"] for s in steps}
        if missing := [i for i in ids if i not in got]:
            known = {r[2] for r in await store.ordered(db, revision_id, "s.step_id", ids=missing)}
            if left := [i for i in missing if i in known]:
                out["remaining"] = left
            if unknown := [i[:100] for i in missing if i not in known]:
                out["unknown"] = unknown
    return dumps(out)


async def _warnings(db, ctx, cursor: str | None, limit: int | None) -> str:
    limit = guides._limit(limit, 100, guides.MAX_WARNINGS)
    while True:
        found, next_ = await guides.warnings_page(db, ctx, cursor, limit)
        values = [compact(w.model_dump(mode="json")) for w in found]
        head = compact({"version": ctx.version, "next_cursor": next_ and f"w.{next_}"})
        out = dumps(head | {"warnings": values})
        if len(out) <= BUDGET or limit == 1:
            return out
        limit //= 2


async def _comments(db, actor, version_id: int, cursor: str | None, limit: int | None) -> str:
    limit = guides._limit(limit, 50, 200)
    while True:
        page = await guide_comments.open_page(db, actor, version_id, None, cursor, limit)
        values = [compact(c.model_dump(mode="json")) for c in page.items]
        next_ = page.next_cursor and f"c.{page.next_cursor}"
        head = compact({"note": page.note, "next_cursor": next_})
        out = dumps(head | {"comments": values})
        if len(out) <= BUDGET or limit == 1:
            return out
        limit //= 2


_BUILD_NOTE = (
    "Progress and cost of the signed-in person's own build. You cannot print; "
    "tell the person what is missing."
)


async def _build(db, settings, actor: Actor, version_id: int, cursor: str | None) -> str:
    """Parts with something missing first, then the rest, then bought items."""
    if cursor is not None and not cursor.isdecimal():
        raise guides._invalid("cursor", "not a next_cursor of a build")
    start = int(cursor or 0)
    out = await guide_builds.read(db, settings, actor, version_id)
    _, _, row = await guides.open_guide(db, actor, version_id)
    names = {p["id"]: p["name"] for p in row.doc["parts"]}
    bought = {i["id"]: i["name"] or i.get("hardware_name") for i in row.doc["items"]}
    lines = [
        ("parts", compact({"name": names.get(p.id)} | p.model_dump(mode="json")))
        for p in sorted(out.parts, key=lambda p: p.missing == 0)
    ]
    lines += [
        ("items", compact({"name": bought.get(i.id)} | i.model_dump(mode="json")))
        for i in out.items
    ]
    cost = out.cost.model_dump(mode="json")
    if len(cost["unpriced"]) > 40:
        cost["unpriced_total"] = len(cost["unpriced"])
        cost["unpriced"] = cost["unpriced"][:40]
    head = {"note": _BUILD_NOTE} | compact(
        out.model_dump(mode="json", include={"id", "copies", "started_at", "reading"})
        | {"cost": cost}
    )
    size, page = len(dumps(head)), 0
    for name, line in lines[start:]:
        size += len(dumps(line)) + 1
        if size > BUDGET and page:
            break
        head.setdefault(name, []).append(line)
        page += 1
    if start + page < len(lines):
        head["next_cursor"] = f"b.{start + page}"
    return dumps(head)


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
    comments: bool = False,
    build: bool = False,
) -> str:
    model, revision_id, row = await guides.open_guide(db, actor, version_id)
    # A cursor says by its start which list it is of, whatever else is asked.
    kind, _, rest = (cursor or "").partition(".")
    if kind == "b" or build:
        if outline or step_ids or limit is not None or warnings or comments:
            raise guides._invalid("build", "build goes with cursor only")
        return await _build(db, settings, actor, version_id, rest if kind == "b" else cursor)
    if kind == "c" or comments:
        start = rest if kind == "c" else cursor
        return await _comments(db, actor, version_id, start, limit)
    wants_whole = not (outline or warnings or step_ids or cursor or limit is not None)
    await db.commit()  # never wait for a slot holding a connection
    async with guides.large(row.size if wants_whole else 0), guides.snapshot(db):
        _, _, row = await guides.open_guide(db, actor, version_id)
        ctx = await guides._context(db, actor, model, revision_id, row.version, row.doc)
        if kind == "w" or warnings:
            return await _warnings(db, ctx, rest if kind == "w" else cursor, limit)
        if kind == "o":
            outline, cursor = True, rest
        if not outline and (step_ids is not None or cursor is not None or limit is not None):
            return await _steps(db, ctx, step_ids, cursor, limit)
        note = None
        if not outline:
            if whole := await _full(db, ctx, row.size):
                return whole
            note = "Too long to send whole: this is the outline. Read steps with step_ids or limit."
        count = await guides.stored_count(db, settings, ctx, row)
        return await _outline(db, ctx, count, cursor, note)


async def holes(
    db: AsyncSession,
    settings,
    actor: Actor,
    version_id: int,
    components: list[str] | None,
    min_d: float | None,
    max_d: float | None,
    cursor: str | None,
    limit: int | None,
) -> str:
    """A page of holes that fits the budget."""
    limit = 100 if limit is None else limit
    while True:
        page = await part_holes.page(
            db, settings, actor, version_id, components, min_d, max_d, cursor, limit
        )
        out = dumps(page.model_dump(mode="json", exclude_none=True))
        if len(out) <= BUDGET or limit <= 1:
            return out
        limit //= 2


def saved(result: guides.Saved) -> str:
    """The ids, not the steps that the caller has just sent."""
    out: dict = {"version": result.version}
    lists = {"steps": [json.loads(s)["id"] for s in result.steps], "removed": result.removed}
    for name, ids in lists.items():
        if ids:
            out[name] = ids[:_IDS]
        if len(ids) > _IDS:
            out[f"{name}_total"] = len(ids)
    warnings = [compact(w.model_dump(mode="json")) for w in result.warnings]
    while len(dumps(warnings)) > BUDGET // 3:
        warnings = warnings[: len(warnings) // 2]
    if warnings:
        out["warnings"] = warnings
    return dumps(out)
