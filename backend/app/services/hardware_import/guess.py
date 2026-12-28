"""What a column with an unknown heading holds, told by its values. A guess,
which the person confirms. No words of any language."""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.services import hardware_typed
from app.services.hardware_import.kinds import Kind
from app.services.hardware_import.rows import _THREAD, _say, heading, squash

SAMPLE = 200
_MOST = 0.8
# Typed parts are mixed with things no kind names ("Cable clip"), and reading
# words as words costs nothing where it finds none.
_HALF = 0.5
_WHOLE = re.compile(r"\d{1,9}")


def _most(values: list[str], test, share: float = _MOST) -> bool:
    return sum(map(test, values)) >= share * len(values)


def is_size(value: str) -> bool:
    if _THREAD.search(value):
        return True
    return "category" in hardware_typed.read(value)[1]


def _what(
    values: list[str], options: dict[str, set[str]], claimed: set[str], parts: list[re.Pattern]
) -> str | None:
    for field, words in options.items():
        if field not in claimed and _most(values, lambda v, words=words: squash(v) in words):
            return field
    if _most(values, lambda v: bool(_THREAD.fullmatch(v.strip()))):
        # bare thread sizes; a second such column is read as words
        return "thread" if "thread" not in claimed else "text"

    def is_part(value: str) -> bool:
        said = squash(value)
        return is_size(value) or any(p.search(said) for p in parts)

    if _most(values, is_part, _HALF):
        return "text"
    if "quantity" not in claimed and _most(values, lambda v: bool(_WHOLE.fullmatch(v))):
        numbers = [int(v) for v in values if _WHOLE.fullmatch(v)]
        counting = len(numbers) > 2 and numbers == list(range(numbers[0], numbers[-1] + 1))
        return None if counting else "quantity"  # 1, 2, 3 ... numbers the rows
    return None


def columns(rows: Iterable[dict], kinds: dict[str, Kind], said: set[str]) -> dict[str, str]:
    """``{heading: field}`` of the headings that mean nothing and that the person
    has not mapped."""
    values: dict[str, list[str]] = {}
    for raw in rows:
        for name, value in raw.items():
            have = values.setdefault(str(name), [])
            if value not in (None, "") and str(value).strip():
                have.append(str(value).strip()[:200])
    known = {n: heading(n, kinds) for n in values}
    claimed = {f for f in known.values() if f and f != "text"}
    options: dict[str, set[str]] = {"kind": set()}
    for kind in kinds.values():
        options["kind"] |= {squash(w.replace("_", " ")) for w in (kind.id, *kind.words)}
        for name, field in kind.fields.items():
            for option in field.get("options", ()):
                words = (str(option["value"]), option.get("label", ""), *option.get("aliases", ()))
                options.setdefault(name, set()).update(squash(w) for w in words if w)
    parts = [_say(w.replace("_", " ")) for k in kinds.values() if k.id != "custom" for w in k.words]
    out: dict[str, str] = {}
    for name, found in values.items():
        unread = known[name] is None and name not in said and found
        if unread and (target := _what(found, options, claimed, parts)):
            out[name] = target
            if target != "text":
                claimed.add(target)
    return out
