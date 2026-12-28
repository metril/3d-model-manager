"""Own CAD files of catalogue items: the pose from made files in every turn and
unit, the routes and who may use them, the sweep, and the pictures."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import io
import json
import zipfile
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
import trimesh
from sqlalchemy import select

from app.config import get_settings
from app.models.enums import BlobFormat, DerivativeStatus
from app.models.library import Blob
from app.pipeline import hardware_cad as cad
from app.services import blob_sweep, hardware_dimensions, hardware_shapes
from app.tasks import assembly_views as task
from app.tasks import base
from tests import cad_parts
from tests.assembly_helpers import BASE, component, upload
from tests.server_helpers import set_server
from tests.test_assembly_views import _set_glb
from tests.test_guide_hardware import _publish_plate, action, document, place, scenes  # noqa: F401
from tests.test_guides import env, rds  # noqa: F401  (fixtures)
from tests.test_hardware import mint
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

KIT = {
    "socket_head": ("screw", {"head": "socket", "thread": "M3", "length": 8}),
    "countersunk": ("screw", {"head": "countersunk", "thread": "M3", "length": 8}),
    "insert": ("insert", {"thread": "M3", "length": 4, "outside_diameter": 4.6}),
}


def nominal(name: str) -> dict:
    category, spec = KIT[name]
    return hardware_shapes.shape(category, {"category": category, **spec}).model_dump(mode="json")


def _top(v: np.ndarray) -> float:
    """How wide it is at its upper end."""
    return float(np.hypot(*v[v[:, 2] > v[:, 2].max() - 0.05, :2].T).max())


@pytest.mark.parametrize("unit", ["mm", "inch"])
@pytest.mark.parametrize("suffix", ["stl", "step"])
@pytest.mark.parametrize("name", KIT)
def test_pose_of_every_turn(tmp_path, name, suffix, unit):
    shape, solid = nominal(name), getattr(cad_parts, name)()
    fmt = BlobFormat(suffix)
    for i, turn in enumerate(cad._turns()):
        off = np.array((13.0 + i, -7.5, 41.0))
        path = tmp_path / f"{i}.{suffix}"
        cad_parts.export(solid, path, turn.tolist(), off.tolist(), unit)
        mesh = cad.convert_file(path, fmt)
        pose = cad.fit(mesh, shape, fmt)
        placed = cad.posed(mesh.vertices, pose)
        scale = 25.4 if (unit, suffix) == ("inch", "stl") else 1
        assert pose["unit"] == ("inch" if scale > 1 else "mm"), i
        truth = (mesh.vertices * scale - off) @ turn  # where it was made
        # the same seat, the same way up, centred on the axis
        for got, want in ((placed, truth),):
            assert got[:, 2].min() == pytest.approx(want[:, 2].min(), abs=0.3), i
            assert got[:, 2].max() == pytest.approx(want[:, 2].max(), abs=0.3), i
            assert _top(got) == pytest.approx(_top(want), abs=0.3), i
            assert np.hypot(*got[:, :2].T).max() == pytest.approx(
                np.hypot(*want[:, :2].T).max(), abs=0.3
            ), i
        assert not pose["size_differs"], i
        if name != "insert":  # an insert looks much the same either way up
            assert pose["sure"], i


FLIP = [[1, 0, 0], [0, -1, 0], [0, 0, -1]]
TURNS = [np.eye(3).tolist(), FLIP]


def fitted(tmp_path, solid, category, spec, turn, known=None):
    """The pose of ``solid``, turned, and where it then is."""
    shape = hardware_shapes.shape(category, {"category": category, **spec}).model_dump(mode="json")
    path = cad_parts.export(solid, tmp_path / "a.step", turn, [3.0, -4.0, 5.0])
    mesh = cad.convert_file(path, BlobFormat.STEP)
    pose = cad.fit(mesh, shape, BlobFormat.STEP, known)
    return pose, cad.posed(mesh.vertices, pose)


def ring(inner, outer, height):
    return cad_parts._turned([(inner, 0), (outer, 0), (outer, height), (inner, height)])


def screw(shaft, length, head, height):
    points = [(0, -length), (shaft, -length), (shaft, 0), (head, 0), (head, height), (0, height)]
    return cad_parts._turned(points)


TALL = {  # a file higher than the drawn shape: (solid, category, spec, z span)
    "spring washer": (lambda: ring(6.1, 10.55, 5), "washer",
                      {"thread": "M12", "style": "spring"}, (0, 5)),
    "large washer": (lambda: ring(6.5, 18.5, 4), "washer",
                     {"thread": "M12", "style": "large"}, (0, 4)),
    "socket head": (lambda: screw(1.5, 8, 2.75, 3.6), "screw",
                    {"head": "socket", "thread": "M3", "length": 8}, (-8, 3.6)),
    "long pin": (lambda: screw(1.5, 9, 1.5, 2), "pin", {"diameter": 3, "length": 10}, (-11, 0)),
}  # fmt: skip


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("name", TALL)
def test_the_seat_face_is_on_the_seat_whatever_the_height(tmp_path, name, turn):
    solid, category, spec, span = TALL[name]
    _, placed = fitted(tmp_path, solid(), category, spec, turn)
    assert (placed[:, 2].min(), placed[:, 2].max()) == pytest.approx(span, abs=0.05)


@pytest.mark.parametrize("turn", TURNS)
def test_the_lead_end_of_an_insert_goes_in(tmp_path, turn):
    # a narrow lead below, and the groove near the top, unlike the drawn one
    solid = cad_parts._turned(
        [(1.5, -5.7), (2.0, -5.7), (2.0, -4.6), (2.3, -4.6), (2.3, -2.4), (2.0, -2.4),
         (2.0, -1.4), (2.3, -1.4), (2.3, 0), (1.5, 0)]
    )  # fmt: skip
    spec = {"thread": "M3", "length": 5.7, "outside_diameter": 4.6}
    pose, placed = fitted(tmp_path, solid, "insert", spec, turn)
    low = placed[placed[:, 2] < placed[:, 2].min() + 0.05]
    assert np.hypot(*low[:, :2].T).max() == pytest.approx(2.0, abs=0.05)
    assert pose["sure"]


SAME_EITHER_WAY = {
    "washer": (lambda: ring(1.6, 3.5, 0.5), "washer", {"thread": "M3", "style": "flat"}),
    "pin": (lambda: ring(0, 5, 10), "pin", {"diameter": 10, "length": 10}),
    "set screw": (lambda: ring(0, 4, 8), "screw", {"head": "set", "thread": "M8", "length": 8}),
}


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("name", SAME_EITHER_WAY)
def test_either_way_up_the_same_is_sure(tmp_path, name, turn):
    solid, category, spec = SAME_EITHER_WAY[name]
    pose, _ = fitted(tmp_path, solid(), category, spec, turn)
    assert pose["sure"] and not pose["size_differs"]


@pytest.mark.parametrize("length, differs", [(12.7, False), (25.4, True)])
def test_a_guessed_head_is_not_compared(tmp_path, length, differs):
    spec = {"head": "socket", "thread": "1/4-20", "length": 12.7}
    known = hardware_dimensions.known_sizes("screw", spec)
    solid = screw(3.175, length, 4.7625, 6.35)  # ASME B18.3, narrower than the drawn
    pose, _ = fitted(tmp_path, solid, "screw", spec, TURNS[1], known)
    assert pose["size_differs"] is differs


def test_without_a_size_it_stands_as_it_is(tmp_path):
    path = cad_parts.export(cad_parts.socket_head(), tmp_path / "a.stl", np.eye(3), [5, 5, 5])
    mesh = cad.convert_file(path, BlobFormat.STL)
    pose = cad.fit(mesh, None, BlobFormat.STL)
    assert not pose["sure"] and pose["unit"] == "mm"
    assert cad.posed(mesh.vertices, pose)[:, 2].min() == pytest.approx(0, abs=1e-3)


def test_reduce_and_garbage(tmp_path):
    ball = trimesh.creation.icosphere(subdivisions=6, radius=5)
    small = cad.reduce(ball)
    assert len(small.faces) <= cad.MAX_FACES < len(ball.faces)
    assert small.extents == pytest.approx(ball.extents, rel=0.05)
    for name, fmt in (("x.stl", BlobFormat.STL), ("x.step", BlobFormat.STEP)):
        (tmp_path / name).write_bytes(b"not a model")
        with pytest.raises(Exception):  # noqa: B017, PT011 - whatever the reader raises
            cad.convert_file(tmp_path / name, fmt)


M3X8 = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}
EXT = "/api/ext/v2/library/hardware"


@pytest.fixture
def made(tmp_path) -> bytes:
    """An STL of an M3 x 8 socket head, on its side and off centre."""
    turn = [[1, 0, 0], [0, 0, -1], [0, 1, 0]]
    path = cad_parts.export(cad_parts.socket_head(), tmp_path / "m3.stl", turn, [9, 8, 7])
    return path.read_bytes()


async def entry(env, spec=M3X8) -> int:
    r = await env.session.post("/api/hardware", json={"items": [{"spec": spec}]})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]["item"]["id"]


async def put(session, hid: int, name: str, body: bytes, base_url="/api/hardware", **kw):
    url = f"{base_url}/{hid}/files"
    return await session.put(url, params={"name": name}, content=body, **kw)


def sweep() -> None:
    with base.sync_session() as s:
        blob_sweep.sweep(s, get_settings(), grace=timedelta(0))


pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def test_upload_download_pose_and_sweep(env, made, rds):
    hid = await entry(env)
    r = await put(env.session, hid, "sheet.pdf", b"%PDF-1.4 sheet")
    assert r.status_code == 200, r.text
    assert r.json()["cad"] is None and r.json()["files"][0]["kind"] == "document"
    r = await put(env.session, hid, "m3.stl", made)
    assert r.status_code == 200, r.text
    r = await env.session.get(f"/api/hardware/{hid}")
    cad_ = r.json()["cad"]
    assert cad_["state"] == "ready" and cad_["pose_sure"] and not cad_["size_differs"], cad_
    assert cad_["length"] == pytest.approx(11, abs=0.2)  # 8 of thread, 3 of head
    mesh = await env.session.get(cad_["mesh_url"])
    assert mesh.status_code == 200 and mesh.content[:4] == b"glTF"
    again = await env.session.get(cad_["mesh_url"], headers={"if-none-match": mesh.headers["etag"]})
    assert again.status_code == 304

    files = {f["name"]: f["id"] for f in r.json()["files"]}
    url = f"/api/hardware/{hid}/files"
    got = await env.session.get(f"{url}/{files['m3.stl']}")
    assert got.content == made and "m3.stl" in got.headers["content-disposition"]
    part = await env.session.get(f"{url}/{files['m3.stl']}", headers={"range": "bytes=0-9"})
    assert part.status_code == 206 and part.content == made[:10]
    packed = await env.session.get(f"{url}.zip")
    with zipfile.ZipFile(io.BytesIO(packed.content)) as zf:
        assert sorted(zf.namelist()) == ["m3.stl", "sheet.pdf"]
    shape = await env.session.get(f"/api/hardware/{hid}/shape.stl")
    assert shape.status_code == 200 and "simplified" in shape.headers["content-disposition"]

    patched = await env.session.patch(f"/api/hardware/{hid}/cad", json={"seat": [0, 0, 2]})
    assert patched.json()["cad"]["pose"]["seat"] == [0, 0, 2], patched.text
    bad = await env.session.patch(f"/api/hardware/{hid}/cad", json={"file_id": files["sheet.pdf"]})
    assert bad.status_code == 422

    with base.sync_session() as s:
        hashes = set(s.scalars(select(Blob.hash)))
    sweep()
    assert (await env.session.get(f"{url}/{files['m3.stl']}")).status_code == 200
    gone = await env.session.delete(f"{url}/{files['m3.stl']}")
    assert gone.json()["cad"] is None and len(gone.json()["files"]) == 1, gone.text
    sweep()
    with base.sync_session() as s:
        assert len(hashes - set(s.scalars(select(Blob.hash)))) == 1
    assert not list((Path(get_settings().data_dir) / "hardware").rglob("*.stl"))


async def test_only_the_adder_and_admins_change_files(env, made, rds, client, make_user, login_as):
    hid = await entry(env)
    assert (await put(env.session, hid, "m3.stl", made)).status_code == 200
    fid = (await env.session.get(f"/api/hardware/{hid}/files")).json()[0]["id"]
    other = await login_as(await make_user("member"))
    assert (await other.get(f"/api/hardware/{hid}/files/{fid}")).status_code == 200
    assert (await other.get(f"/api/hardware/{hid}")).json()["can_edit"] is False
    for r in (
        await put(other, hid, "x.stl", made),
        await other.patch(f"/api/hardware/{hid}/cad", json={"seat": [0, 0, 1]}),
        await other.delete(f"/api/hardware/{hid}/files/{fid}"),
    ):
        assert r.status_code == 403, r.text
    admin = await login_as(await make_user("admin"))
    assert (await put(admin, hid, "x.stl", made)).status_code == 200


async def test_hostile_and_refused_uploads(env, rds):
    hid = await entry(env)
    await set_server(max_upload_bytes=1024**2)
    r = await put(env.session, hid, "a.stl", b"x" * (1024**2 + 1))
    assert (r.status_code, r.json()["code"]) == (413, "too_large"), r.text
    assert r.json()["detail"] == "the file is too large: at most 1 MB"
    for name in ("../x.stl", "a/b.stl", "", ".."):
        r = await put(env.session, hid, name, b"x")
        assert r.status_code == 422, (name, r.text)
    assert (await put(env.session, hid, "a.stl", b"")).status_code == 400
    r = await put(env.session, hid, "a.step", b"not a model")
    assert r.status_code == 200 and r.json()["cad"]["state"] == "failed", r.text
    assert r.json()["cad"]["error"] and r.json()["cad"]["mesh_url"] is None
    assert (await env.session.get(f"/api/hardware/{hid}/cad/mesh")).status_code == 404
    assert (await env.session.get(f"/api/hardware/{hid}/files/999999")).status_code == 404
    assert (await env.session.get(f"/api/hardware/{2**70}/files")).status_code == 404


async def test_library_key_and_mcp(env, made, app, client, rds):
    hid = await entry(env)
    keys = await mint(env.session, "library", "inventory")
    reader = await mint(env.session, "library")
    r = await put(client, hid, "m3.stl", made, EXT, headers=reader)
    assert r.status_code == 403, r.text
    r = await put(client, hid, "m3.stl", made, EXT, headers=keys)
    assert r.status_code == 200, r.text
    got = (await client.get(f"{EXT}/{hid}", headers=reader)).json()
    assert got["cad"]["mesh_url"].startswith(f"{EXT}/{hid}/cad/mesh")
    fid = got["files"][0]["id"]
    assert (await client.get(got["cad"]["mesh_url"], headers=reader)).status_code == 200
    for tail in (f"files/{fid}", "files.zip", "shape.stl"):
        assert (await client.get(f"{EXT}/{hid}/{tail}", headers=reader)).status_code == 200, tail

    async with connect(app, keys) as mcp_client:
        out, error = await call(mcp_client, "find_hardware", q="m3 8 socket")
        assert error is None, error
        assert out["items"][0]["files"][0]["id"] == fid and out["items"][0]["cad"] == "ready"
        out, error = await call(mcp_client, "get_hardware_file", hardware_id=hid, file_id=fid)
        assert error is None and out["url"].endswith(f"{EXT}/{hid}/files/{fid}"), error
        out, error = await call(
            mcp_client, "get_hardware_cad_upload", hardware_id=hid, filename="b.stl"
        )
        assert error is None and out["url"].endswith("files?name=b.stl"), error
        out, error = await call(
            mcp_client, "set_hardware_cad_pose", hardware_id=hid, pose={"seat": [0, 0, 1]}
        )
        assert error is None and out["pose"]["seat"] == [0, 0, 1], error


async def test_custom_kind_without_a_size_has_no_places(env, rds):
    hid = await entry(env, {"category": "custom", "kind": "Clip", "label": "cable"})
    r = await env.put(document(hid, action(places=[place()])))
    assert r.status_code == 422 and "no_shape" in r.text, r.text
    assert (await env.session.get(f"/api/hardware/{hid}/shape.stl")).status_code == 404


async def test_a_step_picture_draws_the_file(env, made, scenes, rds):
    queued, drawn = scenes
    hid = await entry(env)
    assert (await put(env.session, hid, "m3.stl", made)).status_code == 200
    blob = (await upload(env.client, env.h, env.vid, "plate.stl"))["blob_hash"]
    await _set_glb(env.db, blob, DerivativeStatus.OK)
    _publish_plate(blob)
    parts = {"components": [component("plate", "plate.stl")]}
    assert (await env.put(parts, kind="assembly")).status_code == 200
    doc = document(hid, action(places=[place(count=2)]))
    del doc["parts"], doc["sections"][0]["steps"][0]["parts"]
    r = await env.put(doc)
    assert r.status_code == 200, r.text
    url = f"{BASE}/versions/{env.vid}/guide/actions/go/image"
    r = await env.client.get(url, params={"end": True}, headers=env.h)
    assert r.status_code == 202, r.text
    for job, args in queued:
        job(*json.loads(json.dumps(args)))
    pieces = [g for g in drawn[0].geometry.values() if len(g.faces) > 100]
    assert pieces, [len(g.faces) for g in drawn[0].geometry.values()]


async def test_a_maker_has_its_own_file(env, made, app, rds, make_user, login_as):
    clip = {"category": "custom", "kind": "Clip", "label": "cable"}  # no size: no shape
    r = await env.session.post("/api/hardware", json={"items": [{"spec": clip, "brand": "A"}]})
    item = r.json()["results"][0]["item"]
    hid, mine = item["id"], item["sources"][0]["id"]
    other = await login_as(await make_user("member"))
    url = f"/api/hardware/{hid}"
    theirs = (await other.post(f"{url}/sources", json={"brand": "B"})).json()["id"]
    # each changes the files of their own maker only, and not the entry's
    for session, source_id, status in (
        (other, mine, 403),
        (other, None, 403),
        (env.session, 999999, 404),
        (other, theirs, 200),
        (env.session, mine, 200),
    ):
        params = {"name": "m3.stl"} | ({} if source_id is None else {"source_id": source_id})
        r = await session.put(f"{url}/files", params=params, content=made)
        assert r.status_code == status, (source_id, r.text)

    got = (await env.session.get(url)).json()
    assert got["cad"] is None and sorted(f["source_id"] for f in got["files"]) == [mine, theirs]
    cad_ = next(s["cad"] for s in got["sources"] if s["id"] == mine)
    assert cad_["state"] == "ready" and cad_["mesh_url"].endswith(f"&source_id={mine}")
    assert (await env.session.get(cad_["mesh_url"])).content[:4] == b"glTF"
    assert (await env.session.get(f"{url}/cad/mesh")).status_code == 404
    packed = await env.session.get(f"{url}/files.zip")
    with zipfile.ZipFile(io.BytesIO(packed.content)) as zf:
        assert len(set(zf.namelist())) == 2

    keys = await mint(env.session, "library", "inventory")
    async with connect(app, keys) as client:
        out, error = await call(
            client, "set_hardware_cad_pose", hardware_id=hid,
            pose={"source_id": mine, "seat": [0, 0, 1]},
        )  # fmt: skip
        assert error is None and out["pose"]["seat"] == [0, 0, 1], error
        out, error = await call(
            client, "get_hardware_cad_upload", hardware_id=hid, filename="b.stl", source_id=mine
        )
        assert error is None and out["url"].endswith(f"name=b.stl&source_id={mine}"), error
        out, error = await call(
            client, "update_hardware", hardware_id=hid,
            changes={"source_id": mine, "hole_mm": 2.5},
        )  # fmt: skip
        assert error is None and out["sources"][0]["hole_mm"] == 2.5, (out, error)
        _, error = await call(
            client, "update_hardware", hardware_id=hid,
            changes={"source_id": theirs, "hole_mm": 2.5},
        )  # fmt: skip
        assert error["status"] == 403, error

    # only the item that names the maker has something to draw
    doc = document(hid, action(places=[place()]))
    r = await env.put(doc)
    assert r.status_code == 422 and "no_shape" in r.text, r.text
    doc["items"][0]["source_id"] = mine
    r = await env.put(doc)
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["source"]["cad"]["state"] == "ready"
    assert (await env.session.delete(f"{url}/sources/{mine}")).status_code == 409
    assert (await other.delete(f"{url}/sources/{theirs}")).status_code == 204
    assert [f["source_id"] for f in (await env.session.get(f"{url}/files")).json()] == [mine]


async def test_a_bad_choice_leaves_the_drawn_file(env, made, rds):
    hid = await entry(env)
    url = f"/api/hardware/{hid}"
    for name, body in (("good.stl", made), ("wrong.step", b"not a model"), ("b.stl", made)):
        assert (await put(env.session, hid, name, body)).status_code == 200
    ids = {f["name"]: f["id"] for f in (await env.session.get(f"{url}/files")).json()}

    async def state() -> tuple:
        got = (await env.session.get(url)).json()
        files = {f["name"]: (f["cad_state"], bool(f["cad_error"])) for f in got["files"]}
        return got["cad"]["name"], got["cad"]["state"], files

    r = await env.session.patch(f"{url}/cad", json={"file_id": ids["wrong.step"]})
    assert r.status_code == 200, r.text
    name, drawn, files = await state()
    assert (name, drawn) == ("good.stl", "ready")
    assert files["wrong.step"] == ("failed", True) and files["good.stl"] == (None, False)
    r = await env.session.patch(f"{url}/cad", json={"file_id": ids["b.stl"]})
    assert r.status_code == 200, r.text
    name, drawn, files = await state()
    assert (name, drawn, files["b.stl"]) == ("b.stl", "ready", (None, False))
    # removing the drawn one does not fall back to the failed one
    r = await env.session.delete(f"{url}/files/{ids['b.stl']}")
    assert r.json()["cad"]["name"] == "good.stl", r.text


async def test_new_bytes_of_the_drawn_file(env, made, rds, tmp_path, monkeypatch):
    queued: list = []
    hid = await entry(env)
    url = f"/api/hardware/{hid}"
    assert (await put(env.session, hid, "m3.stl", made)).status_code == 200
    await env.session.patch(f"{url}/cad", json={"seat": [0, 0, 2]})
    before = (await env.session.get(url)).json()["cad"]
    job = task.convert_hardware_cad
    monkeypatch.setattr(job, "apply_async", lambda args, **_: queued.append(args))

    async def upload_(body: bytes) -> None:
        assert (await put(env.session, hid, "m3.stl", body)).status_code == 200

    async def state() -> tuple:
        got = (await env.session.get(url)).json()
        cad_, file = got["cad"], got["files"][0]
        mesh = await env.session.get(cad_["mesh_url"])
        assert mesh.status_code == 200
        return cad_, file["cad_state"], bool(file["cad_error"])

    await upload_(b"not a model")
    sweep()  # the old mesh is still drawn, so it stays
    assert await state() == (before, "pending", False)
    job(*queued.pop())
    assert await state() == (before, "failed", True)

    big = tmp_path / "big.stl"
    solid = trimesh.load(io.BytesIO(made), file_type="stl")
    solid.apply_scale(2).export(big)
    await upload_(b"rubbish")
    await upload_(big.read_bytes())
    for args in reversed(queued):  # the older one ends last
        job(*args)
    cad_, file_state, error = await state()
    assert (cad_["state"], file_state, error) == ("ready", None, False)
    assert cad_["pose"] == before["pose"] and cad_["mesh_url"] != before["mesh_url"]
    assert not cad_["pose_sure"] and cad_["size_differs"]
