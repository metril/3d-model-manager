"""3D hardware: places in a guide, their checks and index, the holes route and
tool, and the pictures."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
import trimesh
from sqlalchemy import select

from app.config import get_settings
from app.models import GuideUse, Model, PartHoles
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import convert
from app.services import derivatives
from app.tasks import assembly_views as task
from tests.assembly_helpers import BASE, component, match, upload
from tests.test_assembly_views import _set_glb
from tests.test_guides import ASSEMBLY, env, rds, sections, step  # noqa: F401  (fixtures)
from tests.test_holes import THROUGH, turned
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
async def screw(env) -> int:
    spec = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}
    r = await env.session.post("/api/hardware", json={"items": [{"spec": spec}]})
    assert r.status_code == 200, r.text
    assert (await env.put(ASSEMBLY, kind="assembly")).status_code == 200
    return r.json()["results"][0]["item"]["id"]


def place(pid="p", count=2, **extra) -> dict:
    at = [[5 * i, 0, 4] for i in range(count)]
    return {"id": pid, "item": "s", "at": at, "axis": [0, 0, 2], **extra}


def action(aid="go", places=(), moves=()) -> dict:
    return {"id": aid, "text": "Fit", "places": list(places), "moves": list(moves)}


def document(screw: int, *actions, quantity=2, **extra) -> dict:
    one = step(actions=list(actions), hardware=[{"item": "s", "quantity": quantity}], photos=[])
    return {
        "items": [{"id": "s", "hardware_id": screw, "quantity": quantity}],
        "parts": [
            {"id": "frame", "name": "F", "ref": {"path": "out.3mf", "part": "frame"}, "quantity": 1}
        ],  # fmt: skip
        "sections": sections({**one, **extra}),
    }


def move(pid="p", placements=None) -> dict:
    return {"component": pid, "placements": placements, "path": [[0, 0, 0], [0, 0, 20]]}


async def _uses(env) -> set[tuple]:
    stmt = select(GuideUse.kind, GuideUse.ref, GuideUse.quantity).where(
        GuideUse.revision_id == env.vid, GuideUse.kind.in_(("place", "placed"))
    )
    return {(k, r, None if q is None else float(q)) for k, r, q in await env.db.execute(stmt)}


async def test_places_are_stored_indexed_and_warned(env, screw):
    doc = document(screw, action(places=[place()]), action("later", moves=[move(placements=[1])]))
    r = await env.put(doc)
    assert r.status_code == 200, r.text
    assert not [w for w in r.json()["warnings"] if w["code"].startswith("place")]
    stored = r.json()["sections"][0]["steps"][0]["actions"][0]["places"][0]
    assert stored["axis"] == [0, 0, 1]
    assert await _uses(env) == {("place", "p", 2.0), ("placed", "s", 2.0)}
    base = f"{BASE}/versions/{env.vid}/guide"
    motion = (await env.client.get(f"{base}/motion", headers=env.h)).json()
    assert [len(a["places"]) for a in motion["actions"]] == [1, 0]
    outline = (await env.client.get(f"{base}/outline", headers=env.h)).json()
    assert outline["sections"][0]["steps"][0]["placed"] == [{"item": "s", "count": 2}]
    assert outline["items"][0]["hardware"]["shape"]["length"] == 11

    doc["sections"][0]["steps"][0]["hardware"][0]["quantity"] = 3
    r = await env.put(doc, match(1))
    assert [w["code"] for w in r.json()["warnings"] if w["code"].startswith("place")] == [
        "place_count"
    ], r.text

    shifted = component("frame", "out.3mf", "frame", placements=[{"position": [1, 0, 0]}])
    moved = {"components": [shifted, ASSEMBLY["components"][1]]}
    assert (await env.put(moved, match(1), kind="assembly")).status_code == 200
    assert "places_moved" in await env.codes()
    assert (await env.put({**doc, "accept_changed": True}, match(2))).status_code == 200
    assert "places_moved" not in await env.codes()


@pytest.mark.parametrize(
    ("actions", "code"),
    [
        ([action(places=[{**place(), "item": "free"}])], "place_needs_hardware"),
        ([action(places=[{**place(), "axis": [0, 0, 0]}])], "bad_axis"),
        ([action(places=[place("knob")])], "place_id_taken"),
        ([action(places=[place()]), action("b", places=[place()])], "place_id_taken"),
        ([action(moves=[move()]), action("b", places=[place()])], "place_not_yet"),
        ([action(places=[place()], moves=[move()])], "place_not_yet"),
    ],
)
async def test_refused_places(env, screw, actions, code):
    doc = document(screw, *actions)
    doc["items"].append({"id": "free", "name": "Glue", "quantity": 1})
    r = await env.put(doc)
    assert r.status_code == 422 and r.json()["code"] == code, r.text


async def test_patch_checks_order_and_use(env, screw):
    doc = document(screw, action(places=[place()]))
    second = {"id": "two", "title": "Turn", "actions": [action("later", moves=[move()])]}
    doc["sections"][0]["steps"].append(second)
    assert (await env.put(doc)).status_code == 200

    async def patch(version, *operations):
        return await env.client.patch(
            f"{BASE}/versions/{env.vid}/guide",
            content=json.dumps({"operations": list(operations)}),
            headers={**env.h, **match(version)},
        )

    r = await patch(1, {"op": "move_step", "step": "two", "section": "a", "position": 0})
    assert r.status_code == 422 and r.json()["code"] == "place_not_yet", r.text
    bare = {**doc["sections"][0]["steps"][0], "actions": [action()]}
    r = await patch(1, {"op": "put_step", "section": "a", "step": bare})
    assert r.status_code == 422 and r.json()["code"] == "place_in_use", r.text
    r = await patch(
        1, {"op": "delete_step", "step": "two"}, {"op": "put_step", "section": "a", "step": bare}
    )
    assert r.status_code == 200, r.text
    assert await _uses(env) == set()


def _publish_plate(blob: str) -> None:
    mesh = turned(THROUGH)
    mesh.apply_transform(convert._Z_UP_TO_Y_UP)
    path = derivatives.derivative_path(get_settings(), blob, DerivativeKind.GLB)
    derivatives.publish_bytes(mesh.export(file_type="glb"), path)


@pytest.fixture
async def plate(env, monkeypatch) -> list:
    """A part with one through hole, placed twice; the queue is recorded."""
    calls: list = []
    monkeypatch.setattr(task.find_part_holes, "apply_async", lambda args, **_: calls.append(args))
    blob = (await upload(env.client, env.h, env.vid, "plate.stl"))["blob_hash"]
    await _set_glb(env.db, blob, DerivativeStatus.OK)
    _publish_plate(blob)
    turned_ = {"position": [100, 0, 0], "rotation": [0.7071068, 0, 0, 0.7071068]}
    parts = {"components": [component("plate", "plate.stl", placements=[{}, turned_])]}
    assert (await env.put(parts, kind="assembly")).status_code == 200
    return calls


async def _holes(env, **params):
    return await env.client.get(
        f"{BASE}/versions/{env.vid}/assembly/holes", params=params, headers=env.h
    )


async def test_holes_are_searched_once_and_placed(env, plate, app):
    r = await _holes(env)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "holes": [],
        "pending": ["plate"],
        "failed": [],
        "incomplete": [],
        "next_cursor": None,
    }
    await _holes(env)
    assert len(plate) == 1  # queued once
    task.find_part_holes(*plate[0])
    found = (await _holes(env)).json()
    assert found["pending"] == [] and len(found["holes"]) == 4
    second = [h for h in found["holes"] if h["placement"] == 1]
    # a quarter turn about x takes z to -y
    assert sorted(h["axis"] for h in second) == [[0, -1, 0], [0, 1, 0]]
    assert sorted(h["at"] for h in second) == [[100, -4, 0], [100, 0, 0]]

    page = (await _holes(env, limit=3)).json()
    rest = (await _holes(env, limit=3, cursor=page["next_cursor"])).json()
    assert page["holes"] + rest["holes"] == found["holes"] and rest["next_cursor"] is None
    assert (await _holes(env, min_d=4)).json()["holes"] == []
    assert (await _holes(env, component="nope")).status_code == 422
    assert (await _holes(env, cursor="9.0.0.0")).status_code == 409
    session = await env.session.get(f"/api/revisions/{env.vid}/assembly/holes")
    assert session.json() == found

    async with connect(app, env.h) as client:
        out, error = await call(client, "get_assembly_holes", version_id=env.vid)
    assert error is None and len(out["holes"]) == 4

    # a part's holes are only reached through a version the caller can read
    model = await env.db.get(Model, env.mid)
    model.deleted_at = datetime.now(UTC)
    await env.db.commit()
    assert (await _holes(env)).status_code == 404


async def test_a_search_that_stops_early_says_so(env, plate, monkeypatch):
    await _holes(env)
    monkeypatch.setattr(task.holes, "MAX_HOLES", 1)
    task.find_part_holes(*plate[0])
    found = (await _holes(env)).json()
    assert found["incomplete"] == ["plate"] and len(found["holes"]) == 2, found  # both placements


async def test_an_action_has_as_many_places_as_fit(env, screw):
    places = [place(f"p{i}", count=1) for i in range(150)]
    r = await env.put(document(screw, action(places=places), quantity=150))
    assert r.status_code == 200, r.text


async def test_a_part_that_cannot_be_searched_is_failed(env, plate, monkeypatch):
    await _holes(env)

    def broken(*_):
        raise ValueError("bad mesh")

    monkeypatch.setattr(task.holes, "find_in", broken)
    task.find_part_holes(*plate[0])
    assert (await _holes(env)).json()["failed"] == ["plate"]
    assert await env.db.scalar(select(PartHoles.holes)) is None


@pytest.fixture
def scenes(monkeypatch) -> tuple[list, list]:
    queued: list = []
    drawn: list = []
    for job in (task.render_step, task.render_step_hw):
        monkeypatch.setattr(
            job, "apply_async", lambda args, job=job, **_: queued.append((job, args))
        )

    def draw(glb, out, size=1024, camera=None, pose=None, transparent=False):
        drawn.append(trimesh.load_scene(glb))
        from PIL import Image

        Image.new("RGBA", (64, 64)).save(out)

    monkeypatch.setattr(task, "render_glb_png", draw)
    return queued, drawn


async def test_pictures_draw_the_pieces(env, screw, scenes):
    queued, drawn = scenes
    blob = (await upload(env.client, env.h, env.vid, "plate.stl"))["blob_hash"]
    await _set_glb(env.db, blob, DerivativeStatus.OK)
    _publish_plate(blob)
    parts = {"components": [component("plate", "plate.stl")]}
    assert (await env.put(parts, match(1), kind="assembly")).status_code == 200
    doc = document(screw, action(places=[place(count=3)]), action("after"))
    del doc["parts"], doc["sections"][0]["steps"][0]["parts"]
    assert (await env.put(doc)).status_code == 200

    url = f"{BASE}/versions/{env.vid}/guide/actions/go/image"
    for end in (False, True):
        r = await env.client.get(url, params={"end": end}, headers=env.h)
        assert r.status_code == 202, r.text
    for job, args in queued:
        assert job is task.render_step_hw
        job(*json.loads(json.dumps(args)))
    for scene in drawn:
        assert len(scene.graph.nodes_geometry) == 4 and len(scene.geometry) == 2
    seats = []
    for scene in drawn:
        low = []
        for node in scene.graph.nodes_geometry:
            matrix, name = scene.graph[node]
            points = trimesh.transformations.transform_points(
                scene.geometry[name].vertices, convert._Y_UP_TO_Z_UP @ matrix
            )
            low.append(np.ptp(points[:, 2]).round() == 11 and round(float(points[:, 2].min())))
        seats.append(sorted(v for v in low if v))  # not the plate
    # 16.5 mm (1.5 x the length) out along the axis before, seated after: the tip 8 under 4
    assert seats == [[12, 12, 12], [-4, -4, -4]]
    r = await env.client.get(url, params={"end": True}, headers=env.h)
    assert r.status_code == 200
