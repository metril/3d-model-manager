"""The tools of ``/mcp``, one module per key scope. A connection lists and may
call only the tools of the scopes it holds.

A module has a ``SCOPE`` and a ``register(tool, app)``; list it in ``MODULES``.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from app.mcp_tools import library
from app.mcp_tools.common import audit_call, request_state, session
from app.services import mcp_guard

MODULES = (library,)


class ScopedServer(MCPServer):
    """An ``MCPServer`` whose tools each belong to a key scope."""

    def __init__(self, app: FastAPI, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.app = app
        self.tool_scopes: dict[str, str] = {}
        self.middleware.append(self._guard)
        for module in MODULES:
            module.register(self._registrar(module.SCOPE), app)

    def _registrar(self, scope: str):
        def tool(
            description: str,
            *,
            read_only: bool = False,
            idempotent: bool | None = None,
            structured: bool | None = None,
        ):
            register = self.tool(
                description=description,
                structured_output=structured,
                annotations=ToolAnnotations(
                    read_only_hint=read_only,
                    destructive_hint=False,
                    idempotent_hint=True if read_only else idempotent,
                    open_world_hint=False,
                ),
            )

            def add(fn):
                self.tool_scopes[fn.__name__] = scope
                return register(fn)

            return add

        return tool

    async def _guard(self, ctx, call_next):
        """Around every message: nothing may print, queue or delete, and only
        the tools of the key's scopes are listed."""
        auth = ctx.request.scope["state"]["mcp_auth"]
        with mcp_guard.over_mcp(mcp_guard.Origin("key", auth.key.id, auth.key.label)):
            result = await call_next(ctx)
        if ctx.method == "tools/list":
            result["tools"] = [
                t for t in result["tools"] if auth.has_scope(self.tool_scopes[t["name"]])
            ]
        return result

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None):
        scope = self.tool_scopes.get(name)
        auth = request_state(context)["mcp_auth"]
        if scope and not auth.has_scope(scope):
            reason = f"missing scope: {scope}"
            async with session(self.app) as (db, _):
                await audit_call(
                    db, auth, auth.ctx.user.id, "api_key:denied", tool=name, reason=reason
                )
            raise ToolError(json.dumps({"status": 403, "code": "missing_scope", "detail": reason}))
        return await super().call_tool(name, arguments, context)
