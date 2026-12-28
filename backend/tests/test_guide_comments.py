"""Guide comments, and adding a guide's lists to a project."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import csv
import io
import json

import pytest

from app.api.events import _forward
from app.models import Model
from tests.assembly_helpers import match
from tests.test_guides import ASSEMBLY, env, guide, rds, step  # noqa: F401  (fixtures)
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


def _url(env, vid=None) -> str:
    return f"/api/revisions/{vid or env.vid}/guide"


async def _say(env, body: str, step_id=None, who=None):
    return await (who or env.session).post(
        f"{_url(env)}/comments", json={"body": body, "step_id": step_id}
    )


async def _setup(env, doc=None):
    r = await env.put(ASSEMBLY, kind="assembly")
    assert r.status_code == 200, r.text
    r = await env.put(doc or guide())
    assert r.status_code == 200, r.text


async def test_rules_counts_etag_and_event(env, make_user, login_as, rds):
    await _setup(env)
    owner = env.session
    other = await login_as(await make_user("member"))
    r = await owner.get(f"{_url(env)}/outline")
    tag, version = r.headers["etag"], r.json()["version"]
    assert r.json()["open_comments"] == 0

    listen = rds.pubsub()
    listen.subscribe("tdmm:events")
    listen.get_message(timeout=1)
    step_id = step()["id"]
    r = await _say(env, "  =Screw is too short  ", step_id, other)
    assert r.status_code == 201, r.text
    mine = r.json()
    assert mine["body"] == "=Screw is too short" and mine["step_id"] == step_id
    assert (mine["can_edit"], mine["can_resolve"], mine["can_delete"]) == (True, False, True)
    said = {"type": "guide.comments_changed", "revision_id": env.vid}
    event = json.loads(listen.get_message(timeout=2)["data"])
    assert event == said | {"open_comments": 1, "step_id": step_id, "step_open_comments": 1}
    assert not _forward(json.dumps(event), set(), True, True)  # API keys
    assert (await _say(env, "x", "nope", other)).json()["code"] == "unknown_step"
    assert (await _say(env, "   ", who=other)).status_code == 422
    one = f"/api/guide-comments/{mine['id']}"
    assert (await other.patch(one, json={"resolved": True})).status_code == 403
    r = await other.patch(one, json={"body": "Longer screw"})
    assert r.json()["body"] == "Longer screw"
    second = (await _say(env, "Whole guide", who=other)).json()
    listen.get_message(timeout=2)  # the changed text
    # On the guide itself: no step to count.
    event = json.loads(listen.get_message(timeout=2)["data"])
    assert event == said | {"open_comments": 2, "step_id": None, "step_open_comments": None}

    r = await owner.get(f"{_url(env)}/outline", headers={"If-None-Match": tag})
    assert r.status_code == 200 and r.json()["version"] == version
    assert r.json()["open_comments"] == 2
    assert r.json()["sections"][0]["steps"][0]["open_comments"] == 1
    assert (await owner.get(_url(env))).json()["open_comments"] == 2
    r = await owner.get(f"{_url(env)}/comments", params={"limit": 1})
    assert [c["id"] for c in r.json()["items"]] == [second["id"]]
    r = await owner.get(
        f"{_url(env)}/comments", params={"limit": 1, "cursor": r.json()["next_cursor"]}
    )
    assert [c["id"] for c in r.json()["items"]] == [mine["id"]] and r.json()["next_cursor"] is None

    assert (await owner.patch(one, json={"body": "mine now"})).status_code == 403
    r = await owner.patch(one, json={"resolved": True})
    assert r.json()["resolved_by"] and r.json()["resolved_at"]
    event = json.loads(listen.get_message(timeout=2)["data"])
    assert event == said | {"open_comments": 1, "step_id": step_id, "step_open_comments": 0}
    listen.close()
    r = await owner.get(f"{_url(env)}/comments", params={"state": "resolved"})
    assert [c["id"] for c in r.json()["items"]] == [mine["id"]]

    # Keys: open ones, marked as a person's, no counts in their outline.
    r = await env.client.get(f"{env.url()}/comments", headers=env.h)
    assert [c["body"] for c in r.json()["items"]] == ["Whole guide"]
    assert "people" in r.json()["note"] and r.json()["items"][0]["author"]
    r = await env.client.get(f"{env.url()}/outline", headers=env.h)
    assert "open_comments" not in r.json()
    assert "open_comments" not in r.json()["sections"][0]["steps"][0]
    assert "open_comments" not in (await env.get()).json()

    assert (await owner.delete(f"/api/guide-comments/{second['id']}")).status_code == 204
    assert (await owner.delete(f"/api/guide-comments/{second['id']}")).status_code == 404


async def test_trashed_model_tells_nothing_and_new_versions_copy_open(env, db_session):
    await _setup(env)
    kept = (await _say(env, "open")).json()
    done = (await _say(env, "done")).json()
    await env.session.patch(f"/api/guide-comments/{done['id']}", json={"resolved": True})
    r = await env.client.post(
        f"/api/ext/v2/library/models/{env.mid}/versions",
        json={"base_version_id": env.vid},
        headers=env.h,
    )
    assert r.status_code == 201, r.text
    new = r.json()["id"]
    r = await env.session.get(f"{_url(env, new)}/comments", params={"state": "all"})
    assert [(c["body"], c["created_at"]) for c in r.json()["items"]] == [
        ("open", kept["created_at"])
    ]

    model = await db_session.get(Model, env.mid)
    model.deleted_at = model.created_at
    await db_session.commit()
    assert (await env.session.get(f"{_url(env)}/comments")).status_code == 404
    r = await env.session.patch(f"/api/guide-comments/{kept['id']}", json={"body": "x"})
    assert r.status_code == 404


async def test_mcp_reads_comments(env, app):
    await _setup(env)
    for n in range(3):
        await _say(env, f"c{n}")
    async with connect(app, env.h) as client:
        args = {"version_id": env.vid, "comments": True, "limit": 2}
        out = (await call(client, "get_assembly_guide", **args))[0]
        assert [c["body"] for c in out["comments"]] == ["c2", "c1"]
        assert "instructions" in out["note"]
        args = {"version_id": env.vid, "cursor": out["next_cursor"]}
        out = (await call(client, "get_assembly_guide", **args))[0]
        assert [c["body"] for c in out["comments"]] == ["c0"]


async def test_items_from_guide(env, make_user, login_as):
    doc = guide()
    doc["items"][0] |= {"quantity": 0.35, "unit": "m", "name": "=Tube", "url": "https://a.test/t"}
    await _setup(env, doc)
    r = await env.session.post("/api/projects", json={"name": "Build"})
    pid = r.json()["id"]
    add = f"/api/projects/{pid}/items/from-guide"

    r = await env.session.post(add, json={"revision_id": env.vid, "copies": 2})
    assert r.json() == {"added": 3, "updated": 0, "unchanged": 0}, r.text
    items = {i["name"]: i for i in (await env.session.get(f"/api/projects/{pid}")).json()["items"]}
    assert items["Knob"]["quantity"] == 4 and items["Knob"]["file_id"]
    tube = items["=Tube (m)"]
    assert (tube["quantity"], tube["unit_cost"]) == (1, 0.05)
    r = await env.session.post(add, json={"revision_id": env.vid, "copies": 2})
    assert r.json() == {"added": 0, "updated": 0, "unchanged": 3}

    patch = {"notes": "mine", "unit_cost": 9}
    await env.session.patch(f"/api/projects/{pid}/items/{tube['id']}", json=patch)
    doc["items"][0] |= {"unit_cost": 1, "url": "https://a.test/new", "notes": "theirs"}
    assert (await env.put(doc, headers=match(1))).status_code == 200
    r = await env.session.post(add, json={"revision_id": env.vid, "copies": 3})
    assert r.json() == {"added": 0, "updated": 3, "unchanged": 0}
    items = {i["name"]: i for i in (await env.session.get(f"/api/projects/{pid}")).json()["items"]}
    tube = items["=Tube (m)"]
    assert (tube["notes"], tube["unit_cost"], tube["quantity"]) == ("mine", 9, 2)
    assert tube["url"] == "https://a.test/new" and len(items) == 3

    r = await env.session.get(f"/api/projects/{pid}/export", params={"format": "csv"})
    assert "'=Tube (m)" in [row[1] for row in csv.reader(io.StringIO(r.text))]

    other = await login_as(await make_user("member"))
    r = await other.post(add, json={"revision_id": env.vid})
    assert r.status_code == 403


async def test_public_url_for_everyone(env):
    r = await env.session.get("/api/features")
    assert r.json()["public_url"] is None


async def test_adding_again_changes_nothing(env):
    """Bought items with costs that round, a link and a length."""
    doc = guide()
    link = "https://a.test/x?q=1"
    doc["items"] = [
        {"id": "a", "name": "Tube", "quantity": 0.35, "unit": "m", "unit_cost": 2.675, "url": link},
        {"id": "b", "name": "Wire", "quantity": 1.5, "unit": "m", "unit_cost": 0.1, "url": link},
        {"id": "c", "name": "Glue", "quantity": 1, "unit_cost": 3, "notes": ""},
        {"id": "s", "name": "Screw", "quantity": 4},
    ]
    await _setup(env, doc)
    pid = (await env.session.post("/api/projects", json={"name": "Build"})).json()["id"]
    add = f"/api/projects/{pid}/items/from-guide"
    body = {"revision_id": env.vid, "copies": 3}
    first = (await env.session.post(add, json=body)).json()
    assert first == {"added": 6, "updated": 0, "unchanged": 0}
    before = (await env.session.get(f"/api/projects/{pid}")).json()
    for _ in range(2):
        r = await env.session.post(add, json=body)
        assert r.json() == {"added": 0, "updated": 0, "unchanged": 6}, r.text
    assert (await env.session.get(f"/api/projects/{pid}")).json() == before
