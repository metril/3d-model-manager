"""What the catalogue's search reads: each entry's words, how common its size is
and where it sorts, written with the entry. Pure: migrations use it too."""

from __future__ import annotations

import re
from collections.abc import Iterable
from math import gcd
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


def is_inch(thread: Any) -> bool:
    """#4-40 and 1/4-20 are; M3 and ST2.2 are not."""
    return isinstance(thread, str) and (thread[:1] == "#" or thread[:1].isdigit())


def _fraction(value: float) -> tuple[int, str] | None:
    """``(whole, "3/16" or "")`` of a length that is a whole number of 1/64 in."""
    parts = value / 25.4 * 64
    if abs(parts - round(parts)) > 1e-3 or round(parts) < 1:
        return None
    whole, rest = divmod(round(parts), 64)
    common = gcd(rest, 64)
    return whole, f"{rest // common}/{64 // common}" if rest else ""


def length(value: float, inch: bool) -> str:
    """A length (mm) in a name; beside an inch thread it says its unit."""
    if not inch:
        return num(value)
    if found := _fraction(value):
        return " ".join(str(x) for x in found if x) + '"'
    return f"{num(value)} mm"


def words(text: str) -> list[str]:
    """Query and entry alike: ``M3x8mm`` and ``m3 x 8`` both become ``m3``, ``8``."""
    text = text.lower().replace("×", "x")
    text = re.sub(r"\bm[0-9.]+x[0-9.]+", lambda m: thread_form(m[0]).lower(), text)
    text = re.sub(r"(?<=[\d\s])x(?=[\d\s])", " ", text)
    text = re.sub(r"(?<=\d)\s*mm\b", "", text)
    text = re.sub(r'(?<=\d)\s*["″]', "", text)  # 3/16"
    text = re.sub(r"(?<![\d./-])(\d+) (\d+/\d+)(?![\d-])", r"\1-\2", text)  # 1 1/2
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
    numbers = [w for w in query if re.fullmatch(r"\d+(\.\d+)?|(\d+-)?\d+/\d+", w)]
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
    thread, long = spec.get("thread"), spec.get("length")
    across = thread.lower() if thread else spec.get("diameter")
    if across and long:
        across = across if thread else num(across)
        found.append(f"={across}x{num(long)}")
    if is_inch(thread):  # found by the mm too, and by inches written either way
        for key, value in spec.items():
            if not isinstance(value, int | float) or isinstance(value, bool):
                continue
            found.append(num(value))
            if fraction := _fraction(value):
                said = "-".join(str(x) for x in fraction if x)
                found.append(said)
                if key == "length":
                    found.append(f"={across}x{said}")
    size = re.match(r"M([0-9.]+)", thread) if thread else None
    common = (not thread or bool(size and 2 <= float(size[1].rstrip(".")) <= 8)) and (
        long is None or 4 <= long <= 40
    )
    return {
        "search": f" {' '.join(found)} ",
        "rank": 0 if common else 1,
        # by the real length, not by how a fraction is written
        "sort_key": natural(_in_mm(name) if is_inch(thread) else name),
    }


def _in_mm(name: str) -> str:
    def mm(m: re.Match) -> str:
        whole, top, bottom, alone = m.groups()
        inches = int(alone) if alone else int(whole or 0) + int(top) / int(bottom)
        return num(inches * 25.4)

    name = re.sub(r'(?<![\d/])(?:(?:(\d+) )?(\d+)/(\d+)|(\d+))"', mm, name)
    return re.sub(r"(?<=\d) mm\b", "", name)


def natural(name: str) -> str:
    """As names sort: M3 x 8 before M3 x 10."""
    return re.sub(r"\d+(\.\d+)?", lambda m: f"{float(m[0]):012.4f}", name.lower())
