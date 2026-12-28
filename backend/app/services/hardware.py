"""The shared hardware catalogue: identity, names, search, and who may change
it. Callers hold no rules."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import HardwareItem, HardwareSource, HardwareStock, RevisionGuide
from app.schemas.hardware import (
    HardwareAddOut,
    HardwareBatch,
    HardwareEntryIn,
    HardwareOut,
    HardwarePage,
    HardwarePatchIn,
    HardwareResult,
    HardwareSourceIn,
    HardwareSourceOut,
    Spec,
    thread_form,
)
from app.services import events, file_ops
from app.services.assemblies import ValidationOpError, parse_body
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp

MAX_NEW_PER_HOUR = 1000

_SCREW_HEADS = {"socket": "ISO 4762", "button": "ISO 7380", "countersunk": "ISO 10642"}
_SCREW_HEADS |= {"hex": "ISO 4017"}
_WASHERS = {"flat": "ISO 7089", "large": "ISO 7093"}
_ALIASES = {
    ("screw", "socket"): "shcs din912",
    ("screw", "button"): "bhcs",
    ("screw", "countersunk"): "fhcs din7991",
    ("nut", "hex"): "din934",
    ("nut", "lock"): "din985",
    ("washer", "flat"): "din125",
}


# -- identity and name ----------------------------------------------------


def _num(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _name(s: dict[str, Any]) -> str:
    size = lambda *keys: " x ".join(_num(s[k]) for k in keys)  # noqa: E731
    match s["category"]:
        case "screw":
            kind = "Set screw" if s["head"] == "set" else f"Screw, {s['head']} head"
            name = f"{kind}, {s['thread']} x {size('length')}"
        case "nut":
            style = "T-slot" if s["style"] == "t_slot" else s["style"].replace("_", " ")
            name = f"Nut, {style}, {s['thread']}"
        case "washer":
            name = f"Washer, {s['style']}, {s['thread']}"
        case "insert":
            od = size("outside_diameter")
            name = f"Heat-set insert, {s['thread']} x {size('length')}, OD {od}"
        case "standoff":
            ends = s["ends"].replace("_", "-")
            name = f"Standoff, {ends}, {s['thread']} x {size('length')}"
        case "magnet":
            keys = ("diameter",) if s["shape"] == "disc" else ("length", "width")
            name = f"Magnet, {size(*keys, 'thickness')}"
        case _:
            name = f"Bearing {s['code']}"
    extras = [
        "self-tapping" if s.get("self_tapping") else None,
        s.get("drive"),
        s.get("grade"),
        s.get("material"),
        s.get("finish"),
    ]
    return ", ".join([name, *(e for e in extras if e)])


def _standard(s: dict[str, Any]) -> str | None:
    """Metric parts only; nothing is guessed."""
    if not s.get("thread", "").startswith("M"):
        return None
    match s["category"]:
        case "screw" if not s.get("self_tapping"):
            return _SCREW_HEADS.get(s["head"])
        case "nut" if s["style"] == "hex":
            return "ISO 4032"
        case "washer":
            return _WASHERS.get(s["style"])
    return None


def build(spec: Spec) -> dict[str, Any]:
    """``category, spec, key, name, standard`` of a catalogue entry."""
    data = {
        k: int(v) if isinstance(v, float) and v.is_integer() else v
        for k, v in spec.model_dump(exclude_none=True).items()
        if v is not False
    }
    fields = []
    for field, value in sorted(data.items()):
        if field == "category":
            continue
        if isinstance(value, str):
            value = " ".join(value.lower().split()).replace("|", "/")
        else:
            value = _num(value)
        fields.append(f"{field}={value}")
    return {
        "category": data["category"],
        "spec": data,
        "key": "|".join([data["category"], *fields]),
        "name": _name(data),
        "standard": _standard(data),
    }


# -- search ---------------------------------------------------------------


def _words(text: str) -> list[str]:
    """Query and entry alike: ``M3x8mm`` and ``m3 x 8`` both become ``m3``, ``8``."""
    text = text.lower().replace("×", "x")
    text = re.sub(r"\bm[0-9.]+x[0-9.]+", lambda m: thread_form(m[0]).lower(), text)
    text = re.sub(r"(?<=[\d\s])x(?=[\d\s])", " ", text)
    text = re.sub(r"(?<=\d)\s*mm\b", "", text)
    text = re.sub(r"\b(din|iso)[\s-]*(?=\d)", r"\1", text)
    text = re.sub(r"\bod(?=\d)", "od ", text)
    # Not the hyphen of 4-40.
    text = re.sub(r"(?<=[a-z])-(?=[a-z])|-(?=\d*[a-z])", " ", text)
    return [_word(w) for w in re.split(r"[\s,()]+", text) if w]


def _word(word: str) -> str:
    if re.fullmatch(r"\d+\.\d+", word):
        return _num(float(word))
    if re.match(r"(m|st)\d|#?\d+(/\d+)?-\d+$", word):
        return thread_form(word).lower()
    # "screws" finds "screw"; "brass" stays.
    if len(word) > 3 and word.isalpha() and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _matches(row: HardwareItem, query: list[str]) -> bool:
    spec = row.spec
    alias = _ALIASES.get((row.category, spec.get("head") or spec.get("style")), "")
    makers = [t for s in row.sources for t in (s.brand, s.part_number)]
    text = (row.name, row.standard, *makers, spec.get("code"), alias)
    words = _words(" ".join(t for t in text if t))
    words += [w[3:] for w in words if re.match(r"(din|iso)\d", w)]  # "4762" alone
    return all(
        # A number is a size: whole words only, so "m3 8" never finds M3 x 18.
        token in words
        if any(c.isdigit() for c in token)
        else any(w.startswith(token) for w in words)
        for token in query
    )


def _natural(name: str) -> list:
    return [float(p) if i % 2 else p for i, p in enumerate(re.split(r"(\d+(?:\.\d+)?)", name))]


def out(row: HardwareItem) -> HardwareOut:
    return HardwareOut.model_validate(row, from_attributes=True)


async def search_many(
    db: AsyncSession,
    queries: list[str | None],
    *,
    category: str | None = None,
    page: int = 1,
    page_size: int = 100,
    start: int | None = None,
) -> list[HardwarePage]:
    """One page per query, from one reading of the catalogue."""
    if not (1 <= page <= 1_000_000 and 1 <= page_size <= 200):
        raise OpError(422, "invalid", "page must be 1-1000000 and page_size 1-200")
    if not 1 <= len(queries) <= 20:
        raise OpError(422, "invalid", "q takes 1 to 20 searches")
    if any("\x00" in v or len(v) > 200 for v in (*queries, category) if v is not None):
        raise OpError(422, "invalid", "q and category must be plain text, q at most 200")
    stmt = select(HardwareItem)
    if category:
        stmt = stmt.where(HardwareItem.category == category)
    # A home catalogue is small: matched and sorted here.
    found = list(await db.scalars(stmt))
    found.sort(key=lambda r: (r.category, _natural(r.name), r.id))
    start = (page - 1) * page_size if start is None else start
    out_pages = []
    for q in queries:
        query = _words(q or "")
        rows = [r for r in found if _matches(r, query)]
        items = [out(r) for r in rows[start : start + page_size]]
        out_pages.append(HardwarePage(items=items, total=len(rows)))
    return out_pages


async def search(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> HardwarePage:
    pages = await search_many(db, [q], category=category, page=page, page_size=page_size)
    return pages[0]


def maker_key(brand: str | None, part_number: str | None) -> str:
    """What makes two makers' entries one: case and extra spaces do not count."""
    return "|".join(" ".join((v or "").split()).lower() for v in (brand, part_number))


def maker(source: Any) -> str:
    """How a source is called; empty for none."""
    if source is None:
        return ""
    return " ".join(t for t in (source.brand, source.part_number) if t)


async def ensure_sources(
    db: AsyncSession, user_id: int, wanted: list[tuple[int, dict]]
) -> dict[tuple[int, str], int]:
    """``(entry id, maker_key) -> source id`` of ``(entry id, fields)``, making
    what is missing. The caller commits."""
    if not wanted:
        return {}
    rows: dict[tuple[int, str], dict] = {}
    for hardware_id, fields in wanted:
        key = maker_key(fields.get("brand"), fields.get("part_number"))
        row = {c: fields.get(c) for c in ("part_number", "hole_mm", "url", "notes")}
        row |= {"hardware_id": hardware_id, "maker_key": key, "created_by_user_id": user_id}
        rows.setdefault((hardware_id, key), row | {"brand": fields.get("brand") or ""})
    stmt = insert(HardwareSource).values([rows[k] for k in sorted(rows)])
    await db.execute(stmt.on_conflict_do_nothing(index_elements=["hardware_id", "maker_key"]))
    found = await db.execute(
        select(HardwareSource.hardware_id, HardwareSource.maker_key, HardwareSource.id).where(
            HardwareSource.hardware_id.in_({h for h, _ in rows})
        )
    )
    return {(h, k): i for h, k, i in found if (h, k) in rows}


async def get(db: AsyncSession, hardware_id: int) -> HardwareOut:
    row = await db.get(HardwareItem, hardware_id) if 0 < hardware_id < 2**63 else None
    if row is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such hardware")
    return out(row)


def short(item: HardwareOut) -> dict[str, Any]:
    """What tells an entry apart; the name already carries the spec."""
    out = {k: v for k in ("id", "name", "notes") if (v := getattr(item, k)) is not None}
    keys = ("id", "brand", "part_number", "hole_mm")
    if item.sources:
        out["sources"] = [
            {k: v for k in keys if (v := getattr(s, k)) not in (None, "")} for s in item.sources
        ]
    if len(out.get("notes", "")) > 300:
        out["notes"] = out["notes"][:300] + "..."
    return out


# -- write ----------------------------------------------------------------


async def _announce(settings: Settings, ids: list[int]) -> None:
    """After the commit: open pages reread what shows these entries."""
    await events.publish_event(settings.redis_url, {"type": "hardware.updated", "ids": ids})


async def _by_key(db: AsyncSession, key: str) -> HardwareItem | None:
    return await db.scalar(select(HardwareItem).where(HardwareItem.key == key))


async def add(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    body: bytes | dict,
    *,
    added_by_ai: bool = False,
) -> HardwareAddOut:
    """One result per entry; a bad one never blocks the others. The new ones are
    inserted in one statement in key order, so concurrent batches cannot deadlock."""
    raws = parse_body(HardwareBatch, body).items
    results: dict[int, HardwareResult] = {}
    good: dict[int, tuple[dict, HardwareEntryIn]] = {}
    for index, raw in enumerate(raws):
        try:
            entry = parse_body(HardwareEntryIn, raw)
            good[index] = build(entry.spec), entry
        except OpError as exc:
            results[index] = HardwareResult(index=index, status="invalid", error=str(exc.detail))
    keys = {built["key"] for built, _ in good.values()}
    have = set(await db.scalars(select(HardwareItem.key).where(HardwareItem.key.in_(keys))))

    new: dict[str, dict] = {}
    claim: dict[str, int] = {}  # key: the entry that adds it
    for index, (built, entry) in good.items():
        key = built["key"]
        if key in have or key in new:
            continue
        try:
            await file_ops.count_hourly(
                settings,
                "hardware",
                user_id,
                MAX_NEW_PER_HOUR,
                f"at most {MAX_NEW_PER_HOUR} new entries an hour: try again in an hour",
            )
        except OpError as exc:
            results[index] = HardwareResult(index=index, status="limited", error=str(exc.detail))
            continue
        claim[key] = index
        new[key] = {
            **built,
            "notes": entry.notes,
            "created_by_user_id": user_id,
            "added_by_ai": added_by_ai,
        }
    added: set[str] = set()
    sourced: set[str] = set()
    if new:
        stmt = (
            insert(HardwareItem)
            .values([new[k] for k in sorted(new)])
            .on_conflict_do_nothing(index_elements=["key"])
            .returning(HardwareItem.key)
        )
        added = set(await db.scalars(stmt))
    ids = dict(
        (
            await db.execute(
                select(HardwareItem.key, HardwareItem.id).where(HardwareItem.key.in_(keys))
            )
        )
        .tuples()
        .all()
    )
    makers = []
    for index, (built, entry) in good.items():
        fields = entry.model_dump(include={"brand", "part_number", "hole_mm"})
        if index not in results and any(v not in (None, "") for v in fields.values()):
            makers.append((ids[built["key"]], fields))
            sourced.add(built["key"])
    before = set()
    if makers:
        stmt = select(HardwareSource.id).where(
            HardwareSource.hardware_id.in_({i for i, _ in makers})
        )
        before = set(await db.scalars(stmt))
    made = await ensure_sources(db, user_id, makers)
    await db.commit()
    stmt = select(HardwareItem).where(HardwareItem.key.in_(keys))
    rows = {r.key: r for r in await db.scalars(stmt.execution_options(populate_existing=True))}
    for index, (built, _) in good.items():
        if index in results:
            continue
        key = built["key"]
        state = "added" if key in added and claim.get(key) == index else "exists"
        results[index] = HardwareResult(index=index, status=state, item=out(rows[key]))
    changed = {rows[key].id for key in added}
    changed |= {hardware_id for (hardware_id, _), i in made.items() if i not in before}
    if changed:
        await _announce(settings, sorted(changed))
    return HardwareAddOut(results=[results[i] for i in sorted(results)])


def _require_admin(is_admin: bool) -> None:
    if not is_admin:
        raise OpError(
            status.HTTP_403_FORBIDDEN,
            "no_permission",
            "only an admin can change or delete shared hardware",
        )


async def _locked(db: AsyncSession, hardware_id: int) -> HardwareItem:
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such hardware")
    return row


def _taken() -> OpError:
    return OpError(status.HTTP_409_CONFLICT, "exists", "another entry already has this spec")


async def update(
    db: AsyncSession, settings: Settings, is_admin: bool, hardware_id: int, body: bytes | dict
) -> HardwareOut:
    _require_admin(is_admin)
    patch = parse_body(HardwarePatchIn, body)
    row = await _locked(db, hardware_id)
    data = patch.model_dump(exclude_unset=True, exclude={"spec"})
    if patch.spec is not None:
        data |= build(patch.spec)
        other = await _by_key(db, data["key"])
        if other is not None and other.id != row.id:
            raise _taken()
    elif "spec" in patch.model_fields_set:
        raise ValidationOpError("invalid", [(("spec",), "cannot be empty: leave it out")])
    for field, value in data.items():
        setattr(row, field, value)
    row.updated_at = func.now()
    try:
        await db.flush()
    except IntegrityError:
        raise _taken() from None
    result = out(row)
    await db.commit()
    await _announce(settings, [result.id])
    return result


async def delete(db: AsyncSession, settings: Settings, is_admin: bool, hardware_id: int) -> None:
    deny_over_mcp()
    _require_admin(is_admin)
    # The lock holds off guide writes (they share-lock what they name).
    row = await _locked(db, hardware_id)
    used = await db.scalar(
        select(RevisionGuide.id)
        .where(RevisionGuide.doc["items"].contains([{"hardware_id": row.id}]))
        .limit(1)
    )
    if used is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "an assembly guide uses this entry")
    stocked = select(HardwareStock.id).where(HardwareStock.hardware_id == row.id).limit(1)
    if await db.scalar(stocked) is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "someone has this entry in stock")
    await db.delete(row)
    await db.commit()
    await _announce(settings, [hardware_id])


# -- makers ---------------------------------------------------------------


def source_out(row: HardwareSource) -> HardwareSourceOut:
    return HardwareSourceOut.model_validate(row, from_attributes=True)


def _same_maker() -> OpError:
    return OpError(status.HTTP_409_CONFLICT, "exists", "this maker is listed already")


def _named(brand: str | None, part_number: str | None) -> None:
    if not maker_key(brand, part_number).strip("|"):
        raise ValidationOpError("invalid", [(("brand",), "needs a brand or a part_number")])


async def add_source(
    db: AsyncSession, settings: Settings, user_id: int, hardware_id: int, body: bytes | dict
) -> HardwareSourceOut:
    fields = parse_body(HardwareSourceIn, body).model_dump()
    _named(fields["brand"], fields["part_number"])
    await _locked(db, hardware_id)
    row = HardwareSource(
        **fields | {"brand": fields["brand"] or ""},
        hardware_id=hardware_id,
        maker_key=maker_key(fields["brand"], fields["part_number"]),
        created_by_user_id=user_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        raise _same_maker() from None
    result = source_out(row)
    await db.commit()
    await _announce(settings, [hardware_id])
    return result


async def _own_source(
    db: AsyncSession, can_change: Callable[[int | None], bool], hardware_id: int, source_id: int
) -> HardwareSource:
    await _locked(db, hardware_id)
    row = None
    if 0 < source_id < 2**63:
        row = await db.get(HardwareSource, source_id, with_for_update=True, populate_existing=True)
    if row is None or row.hardware_id != hardware_id:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such maker of this entry")
    if not can_change(row.created_by_user_id):
        message = "only the person who added this maker or an admin can change it"
        raise OpError(status.HTTP_403_FORBIDDEN, "not_owner", message)
    return row


async def update_source(
    db: AsyncSession,
    settings: Settings,
    can_change: Callable[[int | None], bool],
    hardware_id: int,
    source_id: int,
    body: bytes | dict,
) -> HardwareSourceOut:
    patch = parse_body(HardwareSourceIn, body).model_dump(exclude_unset=True)
    row = await _own_source(db, can_change, hardware_id, source_id)
    if "brand" in patch:
        patch["brand"] = patch["brand"] or ""
    for field, value in patch.items():
        setattr(row, field, value)
    _named(row.brand, row.part_number)
    row.maker_key = maker_key(row.brand, row.part_number)
    try:
        await db.flush()
    except IntegrityError:
        raise _same_maker() from None
    result = source_out(row)
    await db.commit()
    await _announce(settings, [hardware_id])
    return result


async def delete_source(
    db: AsyncSession,
    settings: Settings,
    can_change: Callable[[int | None], bool],
    hardware_id: int,
    source_id: int,
) -> None:
    deny_over_mcp()
    row = await _own_source(db, can_change, hardware_id, source_id)
    used = await db.scalar(
        select(RevisionGuide.id)
        .where(RevisionGuide.doc["items"].contains([{"source_id": row.id}]))
        .limit(1)
    )
    if used is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "an assembly guide names this maker")
    stocked = select(HardwareStock.id).where(HardwareStock.source_id == row.id).limit(1)
    if await db.scalar(stocked) is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "someone has this maker's in stock")
    await db.delete(row)
    await db.commit()
    await _announce(settings, [hardware_id])
