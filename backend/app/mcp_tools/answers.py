"""What the tools answer: compact JSON text, without what is empty, and in pages
when it is long. Guides and hardware have their own (``guide_answers``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic_core import to_jsonable_python

from app.mcp_tools.common import tool_error
from app.mcp_tools.guide_answers import BUDGET
from app.services.guide_store import dumps
from app.services.library_ops import OpError

# Keys and values people chose: an empty one is data, and writing back an
# answer without it would remove it.
_FREE = {"metadata", "parameters", "extra", "overrides", "options", "setting_differences"}
_PIECE = 20_000  # characters of an entry too long for one answer; escaping doubles
_SHORT = 500  # a longer field is not repeated on later pages


def text(value: Any) -> str:
    return dumps(to_jsonable_python(value))


def compact(value: Any) -> Any:
    """Without fields that are null, "", [] or {}. List entries all stay."""
    if isinstance(value, list):
        return [compact(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = ((k, v if k in _FREE else compact(v)) for k, v in value.items())
    return {k: v for k, v in out if v not in (None, "", [], {})}


def shape(value: Any, keep: Sequence[str] = ()) -> dict:
    """``value`` compacted; the fields in ``keep`` stay even when empty."""
    data = to_jsonable_python(value)
    out = compact(data)
    for key in keep:
        if data.get(key) is not None:
            out[key] = data[key] if key in _FREE else compact(data[key])
    return out


def first_of(value: Any, key: str) -> str:
    """``value`` with as much of its list ``key`` as fits, and ``<key>_total``
    when that is not all of it."""
    data = to_jsonable_python(value)
    items = data[key]
    used, n = len(dumps(data | {key: []})) + 100, 0
    while n < len(items) and used + len(dumps(items[n])) < BUDGET:
        used += len(dumps(items[n])) + 1
        n += 1
    if n < len(items):
        data |= {key: items[:n], f"{key}_total": len(items)}
    return dumps(data)


def paged(value: Any, keys: Sequence[str], cursor: str | None) -> str:
    """``value`` as text. When too long for one answer, the entries of the lists
    (or objects) in ``keys`` come in pages: ``next_cursor`` is
    ``stamp.entry[.piece]``, and ``stamp`` the version of what is read."""
    data = shape(value, keys)
    stamp = data.get("version") if isinstance(data.get("version"), int) else 0
    start, piece = _parse(cursor, stamp)
    if cursor is None and len(whole := dumps(data)) <= BUDGET:
        return whole
    entries: list[tuple[str, str | None, Any]] = []
    for key in keys:
        group = data.get(key) or []
        if isinstance(group, dict):
            entries += [(key, name, item) for name, item in group.items()]
        else:
            entries += [(key, None, item) for item in group]
    out = {
        k: v
        for k, v in data.items()
        if k not in keys and (cursor is None or len(dumps(v)) <= _SHORT)
    }
    used = len(dumps(out)) + 100
    for n in range(start, len(entries)):
        key, name, item = entries[n]
        one = item if name is None else {name: item}
        size = len(dumps(one)) + 1
        if piece is None and used + size <= BUDGET:
            used += size
            if name is None:
                out.setdefault(key, []).append(item)
            else:
                out.setdefault(key, {})[name] = item
            continue
        # Start a page with it; only an entry that fits none comes in pieces.
        long_head = cursor is None and used > 5000  # later pages have a short one
        if n > start or long_head or (piece is None and size <= BUDGET - 5000):
            out["next_cursor"] = f"{stamp}.{n}"
            break
        whole, k = dumps(one), piece or 0
        pieces = -(-len(whole) // _PIECE)
        out["piece"] = {
            "of": key,
            "piece": k + 1,
            "pieces": pieces,
            "json": whole[k * _PIECE : (k + 1) * _PIECE],
        }
        if k + 1 < pieces:
            out["next_cursor"] = f"{stamp}.{n}.{k + 1}"
        elif n + 1 < len(entries):
            out["next_cursor"] = f"{stamp}.{n + 1}"
        break
    return dumps(out)


def _parse(cursor: str | None, stamp: int) -> tuple[int, int | None]:
    if cursor is None:
        return 0, None
    fields = cursor.split(".")
    if len(fields) not in (2, 3) or not all(f.isdecimal() and len(f) <= 18 for f in fields):
        raise tool_error(
            OpError(422, "invalid", "cursor: pass the next_cursor of the last answer unchanged")
        )
    if int(fields[0]) != stamp:
        detail = "it changed since that page: call again without cursor to start over"
        raise tool_error(OpError(412, "changed", detail))
    return int(fields[1]), int(fields[2]) if len(fields) == 3 else None
