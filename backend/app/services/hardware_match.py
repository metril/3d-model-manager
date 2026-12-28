"""What of a person's stock meets a need, and how it is shared out between
needs. A need is a catalogue key and, to be specific, one maker's source."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import BigInteger, String, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import HardwareItem, HardwareSource, HardwareStock
from app.schemas.hardware import HardwareHave, HardwareSourceOut

_MADE_OF = ("material=", "finish=")


def split_key(key: str) -> tuple[str, frozenset[str]]:
    """``(base key, what it is made of)``; the database's ``base_key`` is the first."""
    parts = key.split("|")
    made = frozenset(p for p in parts if p.startswith(_MADE_OF))
    return "|".join(p for p in parts if p not in made), made


@dataclass(frozen=True)
class Owned:
    """A stock row that meets a need."""

    stock_id: int
    hardware_id: int
    name: str
    source_id: int | None  # None: maker not known
    source: HardwareSourceOut | None
    material: str | None
    quantity: Decimal
    unit_cost: Decimal | None
    exact: bool  # of the needed entry itself


@dataclass
class Found:
    """The person's stock that meets one need, the preferred first."""

    rows: list[Owned] = field(default_factory=list)
    # Fits but for the maker, which is not known: only for a named maker.
    unknown: Decimal = Decimal(0)
    rank: tuple = (False, 0)  # the more specific is served first

    def total(self) -> Decimal:
        """All that fits, whatever other needs take of it."""
        return sum((o.quantity for o in self.rows), Decimal(0))

    def made_of(self) -> list[HardwareHave]:
        """``total`` by maker and material."""
        sums: dict[tuple, tuple[Owned, Decimal]] = {}
        for o in self.rows:
            key = (o.source_id, o.material)
            sums[key] = o, sums.get(key, (o, Decimal(0)))[1] + o.quantity
        return [
            HardwareHave(source=o.source, material=o.material, quantity=float(n))
            for o, n in sums.values()
            if n > 0
        ]


_COLUMNS = (
    HardwareStock.id.label("stock_id"),
    HardwareStock.hardware_id,
    HardwareStock.source_id,
    HardwareStock.quantity,
    HardwareStock.unit_cost,
    HardwareItem.name,
    HardwareItem.key,
    HardwareItem.base_key,
    HardwareItem.spec,
    HardwareSource.brand,
    HardwareSource.part_number,
    HardwareSource.hole_mm,
    HardwareSource.url,
    HardwareSource.notes,
    HardwareSource.created_by_user_id,
)


def _source(row) -> HardwareSourceOut | None:
    if row.source_id is None:
        return None
    return HardwareSourceOut(
        id=row.source_id,
        brand=row.brand,
        part_number=row.part_number,
        hole_mm=row.hole_mm,
        url=row.url,
        notes=row.notes,
        created_by_user_id=row.created_by_user_id,
    )


def _fits(need: str, source_id: int | None, rows: list) -> Found:
    """What the need names of material, finish and maker is the same. The exact
    entry first, then the largest amount."""
    base, made = split_key(need)
    out = Found(rank=(source_id is not None, len(made)))
    for r in rows:
        if r.base_key != base or not made <= split_key(r.key)[1]:
            continue
        if source_id is not None and r.source_id != source_id:
            if r.source_id is None:
                out.unknown += r.quantity
            continue
        material = r.spec.get("material")
        out.rows.append(
            Owned(
                r.stock_id,
                r.hardware_id,
                r.name,
                r.source_id,
                _source(r),
                material,
                r.quantity,
                r.unit_cost,
                r.key == need,
            )
        )
    out.rows.sort(key=lambda o: (not o.exact, -o.quantity, o.stock_id))
    return out


def _stock(user_id: int, *extra):
    return (
        select(*_COLUMNS, *extra)
        .select_from(HardwareStock)
        .join(HardwareItem, HardwareItem.id == HardwareStock.hardware_id)
        .outerjoin(HardwareSource, HardwareSource.id == HardwareStock.source_id)
        .where(HardwareStock.user_id == user_id)
    )


type Need = tuple[str, int | None]  # catalogue key, source id


async def matching(db: AsyncSession, user_id: int, needs: Iterable[Need]) -> dict[Need, Found]:
    """For any number of needs by key (of entries, or ``hardware.build`` of a
    typed spec), in one query."""
    needs = set(needs)
    if not needs:
        return {}
    bases = list({split_key(k)[0] for k, _ in needs})
    by_base: dict[str, list] = {}
    stmt = _stock(user_id).where(HardwareItem.base_key == func.any(literal(bases, ARRAY(String))))
    for row in await db.execute(stmt):
        by_base.setdefault(row.base_key, []).append(row)
    return {(k, s): _fits(k, s, by_base.get(split_key(k)[0], [])) for k, s in needs}


async def matching_ids(
    db: AsyncSession, user_id: int, needs: Iterable[tuple[int, int | None]]
) -> dict[tuple[int, int | None], Found]:
    """``matching`` for needs by entry id, still one query."""
    needs = set(needs)
    if not needs:
        return {}
    need = aliased(HardwareItem)
    ids = list({i for i, _ in needs})
    stmt = (
        _stock(user_id, need.id.label("need_id"), need.key.label("need_key"))
        .join(need, need.base_key == HardwareItem.base_key)
        .where(need.id == func.any(literal(ids, ARRAY(BigInteger))))
    )
    found: dict[int, tuple[str, list]] = {}
    for row in await db.execute(stmt):
        found.setdefault(row.need_id, (row.need_key, []))[1].append(row)
    return {(i, s): _fits(found[i][0], s, found[i][1]) if i in found else Found() for i, s in needs}


def allocate(lines: Sequence[tuple[Decimal, Found]]) -> list[list[tuple[Owned, Decimal]]]:
    """``(amount needed, what meets it)`` per line, shared out so that as little
    as possible is left to buy: a maximum flow, one line after the other, the
    specific ones first. A later line may move an earlier one to other stock,
    but never takes from how much it got."""
    free = {o.stock_id: o.quantity for _, f in lines for o in f.rows}
    flow: list[dict[int, Decimal]] = [{} for _ in lines]
    users: dict[int, set[int]] = {}
    for start in sorted(range(len(lines)), key=lambda i: lines[i][1].rank, reverse=True):
        short = lines[start][0]
        # One free row that covers it all, if there is one.
        for owned in lines[start][1].rows:
            row = owned.stock_id
            if 0 < short <= free[row]:
                free[row] -= short
                flow[start][row] = flow[start].get(row, Decimal(0)) + short
                users.setdefault(row, set()).add(start)
                short = Decimal(0)
        while short > 0:
            # A path to free stock: this line takes a row, whose line moves on.
            gives: dict[int, int | None] = {start: None}  # line -> the row it leaves
            takes: dict[int, int] = {}  # row -> the line that would take it
            queue, end = deque([start]), None
            while queue and end is None:
                line = queue.popleft()
                for owned in lines[line][1].rows:
                    row = owned.stock_id
                    if row in takes:
                        continue
                    takes[row] = line
                    if free[row] > 0:
                        end = row
                        break
                    for other in users.get(row, ()):
                        if other not in gives and flow[other][row] > 0:
                            gives[other] = row
                            queue.append(other)
            if end is None:
                break
            amount, row = min(short, free[end]), end
            while takes[row] != start:
                line = takes[row]
                row = gives[line]
                amount = min(amount, flow[line][row])
            free[end] -= amount
            row = end
            while True:
                line = takes[row]
                flow[line][row] = flow[line].get(row, Decimal(0)) + amount
                users.setdefault(row, set()).add(line)
                if line == start:
                    break
                row = gives[line]
                flow[line][row] -= amount
            short -= amount
    return [
        [(o, n) for o in found.rows if (n := flow[i].get(o.stock_id, 0)) > 0]
        for i, (_, found) in enumerate(lines)
    ]
