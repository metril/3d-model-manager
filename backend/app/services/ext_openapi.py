"""The OpenAPI document of ``/api/ext/v2`` alone, for the API docs page.

Cut from the app's own schema, so a route can't be missed: its summary,
descriptions and examples sit beside it, and ``x-scope`` comes from the
dependency that guards it (see ``x_scope``).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

PREFIX = "/api/ext/v2"

TAGS = [
    {"name": "Key", "description": "Check a key."},
    {"name": "Printers", "description": "Status, camera, controls, printing and job history."},
    {"name": "Queue and slicing", "description": "The print queue and slice jobs."},
    {"name": "Upload and import", "description": "Add models and files, or import from a URL."},
    {
        "name": "Library",
        "description": "Models, versions, files, assemblies, guides and hardware. A key can read "
        "every model but change only its owner's. Nothing here prints, deletes or overwrites "
        "a file.",
    },
]

_ALWAYS = {
    "401": "Missing, wrong, revoked or expired key. An expired key adds X-API-Key-Expired.",
    "403": "The key lacks the scope, or its owner lacks the permission.",
    "429": "Over the rate limit. See Retry-After.",
}
_INVALID = "A parameter or the body is not valid."

_LIBRARY_ERROR = {
    "type": "object",
    "properties": {
        "detail": {"type": "string"},
        "code": {"type": "string"},
        "errors": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["detail", "code"],
}


def errors(described: dict[int, str]) -> dict[int | str, dict]:
    """A route's own ``responses=`` from ``{status: description}``."""
    return {code: {"description": text} for code, text in described.items()}


def _scope(dependant) -> str | None:
    """The ``x_scope`` of the nearest guarding dependency."""
    level = [dependant]
    while level:
        level = [child for d in level for child in d.dependencies]
        for child in level:
            if scope := getattr(child.call, "x_scope", None):
                return scope
    return None


def _refs(node) -> Iterator[str]:
    if isinstance(node, dict):
        if "$ref" in node:
            yield node["$ref"].rsplit("/", 1)[-1]
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def _field_docs(op: dict, route, schemas: dict) -> None:
    """Apply a body model's ``field_docs``: descriptions kept off the model
    itself, because MCP builds its tool inputs from it."""
    model = getattr(route.endpoint, "body_model", None)
    if model is None and route.body_field is not None:
        model = route.body_field.field_info.annotation
    if docs := getattr(model, "field_docs", None):
        ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        name = ref.rsplit("/", 1)[-1]
        schema = schemas[name]
        for field, text in docs.items():
            schema["properties"][field]["description"] = text


def _operation(op: dict, route, schemas: dict) -> None:
    scope = _scope(route.dependant)
    op["x-scope"] = scope
    params = [
        p
        for p in op.pop("parameters", [])
        if not (p["in"] == "header" and p["name"].lower() in ("authorization", "x-api-key"))
    ]
    if params:
        op["parameters"] = params
    responses = op["responses"]
    if model := getattr(route.endpoint, "body_model", None):
        # A body the handler reads itself: the schema is documentation only.
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = schema
        content = op["requestBody"]["content"]["application/json"]
        content["schema"] = {"$ref": f"#/components/schemas/{model.__name__}"}
    elif not params and "requestBody" not in op:
        responses.pop("422", None)  # only the key headers could fail
    _field_docs(op, route, schemas)
    for code, text in _ALWAYS.items():
        responses.setdefault(code, {"description": text})
    if "422" in responses and responses["422"].get("description") == "Validation Error":
        responses["422"]["description"] = _INVALID
    if scope in ("library", "inventory"):  # both are library routes
        for code, response in responses.items():
            if code.startswith(("4", "5")) and code != "409":
                response["content"] = {"application/json": {"schema": _LIBRARY_ERROR}}


def build(app: FastAPI) -> dict:
    full = app.openapi()
    paths = {p: copy.deepcopy(v) for p, v in full["paths"].items() if p.startswith(PREFIX + "/")}
    schemas = copy.deepcopy(full["components"]["schemas"])
    for context in iter_route_contexts(app.routes):
        for method in getattr(context.original_route, "methods", None) or ():
            if op := paths.get(context.path_format, {}).get(method.lower()):
                _operation(op, context.original_route, schemas)

    for schema in schemas.values():
        schema.pop("description", None)  # class docstrings: notes for developers

    wanted: set[str] = set()
    todo = list(_refs(paths))
    while todo:
        name = todo.pop()
        if name not in wanted:
            wanted.add(name)
            todo.extend(_refs(schemas[name]))
    return {
        "openapi": full["openapi"],
        "info": {
            "title": f"{full['info']['title']} API",
            "version": full["info"]["version"],
            "description": "Script your library and printers with an API key.",
        },
        "tags": TAGS,
        "paths": paths,
        "components": {
            "schemas": {name: schemas[name] for name in sorted(wanted)},
            "securitySchemes": {"ApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}},
        },
        "security": [{"ApiKey": []}],
    }


def cached(app: FastAPI) -> dict:
    if not hasattr(app.state, "ext_openapi"):
        app.state.ext_openapi = build(app)
    return app.state.ext_openapi
