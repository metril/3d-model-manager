"""Count wording for user-facing messages."""


def noun(n: int, one: str, many: str | None = None) -> str:
    """``one`` when ``n`` is 1, else ``many`` (default ``one`` + "s")."""
    return one if n == 1 else many or f"{one}s"


def plural(n: int, one: str, many: str | None = None) -> str:
    """``n`` followed by the matching noun: "1 file", "0 files"."""
    return f"{n} {noun(n, one, many)}"
