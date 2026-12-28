"""What the catalogue's search reads: each entry's words, how common its size is
and where it sorts, written with the entry. Pure: migrations use it too."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.schemas.hardware import thread_form

_ALIASES = {
    ("screw", "socket"): "shcs din912",
    ("screw", "button"): "bhcs",
    ("screw", "countersunk"): "fhcs din7991 flat",
    ("screw", "set"): "grub din913",
    ("screw", "cheese"): "din84",
    ("screw", "low_profile"): "din7984",
    ("screw", "flange"): "din6921",
    ("screw", "thumb"): "knurled",
    ("screw", "shoulder"): "iso7379",
    ("nut", "hex"): "din934",
    ("nut", "lock"): "din985",
    ("washer", "flat"): "din125",
    ("insert", "wood"): "rampa",
    ("threaded_rod", None): "stud din975 din976 allthread",
    ("pin", None): "dowel din7 iso2338",
    ("o_ring", None): "oring",
    ("rivet", "dome"): "blind pop",
    ("spacer", None): "sleeve bushing",
}


def num(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def words(text: str) -> list[str]:
    """Query and entry alike: ``M3x8mm`` and ``m3 x 8`` both become ``m3``, ``8``."""
    text = text.lower().replace("×", "x")
    text = re.sub(r"\bm[0-9.]+x[0-9.]+", lambda m: thread_form(m[0]).lower(), text)
    text = re.sub(r"(?<=[\d\s])x(?=[\d\s])", " ", text)
    text = re.sub(r"(?<=\d)\s*mm\b", "", text)
    text = re.sub(r"\b(din|iso)[\s-]*(?=\d)", r"\1", text)
    text = re.sub(r"\bod(?=\d)", "od ", text)
    # Not the hyphen of 4-40.
    text = re.sub(r"(?<=[a-z])-(?=[a-z])|-(?=\d*[a-z])", " ", text)
    return [_word(w) for w in re.split(r"[\s,()_]+", text) if w]


def _word(word: str) -> str:
    if re.fullmatch(r"\d+\.\d+", word):
        return num(float(word))
    if re.match(r"(m|st)\d|#?\d+(/\d+)?-\d+$", word):
        return thread_form(word).lower()
    # "screws" finds "screw"; "brass" stays.
    if len(word) > 3 and word.isalpha() and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def like(token: str) -> str:
    """A number is a size: whole words only, so "m3 8" never finds M3 x 18."""
    escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"% {escaped} %" if any(c.isdigit() for c in token) else f"% {escaped}%"


def exact(query: list[str]) -> str | None:
    """The pattern of the entries that are exactly the size asked for."""
    threads = [w for w in query if re.match(r"(m|st)\d", w) or re.match(r"#?\d+(/\d+)?-\d", w)]
    numbers = [w for w in query if re.fullmatch(r"\d+(\.\d+)?", w)]
    pair = threads[:1] + numbers[:1] if threads else numbers[:2]
    return like(f"={pair[0]}x{pair[1]}") if len(pair) == 2 else None


def columns(
    category: str,
    spec: dict[str, Any],
    name: str,
    standard: str | None = None,
    makers: Iterable[str | None] = (),
) -> dict[str, Any]:
    """``search``, ``rank`` (0: a common size) and ``sort_key`` of an entry."""
    variant = spec.get("head") or spec.get("style")
    alias = _ALIASES.get((category, variant)) or _ALIASES.get((category, None), "")
    said = [name, standard, *makers, spec.get("code"), alias, category]
    said += [f"{k} {v}" for k, v in (spec.get("fields") or {}).items()]
    found = words(" ".join(t for t in said if t))
    found += [w[3:] for w in found if re.match(r"(din|iso)\d", w)]  # "4762" alone
    thread, length = spec.get("thread"), spec.get("length")
    across = thread.lower() if thread else spec.get("diameter")
    if across and length:
        found.append(f"={across if thread else num(across)}x{num(length)}")
    size = re.match(r"M([0-9.]+)", thread) if thread else None
    common = (not thread or bool(size and 2 <= float(size[1].rstrip(".")) <= 8)) and (
        length is None or 4 <= length <= 40
    )
    return {
        "search": f" {' '.join(found)} ",
        "rank": 0 if common else 1,
        "sort_key": natural(name),
    }


def natural(name: str) -> str:
    """As names sort: M3 x 8 before M3 x 10."""
    return re.sub(r"\d+(\.\d+)?", lambda m: f"{float(m[0]):012.4f}", name.lower())
