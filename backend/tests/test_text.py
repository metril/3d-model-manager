import ast
import re
from pathlib import Path

import pytest

from app.text import noun, plural


@pytest.mark.parametrize(("n", "expected"), [(0, "0 files"), (1, "1 file"), (2, "2 files")])
def test_plural(n, expected):
    assert plural(n, "file") == expected


def test_irregular():
    assert noun(1, "was", "were") == "was"
    assert noun(2, "was", "were") == "were"


def _shown_strings(tree):
    """String literals, without docstrings and log messages."""
    skipped = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skipped.add(node.value)
        elif isinstance(node, ast.Call) and ast.unparse(node.func).startswith(("logger.", "log.")):
            skipped.update(ast.walk(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in skipped:
            yield node


def test_no_lazy_plurals_in_app():
    app = Path(__file__).resolve().parent.parent / "app"
    found = [
        f"{path.relative_to(app)}:{node.lineno}"
        for path in app.rglob("*.py")
        for node in _shown_strings(ast.parse(path.read_text()))
        if re.search(r"\w(?<!http)\((s|es)\)", node.value)
    ]
    assert found == []
