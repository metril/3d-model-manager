"""Wording and escaping of text that leaves the app."""


def noun(n: int, one: str, many: str | None = None) -> str:
    """``one`` when ``n`` is 1, else ``many`` (default ``one`` + "s")."""
    return one if n == 1 else many or f"{one}s"


def plural(n: int, one: str, many: str | None = None) -> str:
    """``n`` followed by the matching noun: "1 file", "0 files"."""
    return f"{n} {noun(n, one, many)}"


FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(v: str) -> str:
    """A CSV cell that a spreadsheet would run as a formula is quoted."""
    return "'" + v if v and v[0] in FORMULA_PREFIXES else v
