"""The tools of ``/mcp``, one module per key scope. A connection lists and may
call only the tools of the scopes it holds.

A module has a ``SCOPE`` and a ``register(tool, app)``; list it in ``MODULES``.
"""

from __future__ import annotations

import functools
import json
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from app.mcp_tools import answers, files, hardware_packs, inventory, library, profiles, slicing
from app.mcp_tools.common import (
    audit_call,
    request_state,
    session,
    tool_name,
    tool_scope,
)
from app.services import api_tokens, mcp_guard

MODULES = (library, inventory, hardware_packs, slicing, files, profiles)


# Values of these keys are one line; others (notes, descriptions) may have more.
_ONE_LINE = {"name", "path", "brand", "color_name", "vendor", "kind", "material_type", "q"}


def _bad_text(value: object, key: str = "") -> str | None:
    """Why ``value`` holds a control character that must not be stored."""
    if isinstance(value, str):
        allowed = "" if key in _ONE_LINE else "\t\n\r"
        if any((ord(c) < 32 or ord(c) == 127) and c not in allowed for c in value):
            return f"{key or 'a value'} holds a control character: send plain text"
    elif isinstance(value, dict):
        for k, v in value.items():
            if reason := _bad_text(k, "name") or _bad_text(v, str(k)):
                return reason
    elif isinstance(value, list):
        for v in value:
            if reason := _bad_text(v, key):
                return reason
    return None


def _as_text(fn):
    """``fn`` answering compact JSON; text and pictures go as they are."""

    @functools.wraps(fn)
    async def answer(*args: Any, **kwargs: Any) -> Any:
        out = await fn(*args, **kwargs)
        if isinstance(out, str):
            return out
        if isinstance(out, list) and all(isinstance(v, str | Image) for v in out):
            return out
        return answers.text(out)

    return answer


class ScopedServer(MCPServer):
    """An ``MCPServer`` whose tools each belong to a key scope."""

    def __init__(self, app: FastAPI, *args: Any, **kwargs: Any) -> None:
        self.tool_scopes: dict[str, tuple[str, ...]] = {}
        super().__init__(*args, **kwargs)
        self.app = app
        self.middleware.append(self._guard)
        for module in MODULES:
            module.register(self._registrar(module.SCOPE), app)

    def add_tool(self, fn, name: str | None = None, **kwargs: Any) -> None:
        scopes = self.tool_scopes.get(name or fn.__name__)
        if not scopes or not set(scopes) <= set(api_tokens.SCOPE_PERMS):
            raise ValueError(f"tool {name or fn.__name__} has no key scope: register it by scope")
        super().add_tool(fn, name=name, **kwargs)

    def _registrar(self, scope: str):
        def tool(
            description: str,
            *,
            title: str,
            destructive: bool = False,
            read_only: bool = False,
            idempotent: bool | None = None,
            also: tuple[str, ...] = (),
        ):
            """``also``: further scopes, any one of which opens the tool.
            ``destructive``: it can change or remove what is there."""
            register = self.tool(
                title=title,
                description=description,
                # One answer, as text: no output schema.
                structured_output=False,
                annotations=ToolAnnotations(
                    read_only_hint=read_only,
                    destructive_hint=destructive,
                    idempotent_hint=True if read_only else idempotent,
                    open_world_hint=False,
                ),
            )

            def add(fn):
                self.tool_scopes[fn.__name__] = (scope, *also)
                register(_as_text(fn))
                return fn

            return add

        return tool

    async def _guard(self, ctx, call_next):
        """Around every message: nothing may print, queue or delete, and only
        the tools of the key's scopes are listed."""
        auth = ctx.request.scope["state"]["mcp_auth"]
        with mcp_guard.over_mcp(mcp_guard.Origin(auth.kind, auth.key.id, auth.key.label)):
            result = await call_next(ctx)
        if ctx.method == "tools/list":
            result["tools"] = [t for t in result["tools"] if self._open(auth, t["name"])]
        return result

    def _scope(self, auth, name: str) -> str | None:
        """The first of the tool's scopes that is open to ``auth``."""
        return next((s for s in self.tool_scopes.get(name, ()) if auth.has_scope(s)), None)

    def _open(self, auth, name: str) -> bool:
        return self._scope(auth, name) is not None

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None):
        auth = request_state(context)["mcp_auth"]
        known = name in {t.name for t in await self.list_tools()}
        if known and not self._open(auth, name):
            reason = f"missing scope: {' or '.join(self.tool_scopes.get(name, ()))}"
            async with session(self.app) as (db, _):
                await audit_call(
                    db, auth, auth.ctx.user.id, "api_key:denied", tool=name, reason=reason
                )
            raise ToolError(json.dumps({"status": 403, "code": "missing_scope", "detail": reason}))
        # As the tool will get them: an object may arrive as a JSON string.
        tool = self._tool_manager.get_tool(name)
        parsed = tool.fn_metadata.pre_parse_json(arguments) if tool else arguments
        if reason := _bad_text(parsed):
            raise ToolError(json.dumps({"status": 422, "code": "invalid", "detail": reason}))
        token = tool_scope.set(self._scope(auth, name) or "")
        named = tool_name.set(name)
        try:
            return await super().call_tool(name, arguments, context)
        finally:
            tool_scope.reset(token)
            tool_name.reset(named)
