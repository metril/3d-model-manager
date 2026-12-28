"""What the tools answer: compact JSON text, without what is empty, and in pages
when it is long. Guides and hardware have their own (``guide_answers``)."""

from __future__ import annotations

import json
import zlib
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
_WHOLE = ""  # the name of an entry that is a whole field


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


def paged(
    value: Any,
    keys: Sequence[str],
    cursor: str | None,
    *,
    of: object = None,
    by_id: bool = False,
) -> str:
    """``value`` as text. When too long for one answer, the entries of the lists
    (or objects) in ``keys``, and other long fields, come in pages. ``of``: what
    is read, so that a cursor is not taken for something else.

    ``by_id``: entries come in the order of their id or name, and ``next_cursor``
    says where to go on, so changes in between repeat and skip nothing.
    Otherwise it is a position, good while what is read stays the same (its
    ``version``, or else all of it)."""
    data = shape(value, keys)
    tag = f"{zlib.crc32(repr(of).encode()):x}"
    if cursor is None and len(whole := dumps(data)) <= BUDGET:
        return whole
    head = {k: v for k, v in data.items() if k not in keys}
    long = []  # fields that leave no room, paged like the lists
    while len(dumps(head)) > BUDGET - 5000:
        long.append(max(head, key=lambda k: len(dumps(head[k]))))
        del head[long[-1]]
    keys = (*long, *keys)

    # (key, name in an object, value, where it sorts)
    entries: list[tuple[str, str | None, Any, tuple]] = []
    for g, key in enumerate(keys):
        group = data.get(key)
        if isinstance(group, dict):
            found = [(key, name, item, (g, name)) for name, item in group.items()]
        elif isinstance(group, list):
            found = [(key, None, item, (g, _ident(item) if by_id else 0)) for item in group]
        else:
            found = [] if group is None else [(key, _WHOLE, group, (g, 0))]
        entries += sorted(found, key=lambda e: e[3]) if by_id else found

    stamp = data.get("version")
    if not isinstance(stamp, int):
        stamp = zlib.crc32(dumps(data).encode())
    start, piece = 0, None
    if cursor is not None:
        start, piece = _resume(cursor, tag, entries, None if by_id else stamp)

    def after(n: int, k: int | None = None) -> str:
        if not by_id:
            return f"{tag}-{stamp}.{n}" + ("" if k is None else f".{k}")
        g, ident = entries[n][3]
        crc = 0 if k is None else zlib.crc32(dumps(entries[n][2]).encode())
        return f"{tag}-k.{g}.{k or 0}.{crc}.{ident}"

    out = {k: v for k, v in head.items() if cursor is None or len(dumps(v)) <= _SHORT}
    used = len(dumps(out)) + 100
    for n in range(start, len(entries)):
        key, name, item, _ = entries[n]
        one = item if name in (None, _WHOLE) else {name: item}
        size = len(dumps(one)) + 1
        if piece is None and used + size <= BUDGET:
            used += size
            if name is None:
                out.setdefault(key, []).append(item)
            elif name == _WHOLE:
                out[key] = item
            else:
                out.setdefault(key, {})[name] = item
            continue
        # Start a page with it; only an entry that fits none comes in pieces.
        long_head = cursor is None and used > 5000  # later pages have a short one
        if n > start or long_head or (piece is None and size <= BUDGET - 5000):
            out["next_cursor"] = after(n)
            break
        whole, k = dumps(one), piece or 0
        pieces = -(-len(whole) // _PIECE)
        if k >= pieces:
            raise _bad_cursor()
        out["piece"] = {
            "of": key,
            "piece": k + 1,
            "pieces": pieces,
            "json": whole[k * _PIECE : (k + 1) * _PIECE],
        }
        if k + 1 < pieces:
            out["next_cursor"] = after(n, k + 1)
        elif n + 1 < len(entries):
            out["next_cursor"] = after(n + 1)
        break
    return dumps(out)


def written(value: Any, keys: Sequence[str], reader: str) -> str:
    """A write's answer: never a cursor, which would have it called again. When
    cut, ``rest`` names the tool that reads it all."""
    out = json.loads(paged(value, keys, None))
    if out.pop("next_cursor", None) or out.get("piece"):
        out.pop("piece", None)
        out["rest"] = f"cut here: {reader} reads it all"
    return dumps(out)


def _ident(item: Any) -> int | str:
    return item["id"] if isinstance(item, dict) else item


def _bad_cursor() -> Exception:
    detail = "cursor: not a next_cursor of this, or nothing is left: call again without cursor"
    return tool_error(OpError(422, "invalid", detail))


def _resume(cursor: str, tag: str, entries: list, stamp: int | None) -> tuple[int, int | None]:
    """The entry, and piece of it, to go on with. ``stamp`` ``None``: by id."""
    head, _, rest = cursor.partition("-")
    if head != tag:
        raise _bad_cursor()
    if stamp is None:
        return _resume_by_id(rest, entries)
    fields = rest.split(".")
    if len(fields) not in (2, 3) or not all(map(_number, fields)):
        raise _bad_cursor()
    if int(fields[0]) != stamp:
        raise _changed()
    if int(fields[1]) >= len(entries):
        raise _bad_cursor()
    return int(fields[1]), int(fields[2]) if len(fields) == 3 else None


def _resume_by_id(rest: str, entries: list) -> tuple[int, int | None]:
    """``rest`` is ``k.group.piece.crc.ident``: the first entry not before it."""
    fields = rest.split(".", 4)
    if len(fields) != 5 or fields[0] != "k" or not all(map(_number, fields[1:4])):
        raise _bad_cursor()
    group, piece, crc = map(int, fields[1:4])
    for n, (_, _, item, (g, ident)) in enumerate(entries):
        if g < group:
            continue
        if isinstance(ident, int) and not _number(fields[4]):
            raise _bad_cursor()
        mark = int(fields[4]) if isinstance(ident, int) else fields[4]
        if g == group and ident < mark:
            continue
        if not piece:
            return n, None
        if (g, ident) != (group, mark) or zlib.crc32(dumps(item).encode()) != crc:
            break
        return n, piece
    raise _changed() if piece else _bad_cursor()


def _number(text: str) -> bool:
    return text.isdecimal() and len(text) <= 18


def _changed() -> Exception:
    detail = "it changed since that page: call again without cursor to start over"
    return tool_error(OpError(412, "changed", detail))
