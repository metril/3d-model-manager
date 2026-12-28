"""Guides read and changed in parts: the answers, their cost and size."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import asyncio
import contextlib
import json

import pytest
from sqlalchemy import event

from app.db import get_engine
from tests.assembly_helpers import NEW, match
from tests.test_guides import ASSEMBLY, env, guide, ops, rds, step  # noqa: F401
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


def plain(i: int, **extra) -> dict:
    return {"id": f"s{i}", "title": f"Step {i}", **extra}


def long_guide(steps: int, **extra) -> dict:
    return {
        "items": [{"id": "s", "name": "Screw", "quantity": steps}],
        "sections": [
            {
                "id": "a",
                "title": "Build",
                "steps": [
                    plain(i, hardware=[{"item": "s", "quantity": 1}], **extra) for i in range(steps)
                ],
            }
        ],
    }


async def patch(env, operations, headers, **extra):
    return await env.client.patch(
        env.url(),
        content=json.dumps({"operations": operations, **extra}),
        headers={**env.h, **headers},
    )


async def part(env, kind: str, headers=None, **params):
    return await env.client.get(
        env.url(kind=f"guide/{kind}"), params=params, headers={**env.h, **(headers or {})}
    )


async def pages(env, kind: str, key: str, **params) -> list:
    out, cursor = [], {}
    while True:
        r = await part(env, kind, **params, **cursor)
        assert r.status_code == 200, r.text
        out += r.json()[key]
        if not (next_ := r.json()["next_cursor"]):
            return out
        cursor = {"cursor": next_}


def order(doc: dict) -> list[tuple[str, list[str]]]:
    return [(s["id"], [t["id"] for t in s["steps"]]) for s in doc["sections"]]


@contextlib.contextmanager
def statements():
    """``(statement, rows it returned)`` of everything the app runs."""
    seen: list[tuple[str, int]] = []

    def record(conn, cursor, statement, params, context, executemany):
        seen.append((statement, len(getattr(cursor, "_rows", ()))))

    engine = get_engine().sync_engine
    event.listen(engine, "after_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "after_cursor_execute", record)


@pytest.fixture(autouse=True)
def queued(monkeypatch) -> list:
    """Warning counts that were asked for."""
    from app.tasks import assembly_views as task

    calls: list = []
    monkeypatch.setattr(task.count_guide_warnings, "apply_async", lambda args: calls.append(args))
    return calls


async def test_reads_in_parts(env):
    await env.put(ASSEMBLY, kind="assembly")
    doc = guide()
    doc["sections"][0]["steps"] += [plain(1), plain(2)]
    full = (await env.put(doc)).json()

    r = await part(env, "outline")
    out = r.json()
    assert r.status_code == 200 and out["version"] == 1 and out["parts"] == full["parts"]
    first = out["sections"][0]["steps"][0]
    assert first["action_count"] == 1 and first["actions"] == ["go"] and first["version"] == 1
    assert first["components"] == {"frame": None, "knob": [1]} and "text" not in first
    tag = r.headers["ETag"]
    assert (await part(env, "outline", {"If-None-Match": tag})).status_code == 304
    # the count comes from the background job, never from the request
    assert out["warning_count"] is None

    steps = await pages(env, "steps", "steps", limit=1)
    assert [s["id"] for s in steps] == ["one", "s1", "s2"]
    assert steps[0] == {**full["sections"][0]["steps"][0], "section": "a", "version": 1}
    r = await part(env, "steps", ids="s2,one,nope")
    assert [s["id"] for s in r.json()["steps"]] == ["one", "s2"]
    assert (await part(env, "steps", {"If-None-Match": '"v1"'})).status_code == 304

    motion = await pages(env, "motion", "actions", limit=1)
    assert [(a["id"], a["step"]) for a in motion] == [("go", "one")] and "text" not in motion[0]

    cursor = (await part(env, "steps", limit=1)).json()["next_cursor"]
    assert (await patch(env, [{"op": "delete_step", "step": "s2"}], match(1))).status_code == 200
    r = await part(env, "steps", cursor=cursor)
    assert r.status_code == 409 and r.json()["code"] == "guide_changed"
    assert (await part(env, "steps", cursor="x")).status_code == 422
    r = await env.session.get(f"/api/revisions/{env.vid}/guide/steps", params={"cursor": cursor})
    assert r.status_code == 409 and r.json()["code"] == "guide_changed"
    for kind in ("outline", "motion", "warnings"):
        r = await env.session.get(f"/api/revisions/{env.vid}/guide/{kind}")
        assert r.status_code == 200, (kind, r.text)


async def test_warning_pages_and_count(env, queued):
    from app.tasks import assembly_views as task

    doc = long_guide(3, photos=[{"path": "photo.jpg"}])
    doc["items"] += [{"id": f"u{n}", "name": "n", "quantity": 1} for n in range(5)]
    await env.put(doc)
    found = await pages(env, "warnings", "warnings", limit=2)
    assert [w["code"] for w in found] == ["item_unused"] * 5
    assert found == (await env.get()).json()["warnings"]

    assert (await part(env, "outline")).json()["warning_count"] is None
    await part(env, "outline")
    assert queued == [[env.vid]]
    await asyncio.to_thread(task.count_guide_warnings, env.vid)
    assert (await part(env, "outline")).json()["warning_count"] == 5


async def test_each_operation(env):
    await env.put(ASSEMBLY, kind="assembly")
    r = await patch(env, ops(guide())["operations"], NEW)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1 and r.json()["warnings"] == []
    assert [s["id"] for s in r.json()["steps"]] == ["one"]
    head = {"op": "put_section", "section": {"id": "b", "title": "More"}, "position": 0}
    changes = [
        head,
        {"op": "put_step", "section": "b", "step": plain(1)},
        {"op": "put_step", "section": "b", "step": plain(2), "position": 0},
        {"op": "put_step", "section": "b", "step": plain(3), "position": 1},
        {"op": "put_step", "section": "b", "step": plain(1, title="New"), "position": 0},
        {"op": "move_step", "step": "one", "section": "b", "position": 2},
        {"op": "move_section", "section": "a", "position": 0},
        {"op": "replace_notes", "notes": [{"id": "n", "title": "Note"}]},
        {"op": "replace_tools", "tools": []},
    ]
    r = await patch(env, changes, match(1))
    assert r.status_code == 200, r.text
    out = (await env.get()).json()
    assert order(out) == [("a", []), ("b", ["s1", "s2", "one", "s3"])]
    assert out["notes"][0]["id"] == "n" and out["tools"] == []
    assert out["sections"][1]["steps"][0]["title"] == "New"
    r = await patch(
        env,
        [{"op": "delete_step", "step": "s2"}, {"op": "delete_section", "section": "a"}],
        match(2),
    )
    assert r.status_code == 200 and r.json()["removed"] == ["s2"], r.text
    assert order((await env.get()).json()) == [("b", ["s1", "one", "s3"])]

    # a stale version is told which steps changed since
    r = await patch(env, [{"op": "clear"}], match(2))
    assert r.status_code == 412 and r.json()["code"] == "version_mismatch"
    assert r.json()["version"] == 3 and r.json()["changed_steps"] == ["s2"]
    r = await env.session.patch(
        f"/api/revisions/{env.vid}/guide", json={"operations": [{"op": "clear"}]}, headers=match(1)
    )
    assert r.status_code == 412 and r.json()["changed_steps"] == ["one", "s1", "s2", "s3"]
    r = await patch(env, [{"op": "clear"}], match(3))
    assert r.status_code == 200 and (await env.get()).json()["sections"] == []


async def test_refused_operations_change_nothing(env):
    await env.put(ASSEMBLY, kind="assembly")
    doc = guide()
    doc["sections"][0]["steps"].append(plain(1, actions=[{"id": "two", "text": "t"}]))
    before = (await env.put(doc)).json()
    ok = {"op": "delete_step", "step": "s1"}
    bad = [
        ({"op": "replace_parts", "parts": []}, "invalid", "unknown part 'frame'"),
        ({"op": "replace_items", "items": []}, "invalid", "unknown item 's'"),
        (
            {"op": "put_step", "section": "a", "step": plain(9, actions=step()["actions"])},
            "invalid",
            "duplicate id 'go'",
        ),
        (
            {"op": "put_step", "section": "a", "step": plain(9, photos=[{"path": "no.jpg"}])},
            "unknown_ref",
            "no file 'no.jpg' in this version",
        ),
        ({"op": "move_step", "step": "no", "section": "a"}, "unknown_ref", "no step 'no'"),
        ({"op": "put_step", "section": "z", "step": plain(9)}, "unknown_ref", "no section 'z'"),
        (
            {
                "op": "replace_parts",
                "parts": [{"id": "p", "name": "p", "ref": {"path": "no.stl"}, "quantity": 1}],
            },
            "unknown_ref",
            "no file 'no.stl' in this version",
        ),
    ]
    for operation, code, message in bad:
        r = await patch(env, [ok, operation], match(1))
        assert r.status_code == 422 and r.json()["code"] == code, (message, r.text)
        assert message in r.json()["detail"], r.text
    assert (await env.get()).json() == before


async def test_a_foreign_model(env, make_user, login_as):
    await env.put(guide(sections=[]))
    other = await login_as(await make_user("member"))
    r = await other.patch(
        f"/api/revisions/{env.vid}/guide",
        json={"operations": [{"op": "clear"}]},
        headers=match(1),
    )
    assert r.status_code == 403


async def test_two_changes_cannot_slip_past_a_check(env):
    doc = guide(sections=[{"id": "a", "title": "t", "steps": [plain(1)]}])
    await env.put(doc)
    remove = [{"op": "replace_parts", "parts": []}]
    uses = [{"part": "frame", "quantity": 1}]
    use = [{"op": "put_step", "section": "a", "step": plain(1, parts=uses)}]
    codes = await asyncio.gather(patch(env, remove, match(1)), patch(env, use, match(1)))
    assert sorted(r.status_code for r in codes) == [200, 412], [r.text for r in codes]


async def test_one_step_costs_the_same_in_a_long_guide(env):
    async def cost(n: int, headers) -> tuple[int, int, list[str]]:
        assert (await env.put(long_guide(n), headers)).status_code == 200
        change = {"op": "put_step", "section": "a", "step": plain(3, text="new")}
        with statements() as seen:
            r = await patch(env, [change], match(int(headers.get("If-Match", '"v0"')[2:-1]) + 1))
        assert r.status_code == 200, r.text
        return len(seen), sum(rows for _, rows in seen), [s for s, _ in seen]

    short = await cost(10, NEW)
    long = await cost(2000, match(2))
    assert short[:2] == long[:2], (short[:2], long[:2])
    # nothing reads or writes another step's content
    for statement in long[2]:
        if "guide_steps" in statement and "content" in statement:
            assert "step_id" in statement, statement


async def test_reads_run_a_fixed_number_of_queries(env):
    async def cost(n: int, headers) -> list[int]:
        assert (await env.put(long_guide(n), headers)).status_code == 200
        out = []
        for kind in ("guide", "guide/outline", "guide/steps", "guide/motion", "guide/warnings"):
            with statements() as seen:
                assert (await env.client.get(env.url(kind=kind), headers=env.h)).status_code == 200
            out.append(len(seen))
        return out

    # motion reads fifty steps at a time
    assert await cost(5, NEW) == await cost(40, match(1))


async def test_over_1_mib_and_over_16_mib(env):
    text = "x" * 8000
    doc = long_guide(200, text=text)
    r = await env.put(doc)
    assert r.status_code == 200, r.text
    out = (await env.get()).json()
    assert [s["text"] for s in out["sections"][0]["steps"]] == [text] * 200
    assert len((await env.get()).content) > 1024 * 1024
    r = await env.put(long_guide(2100, text=text), match(1))
    assert r.status_code == 422 and "16 MiB" in r.text, r.text[:300]
    # parts that fit a request each cannot add up past the ceiling either
    big = [
        {"op": "put_step", "section": "a", "step": plain(i, text=text)} for i in range(300, 2200)
    ]
    r = await patch(env, big, match(1))
    assert r.status_code == 422 and "guide is larger than 16 MiB" in r.text, r.text[:300]


async def test_mcp_answers_stay_small(app, env):
    await env.put(long_guide(600, text="y" * 200))
    async with connect(app, env.h) as client:

        async def ask(**args) -> dict:
            result = await client.call_tool("get_assembly_guide", {"version_id": env.vid, **args})
            text = result.content[0].text
            assert not result.is_error and len(text) <= 50_000, (len(text), text[:300])
            assert result.structured_content is None and "null" not in text
            return json.loads(text)

        first = await ask()
        assert first["steps"] == 600 and "note" in first
        seen, out = [], first
        while True:
            seen += [
                s["id"] for section in out.get("sections", []) for s in section.get("steps", [])
            ]
            if "next_cursor" not in out:
                break
            out = await ask(outline=True, cursor=out["next_cursor"])
        assert seen == [f"s{i}" for i in range(600)]
        out = await ask(step_ids=["s5", "nope"])
        assert [s["id"] for s in out["steps"]] == ["s5"] and out["unknown"] == ["nope"]
        ids, args = [], {"limit": 200}
        while True:
            out = await ask(**args)
            ids += [s["id"] for s in out["steps"]]
            if "next_cursor" not in out:
                break
            args = {"cursor": out["next_cursor"], "limit": 200}
        assert ids == seen

        # one step that is too long on its own comes in slices of its actions
        actions = [{"id": f"x{i}", "text": "z" * 900} for i in range(120)]
        change = {"op": "put_step", "section": "a", "step": plain(0, actions=actions)}
        saved, error = await call(
            client,
            "update_assembly_guide",
            version_id=env.vid,
            changes={"operations": [change]},
            expected_version=1,
        )
        assert error is None and saved["steps"] == ["s0"], error
        got, args = [], {"step_ids": ["s0"]}
        while True:
            out = await ask(**args)
            got += [a["id"] for s in out["steps"] if s["id"] == "s0" for a in s["actions"]]
            if len(got) == 120:
                break
            args = {"cursor": out["next_cursor"], "limit": 1}
        assert got == [a["id"] for a in actions]
        assert [w["code"] for w in (await ask(warnings=True))["warnings"]] == ["item_count"]


async def test_hardware_in_one_call(app, env):
    r = await env.session.post(
        "/api/settings/api-keys", json={"label": "i", "scopes": ["library", "inventory"]}
    )
    key = {"X-API-Key": r.json()["key"]}
    async with connect(app, key) as client:
        items = [
            {"spec": {"category": "screw", "head": "socket", "thread": "M3", "length": n}}
            for n in (8, 8, 10)
        ]
        items.append({"spec": {"category": "screw"}})
        added, error = await call(client, "add_hardware", hardware_list={"items": items})
        assert error is None, error
        status = [r["status"] for r in added["results"]]
        assert status == ["added", "exists", "added", "invalid"]
        found, _ = await call(client, "find_hardware", q=["m3 8", "m3"])
        assert [r["total"] for r in found["results"]] == [1, 2]
        assert set(found["results"][0]["items"][0]) == {"id", "name"}
    r = await env.session.post("/api/hardware", json={"items": items[:3]})
    assert [x["status"] for x in r.json()["results"]] == ["exists"] * 3


async def test_guide_route_is_compressed(env):
    await env.put(long_guide(50))
    r = await env.client.get(env.url(), headers={**env.h, "Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and r.json()["version"] == 1
