"""CI guard: no mutating route or MCP tool without a declared access rule."""

from __future__ import annotations

from collections import Counter

import pytest

from app.main import create_app
from tests.ownership import rules

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def _walk(routes, prefix: str = ""):
    """Every mutating route, hidden ones (``include_in_schema=False``) too."""
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _walk(included.routes, prefix + route.include_context.prefix)
        elif methods := getattr(route, "methods", None):
            for method in methods & _MUTATING:
                yield method, prefix + route.path
        elif hasattr(route, "routes"):
            yield from _walk(route.routes, prefix + route.path)


async def _actual() -> set[tuple[str, str]]:
    app = create_app()
    routes = set(_walk(app.routes))
    tools = await app.state.mcp.server.list_tools()
    return routes | {("MCP", tool.name) for tool in tools}


async def test_every_mutating_route_and_tool_is_declared():
    actual, declared = await _actual(), set(rules.declared())
    assert len(actual) > 300
    assert not actual - declared, "declare these in tests/ownership/rules.py"
    assert not declared - actual, "these no longer exist"


def test_no_route_is_declared_twice():
    assert [e for e, n in Counter(rules.declared()).items() if n > 1] == []
