"""What a pack may not do (FORMAT.md section 7). Nothing here caps rows."""

from __future__ import annotations

import json
import math
import unicodedata
from typing import Any

MAX_DEPTH = 50
MAX_JSON = 16 * 1024**2  # a descriptor, kinds or a JSON table is read in memory
MAX_LINE = 1024**2  # one line of a table
# A zip may unpack to this many times its size; small ones to at least the floor.
RATIO = 200
FLOOR = 256 * 1024**2


class PackError(Exception):
    """The whole pack is refused; the text says why."""


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise PackError("the JSON has a key twice in one object")
    return out


def _no_constants(name: str) -> None:
    raise PackError(f"the JSON holds {name}, which is not a number")


def _number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        _no_constants(text)
    return value


def load_json(data: bytes, what: str = "datapackage.json") -> Any:
    if len(data) > MAX_JSON:
        raise PackError(
            f"{what} is larger than {MAX_JSON // 1024**2} MB, more than is read at once"
        )
    try:
        out = json.loads(
            data.decode("utf-8-sig"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constants,
            parse_float=_number,
        )
    except (ValueError, RecursionError) as exc:
        raise PackError(f"{what} is not valid JSON: {str(exc)[:200]}") from None
    todo = [(out, 1)]
    while todo:
        node, depth = todo.pop()
        if depth > MAX_DEPTH:
            raise PackError(f"{what} nests deeper than {MAX_DEPTH} levels")
        if isinstance(node, dict):
            todo.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            todo.extend((v, depth + 1) for v in node)
    return out


def path_problem(path: str) -> str | None:
    """Why ``path`` may not be read from a pack; ``None`` when it may."""
    if not path or len(path) > 500:
        return "is empty or too long"
    if "\\" in path or any(ord(c) < 32 for c in path):
        return "holds a backslash or a control character"
    if "://" in path:
        return "is an address, and addresses are never fetched"
    if path.startswith("/") or ".." in path.split("/") or ":" in path.split("/")[0]:
        return "points outside the pack"
    if unicodedata.normalize("NFC", path) != path:
        return "is not in Unicode normal form C"
    return None


def clean(value: Any) -> Any:
    """Without NUL, which the database cannot hold."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def credits(value: Any) -> list[dict] | None:
    """``licenses``, ``sources`` or ``contributors``: the objects that name
    something, in text."""
    if not isinstance(value, list):
        return None
    keys = ("name", "title", "path")
    out = [
        x
        for x in value
        if isinstance(x, dict)
        and any(k in x for k in keys)
        and all(isinstance(x[k], str) for k in keys if k in x)
    ]
    return out or None
