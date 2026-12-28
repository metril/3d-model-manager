"""``rules.FOREIGN``: a second member sends the owner's item ids. Nothing that
existed may change; some are refused outright."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, update

from app.models import HardwareMapping
from app.models.enums import BlobFormat, BlobKind
from app.models.library import Model, PrintBatch, Revision
from tests.ownership import rules
from tests.ownership.test_owned import (  # noqa: F401  (fixtures)
    _cloud,
    _hardware,
    _pipeline,
    _snapshot,
    _unchanged,
    people,
)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")

CASES = {}


def case(method: str, path: str, *, refused: int | None = None, touches: tuple = ()):
    """``refused``: the status required, with nothing added either. ``touches``:
    tables whose existing rows the addition itself updates (counters)."""

    def add(build):
        CASES[(method, path)] = (build, refused, set(touches))
        return build

    return add


@pytest.fixture
async def gcode(people, seed_file):  # noqa: F811
    """A sliced file in the owner's model."""
    w, _ = people
    m = await w.model()
    return await seed_file(
        await w.db.get(Model, m["id"]),
        await w.db.get(Revision, m["rid"]),
        "job.gcode.3mf",
        b"gc",
        blob_format=BlobFormat.GCODE_3MF,
        blob_kind=BlobKind.SLICED,
    )


async def _batch(w) -> int:
    m = await w.model()
    row = await w.add(
        PrintBatch(name="B", quantity=1, model_id=m["id"], created_by_user_id=w.owner.id)
    )
    return row.id


def _simple(method, path, build, **kw):
    async def make(w, gcode):
        url, body = await build(w, gcode)
        return url, {"json": body}

    case(method, path, **kw)(make)


async def _slicer_link(w, f):
    return f"/api/files/{f.id}/slicer-link", None


async def _run(w, f):
    p = await _pipeline(w)
    return f"/api/slicer-pipelines/{p.id}/run", {"file_id": await w.file_id()}


async def _plan(w, f):
    return "/api/print/plan", {"file_id": f.id, "printer_id": w.printer.id}


async def _send(w, f):
    return "/api/print/send", {"file_id": f.id, "printer_id": w.printer.id}


async def _reprint(w, f):
    return f"/api/archives/{await w.archive()}/reprint", {"printer_id": w.printer.id}


async def _labels(w, f):
    return "/api/spools/labels", {"ids": [(await w.spool()).id]}


async def _preview(w, f):
    return "/api/spools/labels/preview", {"ids": [(await w.spool()).id]}


async def _places(w, f):
    return "/api/storage-locations/labels", {"ids": [(await w.location()).id]}


async def _from_settings(w, f):
    return f"/api/files/{f.id}/recipe-from-settings", {"name": "mine"}


async def _save_as(w, f):
    p = await w.profile()
    return f"/api/profiles/{p.id}/settings/save-as", {"name": "mine", "set": {}}


async def _from_template(w, f):
    p = await w.project()
    p.is_template = True
    await w.add(p)
    return f"/api/projects/from-template/{p.id}", {"name": "mine"}


async def _to_template(w, f):
    return f"/api/projects/{(await w.project()).id}/create-template", {"name": "mine"}


async def _log(w, f):
    return f"/api/models/{(await w.model())['id']}/prints", {"result": "success"}


async def _note(w, f):
    return "/api/notes", {"model_id": (await w.model())["id"], "body": "n"}


async def _recipe(w, f):
    r = await w.recipe()
    ids = {"printer_profile_id": r.printer_profile_id}
    ids |= {"process_profile_id": r.process_profile_id, "filament_profile_ids": []}
    return "/api/recipes", {"name": "mine", "bed_type": "textured_plate", **ids}


async def _new_pipeline(w, f):
    return "/api/slicer-pipelines", {"name": "mine", "recipe_id": (await w.recipe()).id}


async def _project(w, f):
    return "/api/projects", {"name": "mine", "cover_model_id": (await w.model())["id"]}


async def _new_batch(w, f):
    return "/api/batches", {"name": "mine", "file_id": f.id, "quantity": 1}


async def _queue(w, f):
    return "/api/queue", {"file_id": f.id, "batch_id": await _batch(w)}


async def _plates(w, f):
    return "/api/queue/plates", {"file_id": f.id, "plates": [1], "batch_id": await _batch(w)}


async def _import(w, f):
    c = await w.collection()
    return "/api/imports", {"url": "https://fake.test/thing/7", "collection_id": c.id}


_simple("POST", "/api/files/{file_id}/slicer-link", _slicer_link)
_simple("POST", "/api/slicer-pipelines/{pipeline_id}/run", _run)
_simple("POST", "/api/print/plan", _plan)
_simple("POST", "/api/print/send", _send)
_simple("POST", "/api/archives/{archive_id}/reprint", _reprint)
_simple("POST", "/api/spools/labels", _labels)
_simple("POST", "/api/spools/labels/preview", _preview)
_simple("POST", "/api/storage-locations/labels", _places)
_simple("POST", "/api/files/{file_id}/recipe-from-settings", _from_settings)
_simple("POST", "/api/profiles/{profile_id}/settings/save-as", _save_as)
_simple("POST", "/api/projects/from-template/{template_id}", _from_template)
_simple("POST", "/api/projects/{project_id}/create-template", _to_template)
_simple("POST", "/api/models/{model_id}/prints", _log, touches=("models",))
_simple("POST", "/api/notes", _note)
_simple("POST", "/api/recipes", _recipe)
_simple("POST", "/api/slicer-pipelines", _new_pipeline)
_simple("POST", "/api/projects", _project)
_simple("POST", "/api/batches", _new_batch)
_simple("POST", "/api/queue", _queue, refused=404)
_simple("POST", "/api/queue/plates", _plates, refused=404)
_simple("POST", "/api/imports", _import)


@case("POST", "/api/ext/v2/queue", refused=404)
async def _ext_queue(w, f):
    url, body = await _queue(w, f)
    return "/api/ext/v2/queue", {"json": body, "headers": await w.key("queue")}


@case("POST", "/api/ext/v2/imports", refused=422)
async def _ext_import(w, f):
    url, body = await _import(w, f)
    return "/api/ext/v2/imports", {"json": body, "headers": await w.key("upload")}


@case("POST", "/api/ext/imports", refused=422)
async def _token_import(w, f):
    url, body = await _import(w, f)
    r = await w.client.post("/api/settings/api-tokens", json={"label": "x"})
    assert r.status_code == 201, r.text
    auth = {"Authorization": f"Bearer {r.json()['token']}"}
    return "/api/ext/imports", {"json": body, "headers": auth}


async def _guided(w) -> str:
    """The owner's version with a guide and a tick; the address of its progress."""
    rid = (await w.model())["rid"]
    url = f"/api/revisions/{rid}/guide"
    doc = {"tools": [{"id": "hex", "name": "Hex key"}]}
    await w.ok(await w.api.put(url, json=doc, headers={"If-None-Match": "*"}))
    tick = {"kind": "tool", "id": "hex", "done": True}
    await w.ok(await w.api.put(f"{url}/progress", json=tick))
    return f"{url}/progress"


@case("PUT", "/api/revisions/{revision_id}/guide/progress")
async def _tick(w, f):
    return await _guided(w), {"json": {"kind": "tool", "id": "hex", "done": True}}


@case("DELETE", "/api/revisions/{revision_id}/guide/progress")
async def _start_over(w, f):
    return await _guided(w), {}


async def _built(w) -> tuple[str, int]:
    """The owner's build of a model with a guide: ``(its address, id)``."""
    url = (await _guided(w)).removesuffix("/progress") + "/build"
    out = await w.ok(await w.api.put(url, json={"copies": 2}))
    return url, out["id"]


# the entry is found by the maker's name too
@case("POST", "/api/hardware/{hardware_id}/sources", touches=("hardware_items",))
async def _maker(w, f):
    spec = {"category": "nut", "style": "hex", "thread": "M3"}
    r = await w.ok(await w.api.post("/api/hardware", json={"items": [{"spec": spec}]}))
    return f"/api/hardware/{r['results'][0]['item']['id']}/sources", {"json": {"brand": "Acme"}}


@case("PUT", "/api/revisions/{revision_id}/guide/build")
async def _copies(w, f):
    return (await _built(w))[0], {"json": {"copies": 5}}


@case("POST", "/api/revisions/{revision_id}/guide/build/finish")
async def _finish(w, f):
    url, _ = await _built(w)
    return f"{url}/finish", {"json": {"build": None, "copies": 1, "take": []}}


@case("POST", "/api/guide-builds/{build_id}/undo", refused=404)
async def _undo(w, f):
    _, build = await _built(w)
    return f"/api/guide-builds/{build}/undo", {}


async def _stepped(w) -> tuple[int, str]:
    """The owner's version with a guide of one step: ``(version, step id)``."""
    rid = (await w.model())["rid"]
    step = {"id": "s1", "title": "One"}
    doc = {"sections": [{"id": "a", "title": "A", "steps": [step]}]}
    url = f"/api/revisions/{rid}/guide"
    await w.ok(await w.api.put(url, json=doc, headers={"If-None-Match": "*"}))
    return rid, step["id"]


@case("POST", "/api/revisions/{revision_id}/guide/comments")
async def _remark(w, f):
    rid, step = await _stepped(w)
    return f"/api/revisions/{rid}/guide/comments", {"json": {"body": "b", "step_id": step}}


@pytest.mark.parametrize(
    "broken,status,code",
    [("version", 404, "not_found"), ("step", 422, "unknown_step"), ("trashed", 404, "not_found")],
)
async def test_foreign_remark_refused(people, db_session, broken, status, code):  # noqa: F811
    w, clients = people
    rid, step = await _stepped(w)
    if broken == "version":
        rid = 2**31 - 1
    if broken == "step":
        step = "s-of-another-guide"
    if broken == "trashed":
        model = await w.db.scalar(select(Revision.model_id).where(Revision.id == rid))
        await w.db.execute(update(Model).where(Model.id == model).values(deleted_at=func.now()))
        await w.db.commit()
    before = await _snapshot(db_session)
    url = f"/api/revisions/{rid}/guide/comments"
    r = await clients["intruder"].post(url, json={"body": "b", "step_id": step})
    assert (r.status_code, r.json()["code"]) == (status, code), r.text
    _unchanged(before, await _snapshot(db_session))


async def _mapping(w) -> int:
    row = await w.add(HardwareMapping(user_id=w.owner.id, name="m", mapping={}))
    return row.id


@case("POST", "/api/hardware/imports", refused=404)
async def _import_with_mapping(w, gcode):
    params = {"filename": "l.txt", "mapping_id": await _mapping(w)}
    return "/api/hardware/imports", {"params": params, "content": b"M3x8 socket head"}


@case("POST", "/api/ext/v2/library/hardware/imports", refused=404)
async def _lib_import_with_mapping(w, gcode):
    url, kw = await _import_with_mapping(w, gcode)
    headers = await w.key("library", "inventory")
    return "/api/ext/v2/library/hardware/imports", {**kw, "headers": headers}


@case("POST", "/api/hardware/export")
async def _export_ticked(w, gcode):
    return "/api/hardware/export", {"json": {"ids": [(await _hardware(w)).id]}}


@case("POST", "/api/hardware/export/sourced")
async def _count_sourced(w, gcode):
    return "/api/hardware/export/sourced", (await _export_ticked(w, gcode))[1]


@case("POST", "/api/ext/v2/library/hardware/export")
async def _lib_export_ticked(w, gcode):
    url, kw = await _export_ticked(w, gcode)
    headers = await w.key("library", "inventory")
    return "/api/ext/v2/library/hardware/export", {**kw, "headers": headers}


def test_every_foreign_route_has_a_case():
    assert set(CASES) == set(rules.FOREIGN)


@pytest.mark.parametrize("method,path", rules.FOREIGN, ids=[f"{m} {p}" for m, p in rules.FOREIGN])
async def test_foreign_ids(people, db_session, gcode, method, path):  # noqa: F811
    w, clients = people
    build, refused, touches = CASES[(method, path)]
    w.client = clients["intruder"]
    url, kw = await build(w, gcode)
    before = await _snapshot(db_session)
    r = await w.client.request(method, url, **kw)
    after = await _snapshot(db_session)
    if refused:
        assert r.status_code == refused, r.text
        _unchanged(before, after)
        return
    assert r.status_code < 500, r.text
    gone = {t: sorted(set(rows) - set(after[t])) for t, rows in before.items() if t not in touches}
    assert not {t: rows for t, rows in gone.items() if rows}
