"""What people have of the catalogue's parts, a row per maker. Everyone sees
everyone's; only the owner (or an admin) changes a row. ``hardware_match``
says what of it meets a need."""

from __future__ import annotations

import base64
import csv
import io
import json
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal

from fastapi import status
from sqlalchemy import BigInteger, String, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import HardwareItem, HardwareSource, HardwareStock, User
from app.models.inventory import StorageLocation
from app.schemas.hardware_stock import (
    MAX_AMOUNT,
    OwnerRef,
    PlaceRef,
    StockEntryIn,
    StockError,
    StockFields,
    StockOut,
    StockPage,
    StockPart,
    StockResult,
    StockSaveBatch,
    StockSaveOut,
)
from app.services import events, hardware, hardware_search, hardware_typed
from app.services.assemblies import parse_body
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp
from app.text import csv_safe

EVENT = "hardware_stock.updated"
_CENT = Decimal("0.01")
_ROWS = 500  # rows written or read in one statement

# May this caller change a row of that owner?
CanEdit = Callable[[int], bool]


def _any(values: Iterable[int]):
    return func.any(literal(list(values), ARRAY(BigInteger)))


def _chunks[T](values: Sequence[T]) -> Iterable[Sequence[T]]:
    for start in range(0, len(values), _ROWS):
        yield values[start : start + _ROWS]


def plain(value: Decimal) -> float | int:
    return int(value) if value == int(value) else float(value)


async def own_exact(db: AsyncSession, user_id: int, hardware_ids: Iterable[int]) -> dict:
    rows = await db.execute(
        select(HardwareStock.hardware_id, func.sum(HardwareStock.quantity))
        .where(HardwareStock.user_id == user_id, HardwareStock.hardware_id == _any(hardware_ids))
        .group_by(HardwareStock.hardware_id)
    )
    return {hid: plain(n) for hid, n in rows}


# -- reading --------------------------------------------------------------


type Group = tuple[int, int]  # owner id, hardware id


async def _size_totals(db: AsyncSession, owners: set[int], bases: set[str]) -> dict:
    if not owners:
        return {}
    rows = await db.execute(
        select(HardwareStock.user_id, HardwareItem.base_key, func.sum(HardwareStock.quantity))
        .join(HardwareItem, HardwareItem.id == HardwareStock.hardware_id)
        .where(
            HardwareStock.user_id == _any(owners),
            HardwareItem.base_key == func.any(literal(list(bases), ARRAY(String))),
        )
        .group_by(HardwareStock.user_id, HardwareItem.base_key)
    )
    return {(user_id, base): total for user_id, base, total in rows}


async def _outs(
    db: AsyncSession, groups: list[Group], can_edit: CanEdit, location_id: int | None = None
) -> list[StockOut]:
    """In the order of ``groups``."""
    found: dict[Group, list] = {}
    for chunk in _chunks(groups):
        stmt = (
            select(HardwareStock, HardwareItem, HardwareSource, StorageLocation.name, User)
            .join(HardwareItem, HardwareItem.id == HardwareStock.hardware_id)
            .join(User, User.id == HardwareStock.user_id)
            .outerjoin(HardwareSource, HardwareSource.id == HardwareStock.source_id)
            .outerjoin(StorageLocation, StorageLocation.id == HardwareStock.location_id)
            .where(
                HardwareStock.user_id == _any({g[0] for g in chunk}),
                HardwareStock.hardware_id == _any({g[1] for g in chunk}),
            )
            .order_by(HardwareSource.brand.nulls_last(), HardwareStock.id)
            .execution_options(populate_existing=True)
        )
        if location_id is not None:
            stmt = stmt.where(HardwareStock.location_id == location_id)
        wanted = set(chunk)
        for row in await db.execute(stmt):
            if (group := (row[0].user_id, row[0].hardware_id)) in wanted:
                found.setdefault(group, []).append(row)
    sizes = await _size_totals(
        db, {g[0] for g in found}, {rows[0][1].base_key for rows in found.values()}
    )
    listed = await hardware.listed(
        db, list({r[0][1].id: r[0][1] for r in found.values()}.values()), None
    )
    entries = {e.id: e for e in listed}
    everywhere = {}
    if location_id is not None and found:
        rows = await db.execute(
            select(
                HardwareStock.user_id, HardwareStock.hardware_id, func.sum(HardwareStock.quantity)
            )
            .where(
                HardwareStock.user_id == _any({g[0] for g in found}),
                HardwareStock.hardware_id == _any({g[1] for g in found}),
            )
            .group_by(HardwareStock.user_id, HardwareStock.hardware_id)
        )
        everywhere = {(user, hid): total for user, hid, total in rows}
    out = []
    for group in groups:
        if not (rows := found.get(group)):
            continue
        _, item, _, _, user = rows[0]
        parts = [
            StockPart(
                id=row.id,
                source=source and hardware.source_out(source),
                quantity=plain(row.quantity),
                unit_cost=None if row.unit_cost is None else float(row.unit_cost),
                location=place and PlaceRef(id=row.location_id, name=place),
                notes=row.notes,
                updated_at=row.updated_at,
            )
            for row, _, source, place, _ in rows
        ]
        total = sum((r[0].quantity for r in rows), Decimal(0))
        out.append(
            StockOut(
                hardware=entries[item.id],
                base_key=item.base_key,
                owner=OwnerRef(id=user.id, name=user.display_name or user.username),
                can_edit=can_edit(user.id),
                total=plain(total),
                total_everywhere=plain(everywhere.get(group, total)),
                size_total=plain(sizes[(user.id, item.base_key)]),
                parts=parts,
            )
        )
    return out


def _order(category: str, name: str, hardware_id: int, owner: int) -> tuple:
    return category, hardware_search.natural(name), hardware_id, owner


async def _listed(
    db: AsyncSession,
    *,
    owner: int | None,
    q: str | None = None,
    category: str | None = None,
    location_id: int | None = None,
) -> list[tuple[tuple, Group]]:
    """``(order key, (owner, entry))`` of everything that matches, in order."""
    stmt = select(HardwareStock.user_id, HardwareItem).join(
        HardwareItem, HardwareItem.id == HardwareStock.hardware_id
    )
    if owner is not None:
        stmt = stmt.where(HardwareStock.user_id == owner)
    if category:
        stmt = stmt.where(HardwareItem.category == category)
    if location_id is not None:
        stmt = stmt.where(HardwareStock.location_id == location_id)
    for word in hardware_search.words(q or ""):
        stmt = stmt.where(HardwareItem.search.like(hardware_search.like(word), escape="\\"))
    rows = (await db.execute(stmt.group_by(HardwareStock.user_id, HardwareItem.id))).all()
    return sorted((_order(i.category, i.name, i.id, user), (user, i.id)) for user, i in rows)


def _owner(text: str, user_id: int) -> int | None:
    if text == "all":
        return None
    if text == "me":
        return user_id
    if text.isdecimal() and 0 < int(text) < 2**63:
        return int(text)
    raise OpError(422, "invalid", "owner is me, all or a user id")


def _encode(*last: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(last).encode()).decode()


def _decode(cursor: str) -> tuple:
    try:
        category, name, hardware_id, owner = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return _order(str(category), str(name), int(hardware_id), int(owner))
    except (ValueError, TypeError):
        raise OpError(422, "invalid", "not a next_cursor of this list") from None


async def page(
    db: AsyncSession,
    user_id: int,
    can_edit: CanEdit,
    *,
    owner: str = "me",
    q: str | None = None,
    category: str | None = None,
    location_id: int | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> StockPage:
    """One row per person and entry, its makers inside."""
    if not 1 <= limit <= 200:
        raise OpError(422, "invalid", "limit must be 1-200")
    if any("\x00" in v or len(v) > 200 for v in (q, category) if v is not None):
        raise OpError(422, "invalid", "q and category must be plain text, q at most 200")
    if location_id is not None and not 0 < location_id < 2**63:
        raise OpError(422, "invalid", "no such location")
    found = await _listed(
        db, owner=_owner(owner, user_id), q=q, category=category, location_id=location_id
    )
    after = _decode(cursor) if cursor else None
    left = found if after is None else [f for f in found if f[0] > after]
    items = await _outs(db, [f[1] for f in left[:limit]], can_edit, location_id)
    next_cursor = None
    if len(left) > limit and items:
        last = items[-1]
        entry = last.hardware
        next_cursor = _encode(entry.category, entry.name, entry.id, last.owner.id)
    return StockPage(items=items, next_cursor=next_cursor, total=len(found))


_CSV = (
    "name",
    "category",
    "standard",
    "brand",
    "part_number",
    "quantity",
    "unit_cost",
    "location",
    "notes",
)


async def export_csv(db: AsyncSession, user_id: int) -> bytes:
    """A row per maker."""
    groups = [g for _, g in await _listed(db, owner=user_id)]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_CSV)
    for s in await _outs(db, groups, lambda _: True):
        for part in s.parts:
            row = [
                s.hardware.name,
                s.hardware.category,
                s.hardware.standard,
                part.source and part.source.brand,
                part.source and part.source.part_number,
                plain(part.quantity),
                part.unit_cost,
                part.location and part.location.name,
                part.notes,
            ]
            w.writerow([csv_safe(v) if isinstance(v, str) else v for v in row])
    return ("\ufeff" + buf.getvalue()).encode("utf-8", "replace")


# -- changing -------------------------------------------------------------


async def lock(db: AsyncSession, user_id: int) -> None:
    """Holds one person's changes of their stock apart, to the commit."""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"stock:{user_id}"))))


async def announce(settings: Settings, user_id: int) -> None:
    await events.publish_event(settings.redis_url, {"type": EVENT, "user_id": user_id})


async def _known(db: AsyncSession, column, ids: set[int]) -> set[int]:
    """Those that exist, kept from being removed until the commit."""
    # In id order, as a delete of many locks them: neither deadlocks the other.
    stmt = select(column).where(column == _any(ids)).order_by(column)
    stmt = stmt.with_for_update(read=True, key_share=True)
    return set(await db.scalars(stmt)) if ids else set()


class _Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.error = StockError(code=code, message=message)


def _amount(fields: StockFields, have: Decimal) -> Decimal:
    if fields.quantity is not None:
        total = fields.quantity
    elif fields.add is not None:
        total = have + fields.add
    else:
        total = have
    total = total.quantize(_CENT)
    if total < 0:
        raise _Refused("below_zero", f"only {plain(have)} are there")
    if total > MAX_AMOUNT:
        raise _Refused("invalid", "the amount is too large")
    return total


def _values(fields: StockFields, row, user_id: int, key: tuple[int, int | None]) -> dict:
    """The row as it is to be: what was not sent stays."""
    values = {
        "user_id": user_id,
        "hardware_id": key[0],
        "source_id": key[1],
        "quantity": _amount(fields, row.quantity if row else Decimal(0)),
    }
    for name in ("unit_cost", "location_id", "notes"):
        sent = name in fields.model_fields_set
        values[name] = getattr(fields, name) if sent else getattr(row, name, None)
    return values


async def _add_specs(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    entries: dict[int, StockEntryIn],
    results: dict[int, StockResult],
    added_by_ai: bool,
) -> dict[int, int]:
    """``{index: hardware id}`` of the entries given as a spec, adding what the
    catalogue lacks."""
    specs: list[tuple[int, dict]] = []
    for index, entry in list(entries.items()):
        if entry.spec is not None:
            specs.append((index, entry.spec.model_dump(mode="json", exclude_none=True)))
        elif entry.text is not None:
            spec, understood = hardware_typed.read(entry.text)
            if spec is None:
                message = f"not a certain size: {entry.text!r}"
                if understood:
                    message += f" (read: {json.dumps(understood)})"
                results[index] = _invalid(index, "invalid", message)
                del entries[index]
            else:
                specs.append((index, spec))
    out: dict[int, int] = {}
    if not specs:
        return out
    items = [{"spec": spec} for _, spec in specs]
    done = await hardware.add(db, settings, user_id, {"items": items}, added_by_ai=added_by_ai)
    for (index, _), result in zip(specs, done.results, strict=True):
        if result.item is not None:
            out[index] = result.item.id
        else:
            results[index] = _invalid(index, "invalid", result.error or "not added")
            del entries[index]
    return out


def _invalid(index: int, code: str, message: str) -> StockResult:
    return StockResult(index=index, status="invalid", error=StockError(code=code, message=message))


async def _takes_from_nothing(db: AsyncSession, user_id: int, entry: StockEntryIn) -> bool:
    """A removal from a part or maker the person has no row of, among the
    entries that could add either."""
    if entry.add is None or entry.add.quantize(_CENT) >= 0:
        return False
    if not (entry.spec or entry.brand or entry.part_number):
        return False
    stmt = (
        select(HardwareStock.id)
        .join(HardwareItem, HardwareItem.id == HardwareStock.hardware_id)
        .outerjoin(HardwareSource, HardwareSource.id == HardwareStock.source_id)
        .where(HardwareStock.user_id == user_id)
    )
    if entry.spec is None:
        stmt = stmt.where(HardwareStock.hardware_id == entry.hardware_id)
    else:
        try:
            stmt = stmt.where(HardwareItem.key == hardware.build(entry.spec)["key"])
        except OpError:
            return False  # adding it will say why
    if entry.brand or entry.part_number:
        key = hardware.maker_key(entry.brand, entry.part_number)
        stmt = stmt.where(HardwareSource.maker_key == key)
    else:
        stmt = stmt.where(HardwareStock.source_id.is_(None))
    return await db.scalar(stmt.limit(1)) is None


async def save(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    can_edit: CanEdit,
    body: bytes | dict,
    *,
    added_by_ai: bool = False,
) -> StockSaveOut:
    """Make or change the person's own rows. One result per entry; a bad one
    never blocks the others."""
    raws = parse_body(StockSaveBatch, body).entries
    results: dict[int, StockResult] = {}
    entries: dict[int, StockEntryIn] = {}
    for index, raw in enumerate(raws):
        try:
            entries[index] = parse_body(StockEntryIn, raw)
        except OpError as exc:
            results[index] = _invalid(index, "invalid", str(exc.detail))
    wanted_places = {e.location_id for e in entries.values() if e.location_id is not None}
    places = await _known(db, StorageLocation.id, wanted_places)
    for index, entry in list(entries.items()):
        if entry.location_id is not None and entry.location_id not in places:
            results[index] = _invalid(index, "unknown_location", "no such location")
            del entries[index]
    # Refused before anything is added for it: what would be new has nothing to take.
    for index, entry in list(entries.items()):
        if await _takes_from_nothing(db, user_id, entry):
            results[index] = _invalid(index, "below_zero", "only 0 are there")
            del entries[index]
    ids = await _add_specs(db, settings, user_id, entries, results, added_by_ai)
    ids |= {i: e.hardware_id for i, e in entries.items() if e.hardware_id is not None}

    named = [(i, e) for i, e in entries.items() if i in ids and (e.brand or e.part_number)]
    entry_ids = await _known(db, HardwareItem.id, {ids[i] for i, _ in named})
    made = await hardware.ensure_sources(
        db,
        user_id,
        [
            (ids[i], {"brand": e.brand, "part_number": e.part_number})
            for i, e in named
            if ids[i] in entry_ids
        ],
    )
    sources = {i: e.source_id for i, e in entries.items() if i in ids}
    for i, e in named:
        key = hardware.maker_key(e.brand, e.part_number)
        sources[i] = made.get((ids[i], key))
    await db.commit()
    await lock(db, user_id)
    # Again: adding entries committed, which let go of the locks.
    places = await _known(db, StorageLocation.id, wanted_places)
    hardware_ids = await _known(db, HardwareItem.id, set(ids.values()))
    of = await _sources_of(db, {s for s in sources.values() if s is not None})
    rows = {
        (r.hardware_id, r.source_id): r
        for r in await db.execute(
            select(
                HardwareStock.hardware_id,
                HardwareStock.source_id,
                HardwareStock.quantity,
                HardwareStock.unit_cost,
                HardwareStock.location_id,
                HardwareStock.notes,
            ).where(
                HardwareStock.user_id == user_id, HardwareStock.hardware_id == _any(hardware_ids)
            )
        )
    }
    write: dict[tuple[int, int | None], tuple[int, dict]] = {}  # -> the entry, its row
    for index, hid in sorted(ids.items()):
        entry, source = entries[index], sources[index]
        key = (hid, source)
        if hid not in hardware_ids:
            results[index] = _invalid(index, "unknown_hardware", f"no hardware {hid}")
        elif source is not None and of.get(source) != hid:
            results[index] = _invalid(index, "unknown_source", "no such maker of this part")
        elif key in write:
            results[index] = _invalid(index, "duplicate", "the same part twice in one call")
        elif entry.location_id is not None and entry.location_id not in places:
            results[index] = _invalid(index, "unknown_location", "no such location")
        else:
            try:
                write[key] = index, _values(entry, rows.get(key), user_id, key)
            except _Refused as exc:
                results[index] = StockResult(index=index, status="invalid", error=exc.error)
    saved: dict[tuple[int, int | None], int] = {}  # -> stock id
    for chunk in _chunks(list(write)):
        stmt = insert(HardwareStock).values([write[k][1] for k in chunk])
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "hardware_id", "source_id"],
            set_={c: stmt.excluded[c] for c in ("quantity", "unit_cost", "location_id", "notes")}
            | {"updated_at": func.now()},
        ).returning(HardwareStock.hardware_id, HardwareStock.source_id, HardwareStock.id)
        saved.update({(h, src): i for h, src, i in await db.execute(stmt)})
    await db.commit()
    if saved:
        await announce(settings, user_id)
    groups = list(dict.fromkeys((user_id, h) for h, _ in saved))
    outs = {o.hardware.id: o for o in await _outs(db, groups, can_edit)}
    for key, stock_id in saved.items():
        index = write[key][0]
        results[index] = StockResult(
            index=index, status="saved", stock_id=stock_id, stock=outs.get(key[0])
        )
    return StockSaveOut(results=[results[i] for i in sorted(results)])


async def _sources_of(db: AsyncSession, ids: set[int]) -> dict[int, int]:
    """``source id: entry id``, the sources kept until the commit."""
    if not ids:
        return {}
    stmt = select(HardwareSource.id, HardwareSource.hardware_id)
    stmt = stmt.where(HardwareSource.id == _any(ids)).with_for_update(read=True, key_share=True)
    return dict((await db.execute(stmt)).tuples().all())


async def _row(db: AsyncSession, stock_id: int, can_edit: CanEdit) -> HardwareStock:
    """The row, locked with its owner's stock, after the right to change it."""
    missing = OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such stock")
    if not 0 < stock_id < 2**63:
        raise missing
    owner = await db.scalar(select(HardwareStock.user_id).where(HardwareStock.id == stock_id))
    if owner is None:
        raise missing
    if not can_edit(owner):
        message = "only the person whose stock it is or an admin can change it"
        raise OpError(status.HTTP_403_FORBIDDEN, "not_owner", message)
    await lock(db, owner)
    row = await db.get(HardwareStock, stock_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise missing
    return row


async def update(
    db: AsyncSession, settings: Settings, can_edit: CanEdit, stock_id: int, body: bytes | dict
) -> StockOut:
    fields = parse_body(StockFields, body)
    row = await _row(db, stock_id, can_edit)
    wanted = fields.location_id
    if wanted is not None and not await _known(db, StorageLocation.id, {wanted}):
        raise OpError(422, "unknown_location", "no such location")
    try:
        values = _values(fields, row, row.user_id, (row.hardware_id, row.source_id))
    except _Refused as exc:
        raise OpError(422, exc.error.code, exc.error.message) from None
    for name, value in values.items():
        setattr(row, name, value)
    row.updated_at = func.now()
    group = (row.user_id, row.hardware_id)
    await db.commit()
    await announce(settings, group[0])
    return (await _outs(db, [group], can_edit))[0]


async def delete(db: AsyncSession, settings: Settings, can_edit: CanEdit, stock_id: int) -> None:
    deny_over_mcp()
    row = await _row(db, stock_id, can_edit)
    owner = row.user_id
    await db.delete(row)
    await db.commit()
    await announce(settings, owner)


# -- what Finish build takes and undo gives back ----------------------------


async def take(
    db: AsyncSession, user_id: int, takes: list[tuple[str | None, int, Decimal]]
) -> list[dict]:
    """Lower the person's own rows by ``(guide item, stock id, amount)``, all
    or none; the caller commits. Returns what was used, which the finished
    build keeps and ``give_back`` needs."""
    wanted: dict[int, Decimal] = {}
    for _, stock_id, amount in takes:
        wanted[stock_id] = wanted.get(stock_id, Decimal(0)) + amount
    await lock(db, user_id)
    rows = {
        r.id: (r, name, source)
        for r, name, source in await db.execute(
            select(HardwareStock, HardwareItem.name, HardwareSource)
            .join(HardwareItem, HardwareItem.id == HardwareStock.hardware_id)
            .outerjoin(HardwareSource, HardwareSource.id == HardwareStock.source_id)
            .where(HardwareStock.id == _any(wanted), HardwareStock.user_id == user_id)
            .order_by(HardwareStock.id)
            .with_for_update(of=HardwareStock)
            .execution_options(populate_existing=True)
        )
    }
    if len(rows) != len(wanted):
        raise OpError(status.HTTP_404_NOT_FOUND, "unknown_stock", "not stock of yours")
    short = [
        {"stock_id": i, "name": name, "have": plain(r.quantity), "asked": plain(wanted[i])}
        for i, (r, name, _) in rows.items()
        if r.quantity < wanted[i]
    ]
    if short:
        names = ", ".join(f"{s['name']} (have {s['have']}, asked {s['asked']})" for s in short)
        error = OpError(status.HTTP_409_CONFLICT, "not_enough", f"not enough in stock: {names}")
        error.extra = {"items": short}
        raise error
    used = [
        {
            "item": item,
            "hardware_id": rows[i][0].hardware_id,
            "source_id": rows[i][0].source_id,
            "stock_id": i,
            "name": rows[i][1],
            "maker": hardware.maker(rows[i][2]),
            "quantity": str(amount),
        }
        for item, i, amount in takes
    ]
    for i, (row, _, _) in rows.items():
        row.quantity -= wanted[i]
        row.updated_at = func.now()
    return used


async def give_back(db: AsyncSession, user_id: int, used: list[dict]) -> None:
    """Add the amounts again, making a row that was removed; the caller commits."""
    await lock(db, user_id)
    there = await _known(db, HardwareItem.id, {t["hardware_id"] for t in used})
    of = await _sources_of(db, {t["source_id"] for t in used if t["source_id"] is not None})
    amounts: dict[tuple[int, int | None], Decimal] = {}
    for t in used:
        # A maker that was removed since is not known any more.
        source = t["source_id"] if t["source_id"] in of else None
        key = (t["hardware_id"], source)
        if key[0] in there:
            amounts[key] = amounts.get(key, Decimal(0)) + Decimal(t["quantity"])
    if not amounts:
        return
    stmt = insert(HardwareStock).values(
        [
            {"user_id": user_id, "hardware_id": h, "source_id": s, "quantity": n}
            for (h, s), n in amounts.items()
        ]
    )
    total = func.least(HardwareStock.quantity + stmt.excluded.quantity, MAX_AMOUNT)
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "hardware_id", "source_id"],
            set_={"quantity": total, "updated_at": func.now()},
        )
    )
