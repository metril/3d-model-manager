"""What a request made over MCP may never do.

The MCP server runs every message inside ``over_mcp``. Each service that prints,
queues, controls a printer or deletes files, models, profiles or recipes starts
with ``deny_over_mcp()``, so a tool that reaches one by mistake is refused.
Web requests and workers never enter ``over_mcp``.

The flag is a context variable: ``anyio.to_thread`` and ``run_sync`` carry it
along, a bare ``threading.Thread`` or ``run_in_executor`` only with
``contextvars.copy_context``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException, status


@dataclass(frozen=True)
class Origin:
    """How a change arrived: ``app`` (web and REST), or over MCP with an API
    ``key`` or a signed-in ``connection``."""

    via: str = "app"
    via_id: int | None = None
    via_label: str | None = None


_mcp: ContextVar[Origin | None] = ContextVar("mcp_origin", default=None)


@contextlib.contextmanager
def over_mcp(origin: Origin) -> Iterator[None]:
    token = _mcp.set(origin)
    try:
        yield
    finally:
        _mcp.reset(token)


def current_origin() -> Origin:
    return _mcp.get() or Origin()


def deny_over_mcp() -> None:
    if _mcp.get() is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "not allowed over MCP: no printing, queueing, settings, replacing or deleting",
        )
