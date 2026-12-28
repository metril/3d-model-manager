"""Assembly guides: write checks, warnings, preconditions, file and version
changes, CSV and MCP."""

from __future__ import annotations

import json

import pytest
import redis as redis_lib

from app.config import get_settings
from app.models import Model
from app.tasks import base as tasks_base
from app.tasks.importing import _store_redownload_as_new_revision
from tests.assembly_helpers import (
    BASE,
    NEW,
    component,
    file_id,
    make_model,
    match,
    mint,
    set_parts,
    upload,
)
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture(autouse=True)
def rds(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.flushdb()
    yield c
    c.close()


class Env:
    def __init__(self, client, db, h, mid, vid, blob, session):
        self.client, self.db, self.h, self.session = client, db, h, session
        self.mid, self.vid, self.blob = mid, vid, blob

    def url(self, vid=None, kind="guide"):
        return f"{BASE}/versions/{self.vid if vid is None else vid}/{kind}"

    async def put(self, doc, headers=NEW, vid=None, kind="guide"):
        return await self.client.put(
            self.url(vid, kind), content=json.dumps(doc), headers={**self.h, **headers}
        )

    async def get(self, vid=None):
        return await self.client.get(self.url(vid), headers=self.h)

    async def codes(self, vid=None) -> list[str]:
        r = await self.get(vid)
        assert r.status_code == 200, r.text
        return sorted(w["code"] for w in r.json()["warnings"])


@pytest.fixture
async def env(client, db_session, make_user, login_as):
    user = await make_user("member")
    session = await login_as(user)
    h = await mint(session)
    mid, vid = await make_model(client, h)
    blob = (await upload(client, h, vid, "out.3mf"))["blob_hash"]
    await upload(client, h, vid, "knob.stl")
    await upload(client, h, vid, "photo.jpg")
    await set_parts(db_session, blob, "frame", "lid")
    return Env(client, db_session, h, mid, vid, blob, session)


ASSEMBLY = {
    "components": [
        component("frame", "out.3mf", "frame"),
        component("knob", "knob.stl", placements=[{}, {"position": [1, 0, 0]}]),
    ]
}


def guide(**extra) -> dict:
    return {
        "parts": [
            {"id": "frame", "name": "Frame", "ref": _ref("out.3mf", "frame"), "quantity": 1},
            {"id": "knob", "name": "Knob", "ref": _ref("knob.stl"), "quantity": 2},
        ],
        "items": [{"id": "s", "name": "Screw", "quantity": 4, "unit_cost": 0.05}],
        "tools": [{"id": "hex", "name": "Hex key"}],
        "sections": [{"id": "a", "title": "Build", "steps": [step()]}],
        **extra,
    }


def _ref(path, part=None) -> dict:
    return {"path": path, "part": part}


def step(**extra) -> dict:
    return {
        "id": "one",
        "title": "Screw it",
        "photos": [{"path": "photo.jpg"}],
        "hardware": [{"item": "s", "quantity": 4}],
        "parts": [{"part": "frame", "quantity": 1}],
        "actions": [
            {
                "id": "go",
                "text": "Fit",
                "adds": [{"component": "frame"}],
                "moves": [{"component": "knob", "placements": [1], "path": [[0, 0, 9], [0, 0, 0]]}],
                "camera": {"direction": [2, 0, 0]},
            }
        ],
        **extra,
    }


def ops(doc: dict) -> dict:
    """A whole document as the operations that write it."""
    out = [
        {"op": f"replace_{k}", k: doc[k]} for k in ("notes", "parts", "items", "tools") if k in doc
    ]
    for section in doc.get("sections", []):
        head = {"id": section["id"], "title": section["title"]}
        out.append({"op": "put_section", "section": head})
        out += [{"op": "put_step", "section": head["id"], "step": x} for x in section["steps"]]
    return {"operations": out}


def sections(*steps) -> list[dict]:
    return [{"id": "a", "title": "Build", "steps": list(steps)}]


async def test_round_trip_and_preconditions(env):
    r = await env.get()
    assert r.status_code == 404 and r.json()["code"] == "no_guide"
    assert (await env.session.get(f"/api/revisions/{env.vid}/guide")).status_code == 404
    assert (await env.put(ASSEMBLY, kind="assembly")).status_code == 200
    r = await env.put(guide(), {})
    assert r.status_code == 428
    r = await env.put(guide())
    assert r.status_code == 200, r.text
    out = r.json()
    assert r.headers["ETag"] == '"v1"' and out["version"] == 1 and out["can_edit"] is True
    assert out["warnings"] == [] and "seen" not in r.text
    assert [p["status"] for p in out["parts"]] == ["ok", "ok"] and out["parts"][0]["file_id"]
    camera = out["sections"][0]["steps"][0]["actions"][0]["camera"]
    assert camera["direction"] == [1, 0, 0]
    assert (await env.get()).json() == out
    session = await env.session.get(f"/api/revisions/{env.vid}/guide")
    assert session.json() == out | {"open_comments": 0} and session.headers["ETag"] == '"v1"'
    for headers in (NEW, match(2)):
        r = await env.put(guide(), headers)
        assert r.status_code == 412 and r.json()["code"] == "version_mismatch"
    r = await env.session.put(f"/api/revisions/{env.vid}/guide", json={}, headers=match(1))
    assert r.status_code == 200 and r.json()["version"] == 2, r.text
    r = await env.session.get(f"/api/revisions/{env.vid}/guide")
    assert r.status_code == 404 and r.headers["ETag"] == '"v2"'
    assert (await env.get()).status_code == 200


def _move(path) -> dict:
    return {"actions": [{"id": "x", "text": "t", "moves": [{"component": "knob", "path": path}]}]}


_NOTE = {"id": "n", "title": "n"}
_ITEM = {"id": "s", "name": "x", "quantity": 1}

BAD = [
    ({"nope": 1}, "invalid", "/nope"),
    ({"notes": [_NOTE, _NOTE]}, "invalid", "/notes/1/id"),
    (guide(sections=sections(step(), step(id="two"))), "invalid", "/sections/0/steps/1/actions"),
    (guide(sections=sections(step(), step(actions=[]))), "invalid", "/sections/0/steps/1/id"),
    (guide(sections=sections(step(hardware=[{"item": "z", "quantity": 1}]))), "invalid", "item"),
    (guide(sections=sections(step(parts=[{"part": "z", "quantity": 1}]))), "invalid", "part"),
    ({"items": [{"id": "s", "quantity": 1}]}, "invalid", "/items/0"),
    ({"items": [{**_ITEM, "quantity": 0}]}, "invalid", "/items/0/quantity"),
    ({"items": [{**_ITEM, "url": "http://x.test"}]}, "invalid", "/items/0/url"),
    ({"sections": sections(step(**_move([[0, 0, 0]])))}, "invalid", "path"),
    ({"items": [{**_ITEM, "hardware_id": 999}]}, "unknown_ref", "/items/0/hardware_id"),
    (
        {"parts": [{"id": "p", "name": "p", "ref": _ref("no.stl"), "quantity": 1}]},
        "unknown_ref",
        "/parts/0/ref/path",
    ),
    (
        {
            "sections": sections(
                {**step(actions=[]), "hardware": [], "parts": [], "photos": [{"path": "no.jpg"}]}
            )
        },
        "unknown_ref",
        "photos",
    ),
    (
        guide(
            sections=sections(
                step(actions=[{"id": "x", "text": "t", "adds": [{"component": "ghost"}]}])
            )
        ),
        "unknown_ref",
        "component",
    ),
    (
        guide(
            sections=sections(
                step(
                    actions=[
                        {"id": "x", "text": "t", "adds": [{"component": "knob", "placements": [2]}]}
                    ]
                )
            )
        ),
        "unknown_ref",
        "placements",
    ),
]


async def test_write_checks(env):
    await env.put(ASSEMBLY, kind="assembly")
    for i, (doc, code, loc) in enumerate(BAD):
        r = await env.put(doc)
        assert r.status_code == 422 and r.json()["code"] == code, (i, r.text)
        assert any(loc in e["loc"] for e in r.json()["errors"]), (i, r.text)


async def test_every_warning(env):
    await env.put(ASSEMBLY, kind="assembly")
    doc = guide()
    doc["parts"][1]["quantity"] = 3
    doc["parts"].append({"id": "lid", "name": "Lid", "ref": _ref("out.3mf", "lid"), "quantity": 1})
    doc["items"].append({"id": "t", "name": "Tape", "quantity": 1})
    doc["sections"][0]["steps"][0]["hardware"][0]["quantity"] = 3
    r = await env.put(doc)
    assert r.status_code == 200, r.text
    found = {(w["code"], w["where"]["part"] or w["where"]["item"]) for w in r.json()["warnings"]}
    assert found == {
        ("part_count", "knob"),
        ("part_unused", "lid"),
        ("item_unused", "t"),
        ("item_count", "s"),
    }
    # the assembly loses the knob, and the files change or go
    assert (
        await env.put(
            {"components": [ASSEMBLY["components"][0], component("x", "out.3mf")]},
            match(1),
            kind="assembly",
        )
    ).status_code == 200
    codes = await env.codes()
    assert "component_missing" in codes and "component_unused" in codes
    for path in ("knob.stl", "photo.jpg"):
        r = await env.session.delete(f"/api/files/{await file_id(env.db, env.vid, path)}")
        assert r.status_code == 204, r.text
    r = await env.session.put(
        "/api/uploads",
        params={
            "model_id": env.mid,
            "revision_id": env.vid,
            "rel_path": "out.3mf",
            "replace": True,
        },
        content=b"changed",
    )
    assert r.status_code == 201, r.text
    await set_parts(env.db, r.json()["blob_hash"], {**_part("frame"), "fingerprint": "new"}, "lid")
    codes = await env.codes()
    assert {"file_missing", "file_changed", "photo_missing"} <= set(codes)
    # stored references are tolerated, and a change can be accepted
    r = await env.put(doc, match(1))
    assert r.status_code == 200, r.text
    r = await env.put({**doc, "accept_changed": True}, match(2))
    assert "file_changed" not in [w["code"] for w in r.json()["warnings"]]


def _part(key):
    from tests.assembly_helpers import part

    return part(key)


async def test_no_steps_no_assembly_no_noise(env):
    r = await env.put({**guide(), "sections": []})
    assert r.status_code == 200 and r.json()["warnings"] == []


async def test_copy_rename_and_redownload(env):
    await env.put(ASSEMBLY, kind="assembly")
    await env.put(guide())
    r = await env.client.post(
        f"{BASE}/models/{env.mid}/versions", json={"base_version_id": env.vid}, headers=env.h
    )
    v2, old = r.json()["id"], env.vid
    assert (await env.get(v2)).json()["version"] == 1
    assert (await env.get(old)).json()["can_edit"] is False
    for path, to in (("out.3mf", "p/body.3mf"), ("photo.jpg", "p/shot.jpg")):
        r = await env.session.patch(
            f"/api/files/{await file_id(env.db, v2, path)}", json={"rel_path": to}
        )
        assert r.status_code == 202, r.text
    out = (await env.get(v2)).json()
    assert out["version"] == 3
    assert out["parts"][0]["ref"]["path"] == "p/body.3mf" and out["parts"][0]["status"] == "ok"
    assert out["sections"][0]["steps"][0]["photos"][0]["path"] == "p/shot.jpg"
    assert (await env.get(old)).json()["parts"][0]["ref"]["path"] == "out.3mf"

    def run() -> None:
        with tasks_base.sync_session() as s:
            model = s.get(Model, env.mid)
            _store_redownload_as_new_revision(s, get_settings(), model, [], [], None, [])

    import asyncio

    await asyncio.to_thread(run)
    model = await env.db.get(Model, env.mid, populate_existing=True)
    out = (await env.get(model.current_revision_id)).json()
    assert out["version"] == 1 and out["parts"][0]["status"] == "missing"


async def test_csv_is_formula_safe(env):
    doc = {
        "parts": [{"id": "p", "name": "=cmd()", "ref": _ref("knob.stl"), "quantity": 2}],
        "items": [{"id": "s", "name": "+x", "quantity": 3, "unit_cost": 0.05, "notes": "@y"}],
        "tools": [{"id": "t", "name": "-z"}],
    }
    assert (await env.put(doc)).status_code == 200
    for r in (
        await env.client.get(env.url(kind="guide/parts.csv"), headers=env.h),
        await env.session.get(f"/api/revisions/{env.vid}/guide/parts.csv"),
    ):
        assert r.status_code == 200, r.text
        assert r.content.startswith(b"\xef\xbb\xbftype,name,quantity")
        rows = r.content.decode("utf-8-sig").splitlines()[1:]
        assert rows[0].startswith("printed,'=cmd(),2")
        assert rows[1].startswith("bought,'+x,3,") and "0.05,0.15,,'@y" in rows[1]
        assert rows[2].startswith("tool,'-z")


async def test_access(env, make_user, login_as):
    await env.put(guide(sections=[]))
    admin = await login_as(await make_user("admin"))
    other = await mint(admin)
    assert (await env.client.get(env.url(), headers=other)).status_code == 200
    r = await env.client.put(env.url(), json={}, headers={**other, **match(1)})
    assert r.status_code == 403 and r.json()["code"] == "not_owner"
    r = await admin.put(f"/api/revisions/{env.vid}/guide", json={}, headers=match(1))
    assert r.status_code == 200
    assert (await env.client.get(env.url())).status_code == 401


async def test_mcp(app, env):  # noqa: F811
    await env.put(ASSEMBLY, kind="assembly")
    async with connect(app, env.h) as client:
        _, error = await call(client, "get_assembly_guide", version_id=env.vid)
        assert error["code"] == "no_guide"
        saved, error = await call(
            client,
            "update_assembly_guide",
            version_id=env.vid,
            changes=ops(guide()),
            expected_version=0,
        )
        assert error is None and saved == {"version": 1, "steps": ["one"]}, error
        got, _ = await call(client, "get_assembly_guide", version_id=env.vid)
        assert got["version"] == 1 and got["sections"][0]["steps"][0]["id"] == "one"
        found, error = await call(client, "find_hardware", q="m3 8")
        assert error is None and found["total"] == 0
        assert "update_assembly_guide" in client.instructions


async def test_a_new_hardware_id_drops_the_name_read_back(env):
    items = [
        {"spec": {"category": "screw", "head": "socket", "thread": "M3", "length": n}}
        for n in (8, 10)
    ]
    r = await env.session.post("/api/hardware", json={"items": items})
    eight, ten = (x["item"]["id"] for x in r.json()["results"])
    item = {"id": "s", "hardware_id": eight, "quantity": 1}
    r = await env.put({"items": [item]})
    name = r.json()["items"][0]["name"]
    r = await env.put({"items": [{**item, "name": name, "hardware_id": ten}]}, match(1))
    assert r.json()["items"][0]["name"] == "Screw, socket head, M3 x 10", r.text


async def test_quantities_are_not_rounded(env):
    uses = [{"item": "a", "quantity": 0.1}, {"item": "a", "quantity": 0.2}]
    doc = {
        "items": [
            {"id": "a", "name": "a", "quantity": 1234.567},
            {"id": "b", "name": "b", "quantity": 0.3, "unit_cost": 0.00001},
        ],
        "sections": sections(
            {"id": "one", "title": "t", "hardware": uses + [{"item": "b", "quantity": 0.3}]}
        ),
    }
    r = await env.put(doc)
    assert [w["message"] for w in r.json()["warnings"]] == [
        "'a': 1234.567 listed, steps use 0.3"
    ], r.text
    r = await env.client.get(env.url(kind="guide/parts.csv"), headers=env.h)
    assert "bought,a,1234.567," in r.text and "0.00001,0.000003" in r.text


async def test_warnings_are_deduplicated_and_capped(env):
    await env.put(ASSEMBLY, kind="assembly")
    named = [{"component": "knob"}]
    action = {
        "id": "x",
        "text": "t",
        "adds": named,
        "moves": [{"component": "knob", "path": [[0, 0, 1], [0, 0, 0]]}],
    }
    doc = {
        "items": [{"id": f"i{n}", "name": "n", "quantity": 1} for n in range(250)],
        "sections": sections({"id": "one", "title": "t", "actions": [action]}),
    }
    assert (await env.put(doc)).status_code == 200
    await env.put({"components": [ASSEMBLY["components"][0]]}, match(1), kind="assembly")
    warnings = (await env.get()).json()["warnings"]
    assert len(warnings) == 200 and warnings[-1]["code"] == "more"
    assert [w["code"] for w in warnings].count("component_missing") == 1
    # 1 missing, 250 unused items, 1 unused component; 199 are shown
    assert warnings[-1]["message"] == "53 more warnings are not shown"
