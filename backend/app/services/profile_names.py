"""Names of the profiles and recipes an AI creates: they all end in " (AI)".
That keeps them apart from the names a 3MF or a child profile refers to, and
automatic printer-profile choice takes them last."""

from __future__ import annotations

import re
import unicodedata

_SUFFIX = re.compile(r" \(AI( [0-9]+)?\)$")


def is_ai_name(name: str) -> bool:
    return bool(_SUFFIX.search(name))


def ai_name(wanted: str, n: int = 1) -> str:
    """``wanted`` marked as AI-made; ``n`` > 1 numbers it."""
    if n == 1 and is_ai_name(wanted):
        return wanted
    return f"{_SUFFIX.sub('', wanted)} (AI{f' {n}' if n > 1 else ''})"


def _hidden(char: str) -> bool:
    """Line breaks, control and invisible or text-direction characters."""
    return unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")


def has_hidden(name: str) -> bool:
    return any(map(_hidden, name))


def without_hidden(name: str) -> str:
    return "".join(c for c in name if not _hidden(c))
