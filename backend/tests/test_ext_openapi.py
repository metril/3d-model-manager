"""``GET /api/ext/v2/openapi.json``: every key route is documented, nothing
else leaks in, and each example is one the route would accept."""

from __future__ import annotations

import json

import pytest
from fastapi.routing import iter_route_contexts

from app.main import create_app
from app.services import ext_openapi

SCOPES = {"any", "read", "control", "queue", "upload", "library", "inventory"}


@pytest.fixture(scope="module")
def app():
    return create_app()


@pytest.fixture(scope="module")
def spec(app) -> dict:
    return ext_openapi.build(app)


def _ops(spec: dict):
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            yield f"{method.upper()} {path}", op


def _problems(spec: dict) -> list[str]:
    tags = {t["name"] for t in spec["tags"]}
    out = []
    for name, op in _ops(spec):
        bad = []
        if len(op.get("tags", [])) != 1 or op["tags"][0] not in tags:
            bad.append("tag")
        if not op.get("summary") or not op.get("description"):
            bad.append("summary/description")
        if op.get("x-scope") not in SCOPES:
            bad.append("x-scope")
        bad += [f"param {p['name']}" for p in op.get("parameters", []) if not p.get("description")]
        bad += [f"response {c}" for c, r in op["responses"].items() if not r.get("description")]
        content = op.get("requestBody", {}).get("content", {}).get("application/json")
        if content is not None:
            if "example" not in content:
                bad.append("example")
            schema = content["schema"]
            if "$ref" in schema:
                schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
            if not schema.get("properties"):
                bad.append("body schema")
            bad += [
                f"field {f}"
                for f, v in schema.get("properties", {}).items()
                if not v.get("description")
            ]
        out += [f"{name}: {b}" for b in bad]
    return out


def test_every_operation_is_documented(spec):
    assert _problems(spec) == []


def test_descriptions_are_written_for_readers(spec):
    def texts(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("description", "summary") and isinstance(value, str):
                    yield value
                else:
                    yield from texts(value)
        elif isinstance(node, list):
            for value in node:
                yield from texts(value)

    for text in texts(spec):
        assert "``" not in text, text
        assert "/ext/v2" not in text.replace("/api/ext/v2", ""), text


def test_a_new_undocumented_route_fails(app):
    other = create_app()

    @other.post("/api/ext/v2/undocumented")
    async def undocumented(body: dict) -> None: ...

    assert any("undocumented" in p for p in _problems(ext_openapi.build(other)))


def test_only_the_ext_routes_and_what_they_reach(app, spec):
    full = app.openapi()
    assert set(spec["paths"]) == {p for p in full["paths"] if p.startswith("/api/ext/v2/")}
    reached: set[str] = set()
    todo = list(ext_openapi._refs(spec["paths"]))
    while todo:
        name = todo.pop()
        if name not in reached:
            reached.add(name)
            todo += ext_openapi._refs(spec["components"]["schemas"][name])
    assert reached == set(spec["components"]["schemas"])
    assert "#/$defs/" not in json.dumps(spec)
    for name, op in _ops(spec):
        headers = {p["name"].lower() for p in op.get("parameters", []) if p["in"] == "header"}
        assert not headers & {"authorization", "x-api-key"}, name
    assert spec["security"] == [{"ApiKey": []}]


def test_examples_are_accepted_by_their_route(app, spec):
    checked = 0
    for context in iter_route_contexts(app.routes):
        for method in getattr(context.original_route, "methods", None) or ():
            op = spec["paths"].get(context.path_format, {}).get(method.lower())
            content = (op or {}).get("requestBody", {}).get("content", {})
            if "application/json" not in content:
                continue
            route = context.original_route
            model = getattr(route.endpoint, "body_model", None)
            model = model or route.body_field.field_info.annotation
            model.model_validate_json(json.dumps(content["application/json"]["example"]))
            checked += 1
    assert checked >= 12


def test_scopes_come_from_the_guard(spec):
    def scope(method: str, path: str) -> str:
        return spec["paths"][f"/api/ext/v2{path}"][method]["x-scope"]

    assert scope("get", "/ping") == "any"
    assert scope("get", "/printers") == "read"
    assert scope("post", "/printers/{printer_id}/pause") == "control"
    assert scope("post", "/queue") == "queue"
    assert scope("put", "/uploads") == "upload"
    assert scope("put", "/library/versions/{version_id}/files") == "library"
    # an inventory key always holds library too
    assert scope("post", "/library/hardware") == "inventory"


async def test_document_is_public(client):
    r = await client.get("/api/ext/v2/openapi.json")
    assert r.status_code == 200
    assert r.json()["openapi"].startswith("3.1") and "/api/ext/v2/ping" in r.json()["paths"]
