"""Guide step pictures: what is visible, the camera, the cache key, the routes'
states, cleanup and the MCP tool. The renderer and the queue are stubbed."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import base64
import io
import json

import numpy as np
import pytest
from PIL import Image

from app.config import get_settings
from app.models.enums import DerivativeStatus
from app.pipeline import step_picture
from app.services import assemblies, assembly_views, step_views
from app.tasks import assembly_views as task
from tests.assembly_helpers import BASE, NEW, component, match, mint, set_parts
from tests.test_assembly_views import (  # noqa: F401  (fixtures)
    TURNED,
    _set_glb,
    env,
    queued,
    rds,
)
from tests.test_mcp import app, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
def drawn(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def draw(_glb, out, size=1024, camera=None, pose=None, transparent=False):
        calls.append({"camera": camera, "pose": pose})
        Image.new("RGBA" if transparent else "RGB", (64, 64)).save(out)

    monkeypatch.setattr(task, "render_glb_png", draw)
    return calls


def _action(aid, adds=(), moves=(), camera=None) -> dict:
    return {
        "id": aid,
        "adds": [{"component": c, "placements": p} for c, p in adds],
        "moves": [{"component": c, "placements": p, "path": path} for c, p, path in moves],
        "camera": camera,
    }


def test_visibility_repeated_moves_and_subsets():
    components = [
        {"id": "base", "placements": [{}]},
        {"id": "screw", "placements": [{}, {}, {}]},
        {"id": "bar", "placements": [{}]},
    ]
    actions = [
        _action("set", moves=[("bar", None, [[0, 0, 50], [0, 0, 5.5]])]),
        _action("push", moves=[("bar", None, [[0, 0, 5.5], [0, 0, 0]])]),
        _action("screws", adds=[("screw", [1]), ("gone", None), ("screw", [9])]),
        _action("again", adds=[("bar", None)]),
    ]
    index = step_views.build_index(actions, components)
    out = [index.state(i) for i in range(len(actions))]
    fitted = {("base", 0), ("screw", 0), ("screw", 2)}  # no action names them

    before, after = out[0]
    assert set(before) == fitted | {("bar", 0)}
    assert before["bar", 0].offset == (0, 0, 50) and before["bar", 0].new
    assert before["bar", 0].arrow == [[0, 0, 0], [0, 0, -44.5]]
    assert after["bar", 0].offset == (0, 0, 5.5) and after["bar", 0].arrow is None
    assert not before["base", 0].new

    before, after = out[1]
    assert before["bar", 0].offset == (0, 0, 5.5) and after["bar", 0].offset == (0, 0, 0)

    before, _ = out[2]
    assert set(before) == fitted | {("bar", 0), ("screw", 1)}
    assert before["screw", 1].new and before["screw", 1].arrow is None
    assert not before["bar", 0].new

    before, _ = out[3]
    assert before["bar", 0].new and before["bar", 0].offset == (0, 0, 0)


@pytest.mark.parametrize("direction", [(0.55, 0.55, 0.63), (0, 1, 0), (0, 0, 1)])
def test_camera_frames_everything(direction):
    points = [[-50, 0, 0], [50, 30, 20], [0, 90, -10]]
    pose = step_picture.fit(points, direction)
    pixels = step_picture.project(points, pose, 1000)
    assert all(0 <= v <= 1000 for p in pixels for v in p)
    assert max(abs(v - 500) for p in pixels for v in p) > 400  # not a speck
    assert step_picture.project([pose.focal_point], pose, 1000)[0] == pytest.approx((500, 500))


def test_camera_keeps_what_is_given():
    pose = step_picture.fit([[0, 0, 0]], (0, 0, 2), target=np.array([1.0, 2, 3]), distance=40)
    assert pose.focal_point == (1, 2, 3) and pose.position == (1, 2, 43)
    assert pose.view_angle == 75  # the 3D view's lens, for which the distance was set


def test_a_fitted_picture_fills_the_frame():
    points = [[x, y, z] for x in (-20, 20) for y in (-20, 20) for z in (-2, 2)]
    pose = step_picture.fit(points, (0, 0, 1))
    across = [p[0] for p in step_picture.project(points, pose, 1000)]
    assert 750 <= max(across) - min(across) <= 900


def test_arrows_are_drawn(tmp_path):
    png = tmp_path / "p.png"
    Image.new("RGB", (256, 256)).save(png)
    pose = step_picture.fit([[-50, -50, 0], [50, 50, 0]], (0, 0, 1))
    step_picture.draw_arrows(png, pose, [np.array([[-40.0, 0, 0], [40, 0, 0], [40, 0, 0]])])
    assert Image.open(png).getpixel((128, 128))[:3] != (0, 0, 0)
    assert Image.open(png).getpixel((128, 40))[:3] == (0, 0, 0)


def test_assembly_keys_do_not_change():
    """Stored assembly pictures must not be redrawn by an upgrade."""
    matrix = np.eye(4).reshape(-1).tolist()
    instances = [{"blob_hash": "ab", "node": None, "version": 2, "matrix": matrix}]
    assert assembly_views._key(instances) == (
        "08eef97979b73df9fc889398503187b333d3198ab0f9332068ed5dc9c2ac4968"
    )


LID = component("lid", "out.3mf", "lid", placements=[{}, {"position": [0, 0, 5]}])
FRAME = component("frame", "out.3mf", "frame", placements=[TURNED])


def _guide(**changes) -> dict:
    actions = {
        "drop": {
            "text": "Lower the lid",
            "moves": [{"component": "lid", "placements": [0], "path": [[0, 0, 40], [0, 0, 0]]}],
        },
        "second": {"text": "Add the other", "adds": [{"component": "lid", "placements": [1]}]},
    }
    for aid, change in changes.items():
        actions[aid] = {**actions[aid], **change}
    listed = [{"id": k, **v} for k, v in actions.items()]
    step = {"id": "one", "title": "Lid", "actions": listed}
    return {"sections": [{"id": "a", "title": "Build", "steps": [step]}]}


async def _put(env, doc, headers=NEW):
    r = await env.client.put(
        f"{BASE}/versions/{env.vid}/guide",
        content=json.dumps(doc),
        headers={**env.h, **headers},
    )
    assert r.status_code == 200, r.text


async def _image(env, action="drop", end=False, **headers):
    return await env.client.get(
        f"{BASE}/versions/{env.vid}/guide/actions/{action}/image",
        params={"end": end},
        headers={**env.h, **headers},
    )


def _run(args: list) -> None:
    """The queued job, as its worker would run it."""
    (task.render_step if args[1].startswith("step-") else task.render)(*args)


def _files(env) -> set[str]:
    return {p.stem for p in assembly_views.image_dir(get_settings(), env.vid).glob("*.png")}


async def test_states_cache_key_and_prune(env, queued, drawn, rds):
    await env.put([FRAME, LID])
    await _put(env, _guide())

    r = await _image(env)
    assert r.status_code == 202 and r.headers["retry-after"] == "3"
    assert (await _image(env)).status_code == 202 and len(queued) == 1
    _, key, instances, camera = queued[0]
    assert key.startswith("step-") and camera == {}
    # the lid's second placement is not there yet; the first is at its path's start
    assert sorted((i["new"], i["matrix"][11]) for i in instances) == [(False, 0.0), (True, 40.0)]
    _run(queued[0])
    assert drawn[-1]["pose"] and drawn[-1]["camera"] is None

    done = await _image(env)
    assert done.status_code == 200 and done.headers["content-type"] == "image/png"
    tag = done.headers["etag"]
    assert (await _image(env, **{"If-None-Match": tag})).status_code == 304

    assert (await _image(env, end=True)).status_code == 202
    _run(queued[-1])
    assert (await env.image()).status_code == 202  # the assembly picture
    _run(queued[-1])
    before = _files(env)
    assert len(before) == 3  # neither kind pruned the other

    # text does not change a picture
    await _put(env, _guide(drop={"text": "Gently"}), match(1))
    assert (await _image(env)).headers["etag"] == tag

    # a moved path does; drawing it drops the stale step picture only
    moved = {"component": "lid", "placements": [0], "path": [[0, 0, 60], [0, 0, 0]]}
    await _put(env, _guide(drop={"moves": [moved]}), match(2))
    assert (await _image(env)).status_code == 202
    _run(queued[-1])
    after = _files(env)
    assert key not in after and len(after) == 3 and len(after - before) == 1

    # and a new assembly picture leaves the step pictures
    await env.put([FRAME], headers=match(1))
    assert (await env.image()).status_code == 202
    _run(queued[-1])
    assert {s for s in _files(env) if s.startswith("step-")} == {
        s for s in after if s.startswith("step-")
    }
    assert not rds.keys("assembly_view:*")


async def test_action_camera(env, queued, drawn):
    await env.put([FRAME, LID])
    camera = {"direction": [0, 0, 1], "target": [0, 0, 0], "distance": 200}
    await _put(env, _guide(drop={"camera": camera}))
    assert (await _image(env)).status_code == 202
    _run(queued[0])
    # from the top, in the Y-up scene
    assert drawn[0]["pose"].position == pytest.approx((0, 200, 0))
    assert drawn[0]["pose"].view_up == pytest.approx((0, 0, -1))


async def test_missing_and_refused(env, queued, drawn, db_session, monkeypatch):
    assert (await _image(env)).json()["code"] == "no_guide"
    await _put(env, {"tools": [{"id": "t", "name": "Key"}]})
    assert (await _image(env)).json()["code"] == "no_action"
    await env.put([FRAME, LID])
    await _put(env, _guide(), match(1))
    assert (await _image(env, "nope")).json()["code"] == "no_action"
    await env.put([], headers=match(1))
    r = await _image(env)
    assert r.status_code == 404 and r.json()["code"] == "no_assembly"

    await env.put([FRAME, LID], headers=match(2))
    await set_parts(db_session, env.blob, state="pending")
    assert (await _image(env)).json()["code"] == "parts_pending"
    await set_parts(db_session, env.blob, state="failed")
    assert (await _image(env)).json()["code"] == "nothing_to_render"

    await set_parts(db_session, env.blob, *["frame", "lid"])
    await _set_glb(db_session, env.blob, DerivativeStatus.OK)
    assert (await _image(env)).status_code == 202
    monkeypatch.setattr(task, "render_glb_png", lambda *a, **k: 1 / 0)
    _run(queued[-1])
    r = await _image(env)
    assert r.status_code == 409 and r.json()["code"] == "render_failed"


async def test_session_route_and_scopes(env, queued, drawn, make_user):
    await env.put([FRAME, LID])
    await _put(env, _guide())
    url = f"/api/revisions/{env.vid}/guide/actions/drop/image"
    assert (await env.client.get(url)).status_code == 401
    session = await env.login(env.user)
    assert (await session.get(url)).status_code == 202
    _run(queued[0])
    assert (await session.get(url, params={"end": False})).status_code == 200

    r = await session.post("/api/settings/api-keys", json={"label": "r", "scopes": ["read"]})
    assert (await _image(env, **{"X-API-Key": r.json()["key"]})).status_code == 403
    other = await mint(await env.login(await make_user("member")))
    assert (await _image(env, **other)).status_code == 200  # reading is enough


async def test_mcp_tool(app, env, queued, drawn):
    await env.put([FRAME, LID])
    await _put(env, _guide())
    args = {"version_id": env.vid, "action_id": "drop"}
    assert (await _image(env)).status_code == 202
    _run(queued[0])
    async with connect(app, env.h) as client:
        result = await client.call_tool("get_guide_step_image", args)
        picture, note = result.content
        with Image.open(io.BytesIO(base64.b64decode(picture.data))) as shown:
            # transparent for the app, on a light background for the assistant
            assert shown.mode == "RGB" and shown.getpixel((0, 0)) == (244, 245, 247)
        assert note.text == "Action drop, at the start."
        bad = await client.call_tool("get_guide_step_image", {**args, "action_id": "x"})
        assert bad.is_error and "no_action" in bad.content[0].text


async def test_the_last_move_of_a_placement_wins(env, queued, drawn):
    components = [{"id": "bar", "placements": [{}]}]
    moves = [("bar", None, [[0, 0, 9], [0, 0, 8]]), ("bar", [0], [[5, 0, 0], [2, 0, 0]])]
    index = step_views.build_index([_action("a", moves=moves), _action("b")], components)
    before, after = index.state(0)
    assert before["bar", 0].offset == (5, 0, 0) and before["bar", 0].arrow[-1] == [-3, 0, 0]
    assert after["bar", 0].offset == (2, 0, 0) == index.state(1)[0]["bar", 0].offset


async def test_keys_of_every_action_match_the_one_at_a_time_ones(env, queued, drawn, db_session):
    await env.put([FRAME, LID])
    await _put(env, _guide())
    components = (await assemblies._row(db_session, env.vid)).doc["components"]
    found, _, _ = await assembly_views._resolve_drawn(db_session, env.vid, components)
    motion = step_views._decode(await step_views._motion(db_session, env.vid))
    every = set(step_views.all_keys(step_views.build_index(motion, components), found))
    for action in ("drop", "second"):
        for end in (False, True):
            await _image(env, action, end)
    assert every == {args[1] for args in queued}


async def test_only_so_many_pictures_wait(env, queued, drawn, rds, monkeypatch):
    monkeypatch.setattr(assembly_views, "STEP_QUEUE_SLOTS", 2)
    await env.put([FRAME, LID])
    slide = {"component": "lid", "placements": [1], "path": [[0, 0, 20], [0, 0, 0]]}
    await _put(env, _guide(second={"adds": [], "moves": [slide]}))  # four different pictures
    asked = [("drop", False), ("drop", True), ("second", False), ("second", True)]
    for _ in range(2):
        for action, end in asked:
            assert (await _image(env, action, end)).status_code == 202
    assert len(queued) == 2  # the others wait their turn, holding nothing
    _run(queued[0])
    # the newest asker cannot pass the one that has waited longest
    await _image(env, "second", True)
    assert len(queued) == 2
    await _image(env, "second", False)
    assert len(queued) == 3
    # a job that died holds its slot no longer than its lock
    slots = assembly_views.slot_keys(env.vid)[0]
    rds.zadd(slots, {m: 0 for m in rds.zrange(slots, 0, -1)})
    await _image(env, "second", True)
    assert len(queued) == 4
    for args in queued[1:]:
        _run(args)
    assert not rds.keys("assembly_view:*")


async def test_a_late_job_keeps_newer_pictures(env, queued, drawn, db_session):
    await env.put([FRAME, LID])
    await _put(env, _guide())
    await _image(env)
    old = queued[-1]
    moved = {"component": "lid", "placements": [0], "path": [[0, 0, 60], [0, 0, 0]]}
    await _put(env, _guide(drop={"moves": [moved]}), match(1))
    await _image(env)
    _run(queued[-1])
    newer = _files(env)
    _run(old)  # queued before the edit, drawn after it
    assert newer <= _files(env)
    # while a part is still being processed nothing is pruned
    await set_parts(db_session, env.blob, "frame", "lid", state="pending")
    other = assembly_views.image_dir(get_settings(), env.vid) / "step-stale.png"
    other.write_bytes(b"x")
    task._prune(get_settings(), env.vid, "step-new")
    assert other.is_file()
