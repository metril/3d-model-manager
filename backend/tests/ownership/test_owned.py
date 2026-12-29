"""Every ``OWNED`` / ``SHARED_ADMIN`` route, with a valid body: a second member
holding every non-admin permission and full printer access is refused and
nothing changes; the owner (owned items) and an admin get through."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from app.models import (
    Base,
    FollowedCollection,
    HardwareImport,
    HardwareMapping,
    Import,
    Job,
    PendingImport,
    PrintJob,
    PrintRecipe,
    Project,
    ProjectItem,
    SliceJob,
    SlicerPipeline,
    SlicerProfile,
    SlicerVersion,
    Spool,
)
from app.models.enums import (
    ArchiveFetchState,
    ArchiveResult,
    CollectionSyncMode,
    Fanout,
    ImportSite,
    ImportState,
    PrintJobOrigin,
    PrintJobState,
    ProfileKind,
    ProfileSource,
)
from app.models.guides import HardwareFile, HardwareItem, HardwareSource, HardwareStock
from app.models.inventory import (
    ColorCatalogEntry,
    LocationHaSensor,
    StockSkuSettings,
    StorageLocation,
    Supplier,
)
from app.models.kprofiles import SpoolKProfile
from app.models.library import Blob, Material, PrintBatch
from app.models.printing import PrintArchive
from app.services import cloud_presets, slicer_history
from app.services.permissions import PERMS
from tests.ownership import rules
from tests.test_mcp import app, connect  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "printer_enabled")

_STL = b"""solid t
facet normal 0 0 -1
 outer loop
  vertex 0 0 0
  vertex 0 10 0
  vertex 10 0 0
 endloop
endfacet
facet normal 0 -1 0
 outer loop
  vertex 0 0 0
  vertex 10 0 0
  vertex 0 0 10
 endloop
endfacet
facet normal -1 0 0
 outer loop
  vertex 0 0 0
  vertex 0 0 10
  vertex 0 10 0
 endloop
endfacet
facet normal 1 1 1
 outer loop
  vertex 10 0 0
  vertex 0 10 0
  vertex 0 0 10
 endloop
endfacet
endsolid t
"""


class World:
    """Items belonging to ``owner``, created on demand."""

    def __init__(self, db, owner, owner_client, printer) -> None:
        self.db, self.owner, self.api, self.printer = db, owner, owner_client, printer
        self._model: dict | None = None
        self.client: Any = None  # the acting client
        self.actor = ""

    async def add(self, *rows):
        self.db.add_all(rows)
        await self.db.commit()
        for row in rows:
            await self.db.refresh(row)
        return rows[0]

    async def ok(self, response):
        assert response.status_code < 300, response.text
        return response.json() if response.content else None

    async def post(self, url: str, **kw):
        return await self.ok(await self.api.post(url, **kw))

    async def model(self) -> dict:
        if self._model is None:
            m = await self.post("/api/models", json={"name": "thing"})
            m = await self.ok(await self.api.get(f"/api/models/{m['slug']}"))
            rid = m["current_revision"]["id"]
            up = await self.ok(
                await self.api.put(
                    "/api/uploads",
                    params={"model_id": m["id"], "revision_id": rid, "rel_path": "d/a.stl"},
                    content=_STL,
                )
            )
            self._model = {"id": m["id"], "slug": m["slug"], "rid": rid, "file": up}
        return self._model

    async def file_id(self) -> int:
        m = await self.model()
        q = text("SELECT id FROM files WHERE revision_id = :r ORDER BY id LIMIT 1")
        return (await self.db.execute(q, {"r": m["rid"]})).scalar_one()

    async def spool(self, **kw) -> Spool:
        kw.setdefault("created_by_user_id", self.owner.id)
        return await self.add(Spool(material_type="PLA", **kw))

    async def profile(self, kind=ProfileKind.PROCESS, name="Mine", **kw) -> SlicerProfile:
        kw.setdefault("source", ProfileSource.BUILTIN)
        kw.setdefault("data", {"name": name, "type": kind.value})
        return await self.add(
            SlicerProfile(kind=kind, name=name, created_by_user_id=self.owner.id, **kw)
        )

    async def recipe(self) -> PrintRecipe:
        pp = await self.profile(ProfileKind.PRINTER, "Machine")
        proc = await self.profile(ProfileKind.PROCESS, "Proc")
        return await self.add(
            PrintRecipe(
                name="R",
                printer_profile_id=pp.id,
                process_profile_id=proc.id,
                filament_profile_ids=[],
                bed_type="textured_plate",
                options={},
                fanout=Fanout.SINGLE,
                created_by_user_id=self.owner.id,
            )
        )

    async def nut(self) -> HardwareItem:
        spec = {"category": "nut", "style": "hex", "thread": "M3"}
        key = "nut|style=hex|thread=m3"
        return await self.add(HardwareItem(key=key, category="nut", spec=spec, name="Nut"))

    async def stock(self) -> HardwareStock:
        item = await self.nut()
        return await self.add(HardwareStock(user_id=self.owner.id, hardware_id=item.id, quantity=3))

    async def source(self) -> HardwareSource:
        item = await self.nut()
        return await self.add(
            HardwareSource(
                hardware_id=item.id,
                brand="Acme",
                maker_key="acme|",
                created_by_user_id=self.owner.id,
            )
        )

    async def project(self) -> Project:
        return await self.add(Project(name="P", created_by_user_id=self.owner.id))

    async def item(self) -> tuple[Project, ProjectItem]:
        p = await self.project()
        i = await self.add(ProjectItem(project_id=p.id, kind="purchased", name="screw"))
        return p, i

    async def attachment(self) -> tuple[int, int]:
        p = await self.project()
        out = await self.ok(
            await self.api.post(
                f"/api/projects/{p.id}/attachments", params={"filename": "a.txt"}, content=b"x"
            )
        )
        return p.id, out["id"]

    async def collection(self) -> FollowedCollection:
        return await self.add(
            FollowedCollection(
                site=ImportSite.PRINTABLES,
                list_id="1",
                kind="collection",
                title="C",
                mode=CollectionSyncMode.REVIEW,
                created_by_user_id=self.owner.id,
            )
        )

    async def pending(self) -> PendingImport:
        c = await self.collection()
        return await self.add(
            PendingImport(
                collection_id=c.id,
                site=ImportSite.PRINTABLES,
                external_id="5",
                title="x",
                url="https://www.printables.com/model/5",
            )
        )

    async def failed_import(self) -> Import:
        return await self.add(
            Import(
                url="https://www.printables.com/model/6",
                site=ImportSite.PRINTABLES,
                state=ImportState.FAILED,
                created_by_user_id=self.owner.id,
            )
        )

    async def note(self) -> int:
        m = await self.model()
        return (await self.post("/api/notes", json={"model_id": m["id"], "body": "n"}))["id"]

    async def print_row(self) -> int:
        m = await self.model()
        return (await self.post(f"/api/models/{m['id']}/prints", json={"result": "success"}))["id"]

    async def archive(self, **cols) -> int:
        job = await self.add(
            PrintJob(
                printer_id=self.printer.id,
                origin=PrintJobOrigin.EXTERNAL,
                subtask_name="j",
                state=PrintJobState.FINISHED,
                created_by_user_id=self.owner.id,
            )
        )
        arc = await self.add(
            PrintArchive(
                print_job_id=job.id,
                result=ArchiveResult.COMPLETED,
                fetch_state=ArchiveFetchState.DONE,
                created_by_user_id=self.owner.id,
                **cols,
            )
        )
        return arc.id

    async def entry(self) -> int:
        m = await self.model()
        return (await self.post("/api/queue", json={"model_id": m["id"]}))["id"]

    async def batch(self) -> int:
        m = await self.model()
        row = await self.add(
            PrintBatch(name="B", quantity=1, model_id=m["id"], created_by_user_id=self.owner.id)
        )
        return row.id

    async def slice_job(self) -> str:
        fid = await self.file_id()
        row = await self.add(
            SliceJob(id=uuid.uuid4(), file_id=fid, created_by_user_id=self.owner.id)
        )
        return str(row.id)

    async def job(self) -> str:
        m = await self.model()
        row = await self.add(
            Job(
                id=uuid.uuid4(),
                type="nothing",
                state="failed",
                subject_type="model",
                subject_id=m["id"],
            )
        )
        return str(row.id)

    async def trashed(self) -> int:
        m = await self.model()
        await self.ok(await self.api.delete(f"/api/models/{m['slug']}"))
        return m["id"]

    async def old_revision(self) -> dict:
        """The owner's model with its first revision no longer current."""
        m = await self.model()
        await self.ok(await self.api.post(f"/api/models/{m['id']}/revisions", json={}))
        return m

    async def location(self) -> StorageLocation:
        return await self.add(
            StorageLocation(name="Shelf", name_key="shelf", created_by_user_id=self.owner.id)
        )

    async def sensor(self) -> LocationHaSensor:
        loc = await self.location()
        return await self.add(
            LocationHaSensor(
                location_id=loc.id,
                name="t",
                entity_id="sensor.t",
                created_by_user_id=self.owner.id,
            )
        )

    async def key(self, *scopes: str) -> dict[str, str]:
        body = {"label": "k", "scopes": list(scopes)}
        r = await self.client.post("/api/settings/api-keys", json=body)
        assert r.status_code == 201, r.text
        return {"X-API-Key": r.json()["key"]}


Request = tuple[str, str, dict[str, Any]]
Build = Callable[[World], Awaitable[Request]]
CASES: dict[tuple[str, str], tuple[Build, dict]] = {}


def case(route: str, **expect):
    """``refused``: statuses the second member may get (``(200,)`` = bulk, skips).
    ``allowed``: statuses the owner and admin may get besides success."""

    def add(fn: Build) -> Build:
        method, path = route.split(" ", 1)
        CASES[(method, path)] = (fn, expect)
        return fn

    return add


def simple(route: str, item: str, url: Callable[[Any], str], **kw):
    expect = {k: kw.pop(k) for k in ("refused", "allowed") if k in kw}

    async def build(w: World) -> Request:
        return route.split(" ", 1)[0], url(await getattr(w, item)()), kw

    case(route, **expect)(build)


# -- models and files ---------------------------------------------------------

simple("DELETE /api/models/{slug}", "model", lambda m: f"/api/models/{m['slug']}")
simple(
    "PATCH /api/models/{slug}",
    "model",
    lambda m: f"/api/models/{m['slug']}",
    json={"description": "changed"},
)
simple(
    "POST /api/models/{slug}/redownload",
    "model",
    lambda m: f"/api/models/{m['slug']}/redownload",
    json={"mode": "replace"},
    allowed=(409, 422),  # no import source to fetch again
)
simple(
    "POST /api/models/{slug}/relocate",
    "model",
    lambda m: f"/api/models/{m['slug']}/relocate",
    json={"target_backend_id": 999, "mode": "move"},
    allowed=(404,),
)
simple(
    "POST /api/models/{model_id}/revisions",
    "model",
    lambda m: f"/api/models/{m['id']}/revisions",
    json={"name": "v2"},
)
simple(
    "POST /api/models/{model_id}/revisions/delete-older",
    "model",
    lambda m: f"/api/models/{m['id']}/revisions/delete-older",
)
simple(
    "PATCH /api/revisions/{revision_id}/assembly/colors",
    "model",
    lambda m: f"/api/revisions/{m['rid']}/assembly/colors",
    json={"colors": {"a": None}},
    allowed=(404,),  # no assembly
)
simple(
    "POST /api/models/{model_id}/tags",
    "model",
    lambda m: f"/api/models/{m['id']}/tags",
    json={"name": "new"},
)
simple(
    "PUT /api/models/{model_id}/tags",
    "model",
    lambda m: f"/api/models/{m['id']}/tags",
    json={"tag_ids": []},
)
simple(
    "PUT /api/models/{model_id}/files/tags",
    "model",
    lambda m: f"/api/models/{m['id']}/files/tags",
    json={"rel_path": "d/a.stl", "tag_ids": []},
)


@case("DELETE /api/models/{model_id}/tags/{name}")
async def _untag(w):
    m = await w.model()
    await w.post(f"/api/models/{m['id']}/tags", json={"name": "keep"})
    return "DELETE", f"/api/models/{m['id']}/tags/keep", {}


@case("POST /api/models/bulk")
async def _bulk(w):
    m = await w.model()
    return "POST", "/api/models/bulk", {"json": {"ids": [m["id"]], "add_tags": ["x"]}}


@case("POST /api/models/bulk-delete")
async def _bulk_delete(w):
    m = await w.model()
    return "POST", "/api/models/bulk-delete", {"json": {"ids": [m["id"]]}}


@case("POST /api/models/{slug}/cover")
async def _cover(w):
    m = await w.model()
    buf = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (8, 8)).save(buf, "PNG")
    return "POST", f"/api/models/{m['slug']}/cover", {"content": buf.getvalue()}


@case("POST /api/models/{model_id}/files/move")
async def _move_files(w):
    m, fid = await w.model(), await w.file_id()
    body = {"moves": [{"file_id": fid, "rel_path": "b.stl"}]}
    return "POST", f"/api/models/{m['id']}/files/move", {"json": body}


@case("POST /api/models/{slug}/combine")
async def _combine(w):
    m, fid = await w.model(), await w.file_id()
    body = {"items": [{"file_id": fid}], "bed": {"x_mm": 200, "y_mm": 200}}
    return "POST", f"/api/models/{m['slug']}/combine", {"json": body}


@case("POST /api/models/{slug}/orient")
async def _orient(w):
    m, fid = await w.model(), await w.file_id()
    return "POST", f"/api/models/{m['slug']}/orient", {"json": {"file_ids": [fid]}}


@case("POST /api/trash/restore")
async def _restore(w):
    return "POST", "/api/trash/restore", {"json": {"ids": [await w.trashed()]}}


@case("POST /api/trash/purge")
async def _purge(w):
    return "POST", "/api/trash/purge", {"json": {"ids": [await w.trashed()]}}


@case("DELETE /api/revisions/{revision_id}")
async def _delete_revision(w):
    m = await w.old_revision()
    return "DELETE", f"/api/revisions/{m['rid']}", {}


@case("POST /api/trash/revisions/restore")
async def _restore_revision(w):
    m = await w.old_revision()
    await w.ok(await w.api.delete(f"/api/revisions/{m['rid']}"))
    return "POST", "/api/trash/revisions/restore", {"json": {"ids": [m["rid"]]}}


@case("POST /api/trash/revisions/purge")
async def _purge_revision(w):
    m = await w.old_revision()
    await w.ok(await w.api.delete(f"/api/revisions/{m['rid']}"))
    return "POST", "/api/trash/revisions/purge", {"json": {"ids": [m["rid"]]}}


@case("PUT /api/files/{file_id}/design-source")
async def _design(w):
    return (
        "PUT",
        f"/api/files/{await w.file_id()}/design-source",
        {
            "json": {"tool": "cad"},
            "headers": {"If-None-Match": "*"},
        },
    )


simple("DELETE /api/files/{file_id}", "file_id", lambda f: f"/api/files/{f}")
simple(
    "PATCH /api/files/{file_id}", "file_id", lambda f: f"/api/files/{f}", json={"rel_path": "z.stl"}
)
simple(
    "POST /api/files/{file_id}/slice",
    "file_id",
    lambda f: f"/api/files/{f}/slice",
    json={},
    allowed=(409, 422),  # the slicer is off
)
simple("DELETE /api/slice-jobs/{job_id}", "slice_job", lambda j: f"/api/slice-jobs/{j}")
simple("POST /api/jobs/{job_id}/retry", "job", lambda j: f"/api/jobs/{j}/retry", allowed=(409,))


@case("PUT /api/uploads")
async def _upload(w):
    m = await w.model()
    params = {"model_id": m["id"], "revision_id": m["rid"], "rel_path": "new.stl"}
    return "PUT", "/api/uploads", {"params": params, "content": _STL + b"\n"}


@case("POST /api/reports/duplicates/resolve")
async def _duplicates(w):
    await w.model()
    fid = await w.file_id()
    other = await w.post("/api/models", json={"name": "copy"})
    detail = await w.ok(await w.api.get(f"/api/models/{other['slug']}"))
    await w.ok(
        await w.api.put(
            "/api/uploads",
            params={
                "model_id": other["id"],
                "revision_id": detail["current_revision"]["id"],
                "rel_path": "a.stl",
                "allow_duplicate": True,
            },
            content=_STL,
        )
    )
    digest = (await w.db.execute(text("SELECT blob_hash FROM files LIMIT 1"))).scalar_one()
    body = {"keep": [{"blob_hash": digest, "file_id": fid}]}
    return "POST", "/api/reports/duplicates/resolve", {"json": body}


@case("POST /api/storage/folders/move")
async def _folder(w):
    m = await w.model()
    path = (await w.db.execute(text("SELECT storage_path FROM files LIMIT 1"))).scalar_one()
    assert m
    src = path.rsplit("/", 1)[0]
    body = {"src": src, "dest": src.rsplit("/", 1)[0] + "/moved"}
    return "POST", "/api/storage/folders/move", {"json": body}


# -- notes, projects, collections, imports ------------------------------------

simple("PATCH /api/notes/{note_id}", "note", lambda n: f"/api/notes/{n}", json={"body": "changed"})
simple("DELETE /api/notes/{note_id}", "note", lambda n: f"/api/notes/{n}")
simple(
    "PATCH /api/projects/{project_id}",
    "project",
    lambda p: f"/api/projects/{p.id}",
    json={"name": "changed"},
)
simple("DELETE /api/projects/{project_id}", "project", lambda p: f"/api/projects/{p.id}")
simple(
    "POST /api/projects/{project_id}/items",
    "project",
    lambda p: f"/api/projects/{p.id}/items",
    json={"kind": "purchased", "name": "nut"},
)
simple(
    "PUT /api/projects/{project_id}/tags",
    "project",
    lambda p: f"/api/projects/{p.id}/tags",
    json={"tag_ids": []},
)
simple(
    "POST /api/projects/{project_id}/queue-remaining",
    "project",
    lambda p: f"/api/projects/{p.id}/queue-remaining",
    json={},
)
simple(
    "POST /api/projects/{project_id}/attachments",
    "project",
    lambda p: f"/api/projects/{p.id}/attachments",
    params={"filename": "b.txt"},
    content=b"y",
)
simple(
    "PATCH /api/projects/{project_id}/items/{item_id}",
    "item",
    lambda t: f"/api/projects/{t[0].id}/items/{t[1].id}",
    json={"quantity": 4},
)
simple(
    "DELETE /api/projects/{project_id}/items/{item_id}",
    "item",
    lambda t: f"/api/projects/{t[0].id}/items/{t[1].id}",
)
simple(
    "DELETE /api/projects/{project_id}/attachments/{attachment_id}",
    "attachment",
    lambda t: f"/api/projects/{t[0]}/attachments/{t[1]}",
)
simple(
    "PUT /api/projects/{project_id}/attachments/{attachment_id}/tags",
    "attachment",
    lambda t: f"/api/projects/{t[0]}/attachments/{t[1]}/tags",
    json={"tag_ids": []},
)


@case("POST /api/projects/{project_id}/models")
async def _project_models(w):
    p, m = await w.project(), await w.model()
    return "POST", f"/api/projects/{p.id}/models", {"json": {"model_ids": [m["id"]]}}


@case("POST /api/projects/{project_id}/archives")
async def _link(w):
    p, a = await w.project(), await w.archive()
    return "POST", f"/api/projects/{p.id}/archives", {"json": {"archive_ids": [a]}}


@case("POST /api/projects/{project_id}/archives/remove")
async def _unlink(w):
    p = await w.project()
    a = await w.archive(project_id=p.id)
    return "POST", f"/api/projects/{p.id}/archives/remove", {"json": {"archive_ids": [a]}}


simple(
    "PATCH /api/collections/{collection_id}",
    "collection",
    lambda c: f"/api/collections/{c.id}",
    json={"mode": "auto"},
)
simple(
    "DELETE /api/collections/{collection_id}", "collection", lambda c: f"/api/collections/{c.id}"
)
simple(
    "PUT /api/collections/{collection_id}/tags",
    "collection",
    lambda c: f"/api/collections/{c.id}/tags",
    json={"tag_ids": []},
)
simple(
    "DELETE /api/collections/pending/{pending_id}",
    "pending",
    lambda p: f"/api/collections/pending/{p.id}",
)


@case("POST /api/collections/pending/{pending_id}/approve")
async def _approve(w):
    p = await w.pending()
    return "POST", f"/api/collections/pending/{p.id}/approve", {}


simple(
    "POST /api/imports/{import_id}/retry", "failed_import", lambda i: f"/api/imports/{i.id}/retry"
)
simple(
    "POST /api/imports/{import_id}/dismiss",
    "failed_import",
    lambda i: f"/api/imports/{i.id}/dismiss",
)


@case("POST /api/imports/dismiss-failed", refused=(200,))  # acts on the caller's own only
async def _dismiss_failed(w):
    await w.failed_import()
    return "POST", "/api/imports/dismiss-failed", {}


# -- prints -------------------------------------------------------------------

simple(
    "PATCH /api/prints/{print_id}",
    "print_row",
    lambda p: f"/api/prints/{p}",
    json={"notes": "changed"},
)
simple("DELETE /api/prints/{print_id}", "print_row", lambda p: f"/api/prints/{p}")
simple(
    "PATCH /api/archives/{archive_id}",
    "archive",
    lambda a: f"/api/archives/{a}",
    json={"notes": "changed"},
)
simple(
    "PUT /api/archives/{archive_id}/tags",
    "archive",
    lambda a: f"/api/archives/{a}/tags",
    json={"tag_ids": []},
)
simple(
    "POST /api/archives/{archive_id}/verdict",
    "archive",
    lambda a: f"/api/archives/{a}/verdict",
    json={"verdict": "good"},
)
simple(
    "POST /api/archives/{archive_id}/photos",
    "archive",
    lambda a: f"/api/archives/{a}/photos",
    files={"file": ("p.png", b"not an image")},
    allowed=(415, 422),
)
simple(
    "POST /api/archives/{archive_id}/sources/link-model",
    "archive",
    lambda a: f"/api/archives/{a}/sources/link-model",
    allowed=(404,),
)
simple(
    "POST /api/archives/{archive_id}/timelapse/process",
    "archive",
    lambda a: f"/api/archives/{a}/timelapse/process",
    data={"speed": "2"},
    allowed=(404,),
    refused=(403, 404),
)
simple(
    "DELETE /api/archives/{archive_id}/photos/{filename}",
    "archive",
    lambda a: f"/api/archives/{a}/photos/x.png",
    allowed=(404,),
)
for _slot in ("source", "f3d"):
    _name = "a.3mf" if _slot == "source" else "a.f3d"
    simple(
        f"PUT /api/archives/{{archive_id}}/{_slot}",
        "archive",
        lambda a, s=_slot: f"/api/archives/{a}/{s}",
        files={"file": (_name, b"PK")},
        allowed=(415, 422),
    )
    simple(
        f"DELETE /api/archives/{{archive_id}}/{_slot}",
        "archive",
        lambda a, s=_slot: f"/api/archives/{a}/{s}",
        allowed=(404,),
    )


# -- queue ----------------------------------------------------------------------

simple(
    "POST /api/queue/{entry_id}/retry", "entry", lambda e: f"/api/queue/{e}/retry", allowed=(409,)
)
simple(
    "POST /api/queue/{entry_id}/cancel-slice",
    "entry",
    lambda e: f"/api/queue/{e}/cancel-slice",
    allowed=(409,),
)
simple(
    "POST /api/queue/{entry_id}/cancel-schedule",
    "entry",
    lambda e: f"/api/queue/{e}/cancel-schedule",
    allowed=(409,),
)
simple("DELETE /api/queue/{entry_id}", "entry", lambda e: f"/api/queue/{e}")
simple(
    "PATCH /api/queue/{entry_id}", "entry", lambda e: f"/api/queue/{e}", json={"manual_start": True}
)
# Without queue:review another person's batch doesn't exist for you.
simple(
    "PATCH /api/batches/{batch_id}",
    "batch",
    lambda b: f"/api/batches/{b}",
    json={"name": "changed"},
    refused=(404,),
)
simple("DELETE /api/batches/{batch_id}", "batch", lambda b: f"/api/batches/{b}", refused=(404,))
simple(
    "POST /api/batches/{batch_id}/dispatch",
    "batch",
    lambda b: f"/api/batches/{b}/dispatch",
    allowed=(409, 422),
    refused=(404,),
)
simple(
    "POST /api/batches/{batch_id}/ungroup",
    "batch",
    lambda b: f"/api/batches/{b}/ungroup",
    refused=(404,),
)


# -- spools ---------------------------------------------------------------------

simple(
    "PATCH /api/spools/{spool_id}",
    "spool",
    lambda s: f"/api/spools/{s.id}",
    json={"brand": "changed"},
)
simple("DELETE /api/spools/{spool_id}", "spool", lambda s: f"/api/spools/{s.id}")
simple(
    "POST /api/spools/{spool_id}/usage",
    "spool",
    lambda s: f"/api/spools/{s.id}/usage",
    json={"grams": 5},
)
simple(
    "PUT /api/spools/{spool_id}/suppliers",
    "spool",
    lambda s: f"/api/spools/{s.id}/suppliers",
    json=[],
)


async def _kprofiled(w) -> Spool:
    s = await w.spool()
    await w.add(
        SpoolKProfile(
            spool_id=s.id,
            printer_id=w.printer.id,
            extruder=0,
            nozzle_diameter=Decimal("0.4"),
            k_value=Decimal("0.02"),
        )
    )
    return s


@case("PUT /api/spools/{spool_id}/kprofiles")
async def _put_k(w):
    s = await _kprofiled(w)
    return "PUT", f"/api/spools/{s.id}/kprofiles", {"json": []}


@case("DELETE /api/spools/{spool_id}/kprofiles/{printer_id}")
async def _delete_k(w):
    s = await _kprofiled(w)
    return "DELETE", f"/api/spools/{s.id}/kprofiles/{w.printer.id}", {}


def _bulk_case(route: str, extra: dict, **spool):
    async def build(w):
        s = await w.spool(**spool)
        return "POST", route.split(" ")[1], {"json": {"ids": [s.id], **extra}}

    case(route, refused=(200,))(build)


_bulk_case("POST /api/spools/bulk-update", {"update": {"brand": "changed"}})
_bulk_case("POST /api/spools/bulk-delete", {})
_bulk_case("POST /api/spools/bulk-archive", {})
_bulk_case("POST /api/spools/bulk-restore", {}, archived_at=datetime(2026, 1, 1, tzinfo=UTC))


def _csv(spool_id: int) -> dict:
    body = f"id,material,brand,storage_location\n{spool_id},PLA,changed,New shelf\n"
    return {"file": ("s.csv", body.encode())}


@case("POST /api/spools/import", refused=(200,))
async def _import_csv(w):
    s = await w.spool()
    return "POST", "/api/spools/import", {"params": {"dry_run": False}, "files": _csv(s.id)}


@case("POST /api/spools/import/commit", refused=(410,))
async def _commit_csv(w):
    s = await w.spool()
    preview = await w.post("/api/spools/import", files=_csv(s.id))
    return "POST", "/api/spools/import/commit", {"json": {"token": preview["token"]}}


@case("POST /api/spoolman/link")
async def _link_sm(w):
    s = await w.spool()
    return "POST", "/api/spoolman/link", {"json": {"spool_id": s.id, "spoolman_id": 7}}


@case("POST /api/spoolman/unlink")
async def _unlink_sm(w):
    s = await w.spool(spoolman_id=7)
    return "POST", "/api/spoolman/unlink", {"json": {"spool_id": s.id}}


# -- slicing ----------------------------------------------------------------------

simple(
    "PATCH /api/profiles/{profile_id}",
    "profile",
    lambda p: f"/api/profiles/{p.id}",
    json={"name": "changed"},
)
simple("DELETE /api/profiles/{profile_id}", "profile", lambda p: f"/api/profiles/{p.id}")
simple(
    "PATCH /api/profiles/{profile_id}/settings",
    "profile",
    lambda p: f"/api/profiles/{p.id}/settings",
    json={"set": {"layer_height": "0.2"}},
)
simple(
    "PATCH /api/recipes/{recipe_id}",
    "recipe",
    lambda r: f"/api/recipes/{r.id}",
    json={"name": "changed"},
)
simple("DELETE /api/recipes/{recipe_id}", "recipe", lambda r: f"/api/recipes/{r.id}")


@case("POST /api/profiles/{profile_id}/history/{version}/restore")
async def _restore_profile(w):
    p = await w.profile(data={"name": "Mine", "layer_height": "0.2"})
    snap = slicer_history.snapshot(p) | {"data": {"name": "Mine", "layer_height": "0.3"}}
    await w.add(SlicerVersion(profile_id=p.id, version=1, snapshot=snap))
    return "POST", f"/api/profiles/{p.id}/history/1/restore", {}


@case("POST /api/recipes/{recipe_id}/history/{version}/restore")
async def _restore_recipe(w):
    r = await w.recipe()
    snap = slicer_history.snapshot(r) | {"name": "Older"}
    await w.add(SlicerVersion(recipe_id=r.id, version=1, snapshot=snap))
    return "POST", f"/api/recipes/{r.id}/history/1/restore", {}


async def _pipeline(w):
    r = await w.recipe()
    return await w.add(
        SlicerPipeline(name="L", recipe_id=r.id, steps=[], created_by_user_id=w.owner.id)
    )


@case("PATCH /api/slicer-pipelines/{pipeline_id}")
async def _patch_pipeline(w):
    p = await _pipeline(w)
    return "PATCH", f"/api/slicer-pipelines/{p.id}", {"json": {"name": "changed"}}


@case("DELETE /api/slicer-pipelines/{pipeline_id}")
async def _delete_pipeline(w):
    p = await _pipeline(w)
    return "DELETE", f"/api/slicer-pipelines/{p.id}", {}


@case("POST /api/profiles/import", refused=(200,))
async def _import_bundle(w):
    await w.profile(name="Fine", data={"name": "Fine", "layer_height": "0.2"})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "V.json",
            json.dumps({"name": "V", "process_list": [{"name": "Fine", "sub_path": "f.json"}]}),
        )
        z.writestr(
            "V/f.json",
            json.dumps(
                {"type": "process", "name": "Fine", "instantiation": "true", "layer_height": "0.3"}
            ),
        )
    return "POST", "/api/profiles/import", {"files": {"bundle": ("b.zip", buf.getvalue())}}


@pytest.fixture
def _cloud(monkeypatch):
    async def remote_list(db, settings, source):
        return [
            cloud_presets.RemotePreset(
                source="orca",
                preset_id="c1",
                name="Cloud",
                kind=ProfileKind.PROCESS,
                content={"name": "Cloud", "layer_height": "0.3"},
                updated_time="2",
            )
        ]

    monkeypatch.setattr("app.api.cloud_presets._remote_list", remote_list)


@case("POST /api/cloud-presets/{source}/sync", refused=(200,))
async def _sync(w):
    data = {"layer_height": "0.2"}
    await w.profile(
        name="Cloud",
        data=data,
        source=ProfileSource.IMPORT,
        cloud_source="orca",
        cloud_id="c1",
        cloud_hash="old",
        data_hash=cloud_presets.content_hash(data),
    )
    return "POST", "/api/cloud-presets/orca/sync", {"json": {"preset_ids": ["c1"]}}


# -- shared lists -----------------------------------------------------------------


async def _supplier(w):
    return await w.add(Supplier(name="S", name_key="s", created_by_user_id=w.owner.id))


async def _colour(w):
    return await w.add(
        ColorCatalogEntry(
            manufacturer="M", color_name="Red", hex="#FF0000", created_by_user_id=w.owner.id
        )
    )


async def _material(w):
    return await w.add(Material(name="PLA+"))


for _path, _make, _patch in (
    ("/api/suppliers/{supplier_id}", _supplier, {"name": "changed"}),
    ("/api/color-catalog/{entry_id}", _colour, {"color_name": "changed"}),
    ("/api/materials/{material_id}", _material, {"name": "changed"}),
    ("/api/storage-locations/{location_id}", World.location, {"name": "changed"}),
    ("/api/storage-locations/sensors/{sensor_id}", World.sensor, {"name": "changed"}),
):
    for _method, _kw in (("PATCH", {"json": _patch}), ("DELETE", {})):

        async def _build(w, make=_make, path=_path, method=_method, kw=_kw):
            row = await make(w)
            return method, path[: path.index("{")] + str(row.id), kw

        case(f"{_method} {_path}")(_build)


@case("PUT /api/spools/forecast/config")
async def _forecast(w):
    return "PUT", "/api/spools/forecast/config", {"json": {"lead_time_days": 9}}


@case("PUT /api/spools/forecast/sku")
async def _sku(w):
    await w.add(
        StockSkuSettings(material_type="PLA", brand="", color_key="", created_by_user_id=w.owner.id)
    )
    return "PUT", "/api/spools/forecast/sku", {"json": {"material": "PLA", "lead_time_days": 9}}


# -- API keys ---------------------------------------------------------------------


@case("PATCH /api/ext/v2/queue/{entry_id}")
async def _ext_move(w):
    e = await w.entry()
    h = await w.key("queue")
    return "PATCH", f"/api/ext/v2/queue/{e}", {"json": {"manual_start": True}, "headers": h}


@case("DELETE /api/ext/v2/queue/{entry_id}")
async def _ext_cancel(w):
    e = await w.entry()
    return "DELETE", f"/api/ext/v2/queue/{e}", {"headers": await w.key("queue")}


@case("POST /api/ext/v2/files/{file_id}/slice", allowed=(409, 422))
async def _ext_slice(w):
    f = await w.file_id()
    h = await w.key("queue")
    return "POST", f"/api/ext/v2/files/{f}/slice", {"json": {}, "headers": h}


@case("POST /api/ext/v2/models/{model_id}/revisions")
async def _ext_revision(w):
    m = await w.model()
    h = await w.key("upload")
    return "POST", f"/api/ext/v2/models/{m['id']}/revisions", {"json": {}, "headers": h}


@case("PUT /api/ext/v2/uploads")
async def _ext_upload(w):
    method, _, kw = await _upload(w)
    return method, "/api/ext/v2/uploads", {**kw, "headers": await w.key("upload")}


# The library API is the key owner's alone, admins included.
_STRICT = {"refused": (403, 404)}


@case("PATCH /api/ext/v2/library/models/{model_id}", **_STRICT)
async def _lib_patch(w):
    m = await w.model()
    h = {**await w.key("library"), "If-Match": '"v1"'}
    url = f"/api/ext/v2/library/models/{m['id']}"
    return "PATCH", url, {"json": {"description": "changed"}, "headers": h}


@case("POST /api/ext/v2/library/models/{model_id}/versions", **_STRICT)
async def _lib_version(w):
    m = await w.model()
    h = {**await w.key("library"), "If-None-Match": "*"}
    return (
        "POST",
        f"/api/ext/v2/library/models/{m['id']}/versions",
        {
            "json": {"base_version_id": m["rid"]},
            "headers": h,
        },
    )


@case("PUT /api/ext/v2/library/versions/{version_id}/files", **_STRICT)
async def _lib_upload(w):
    m = await w.model()
    h = {**await w.key("library"), "If-None-Match": "*"}
    url = f"/api/ext/v2/library/versions/{m['rid']}/files"
    return "PUT", url, {"params": {"path": "n.stl"}, "content": _STL + b"\n", "headers": h}


@case("PUT /api/ext/v2/library/files/{file_id}/design-source", **_STRICT)
async def _lib_design(w):
    f = await w.file_id()
    h = {**await w.key("library"), "If-None-Match": "*"}
    url = f"/api/ext/v2/library/files/{f}/design-source"
    return "PUT", url, {"json": {"tool": "cad"}, "headers": h}


@case("PUT /api/ext/v2/library/versions/{version_id}/assembly", **_STRICT)
async def _lib_assembly(w):
    m = await w.model()
    h = {**await w.key("library"), "If-None-Match": "*"}
    url = f"/api/ext/v2/library/versions/{m['rid']}/assembly"
    return "PUT", url, {"json": {"components": []}, "headers": h}


@case(
    "PATCH /api/ext/v2/library/versions/{version_id}/assembly/colors",
    refused=(403, 404),
    allowed=(404,),  # no assembly
)
async def _lib_colors(w):
    m = await w.model()
    url = f"/api/ext/v2/library/versions/{m['rid']}/assembly/colors"
    return "PATCH", url, {"json": {"colors": {"a": None}}, "headers": await w.key("library")}


@case("PUT /api/revisions/{revision_id}/guide")
async def _guide(w):
    m = await w.model()
    url = f"/api/revisions/{m['rid']}/guide"
    return "PUT", url, {"json": {}, "headers": {"If-None-Match": "*"}}


_OPS = {"operations": [{"op": "clear"}]}


@case("PATCH /api/revisions/{revision_id}/guide")
async def _guide_patch(w):
    m = await w.model()
    url = f"/api/revisions/{m['rid']}/guide"
    return "PATCH", url, {"json": _OPS, "headers": {"If-None-Match": "*"}}


async def _guided(w) -> int:
    """The owner's model with a guide; returns the version id."""
    m = await w.model()
    url = f"/api/revisions/{m['rid']}/guide"
    doc = {"tools": [{"id": "hex", "name": "Hex key"}]}
    await w.ok(await w.api.put(url, json=doc, headers={"If-None-Match": "*"}))
    return m["rid"]


async def _comment(w) -> str:
    url = f"/api/revisions/{await _guided(w)}/guide/comments"
    return f"/api/guide-comments/{(await w.post(url, json={'body': 'x'}))['id']}"


@case("PATCH /api/guide-comments/{comment_id}")
async def _comment_patch(w):
    return "PATCH", await _comment(w), {"json": {"resolved": True}}


@case("DELETE /api/guide-comments/{comment_id}")
async def _comment_delete(w):
    return "DELETE", await _comment(w), {}


@case("POST /api/projects/{project_id}/items/from-guide")
async def _from_guide(w):
    body = {"revision_id": await _guided(w)}
    return "POST", f"/api/projects/{(await w.project()).id}/items/from-guide", {"json": body}


@case("PATCH /api/ext/v2/library/versions/{version_id}/guide", **_STRICT)
async def _lib_guide_patch(w):
    m = await w.model()
    h = {**await w.key("library"), "If-None-Match": "*"}
    url = f"/api/ext/v2/library/versions/{m['rid']}/guide"
    return "PATCH", url, {"json": _OPS, "headers": h}


@case("PUT /api/ext/v2/library/versions/{version_id}/guide", **_STRICT)
async def _lib_guide(w):
    m = await w.model()
    h = {**await w.key("library"), "If-None-Match": "*"}
    url = f"/api/ext/v2/library/versions/{m['rid']}/guide"
    return "PUT", url, {"json": {}, "headers": h}


async def _hardware(w) -> HardwareItem:
    return await w.add(
        HardwareItem(
            key="nut|style=hex|thread=M99",
            category="nut",
            spec={"category": "nut", "style": "hex", "thread": "M99"},
            name="Nut, hex, M99",
            created_by_user_id=w.owner.id,
        )
    )


@case("PATCH /api/hardware/{hardware_id}")
async def _patch_hardware(w):
    return "PATCH", f"/api/hardware/{(await _hardware(w)).id}", {"json": {"notes": "x"}}


@case("DELETE /api/hardware/{hardware_id}")
async def _delete_hardware(w):
    return "DELETE", f"/api/hardware/{(await _hardware(w)).id}", {}


@case("POST /api/hardware/delete", refused=(200,))  # others' parts are kept
async def _delete_many_hardware(w):
    body = {"ids": [(await _hardware(w)).id]}
    # As the actor sees it: a delete takes the digest of its own preview.
    seen = await w.client.post("/api/hardware/delete", json=body | {"count": True})
    return "POST", "/api/hardware/delete", {"json": body | {"digest": seen.json()["digest"]}}


async def _file(w) -> tuple[int, int]:
    """``(entry, file)``: a file of the owner's entry."""
    item = await _hardware(w)
    await w.add(Blob(hash="c" * 64, size=1, kind="mesh", format="stl"))
    file = HardwareFile(hardware_id=item.id, blob_hash="c" * 64, name="a.stl", kind="cad", size=1)
    await w.add(file)
    return item.id, file.id


@case("DELETE /api/hardware/{hardware_id}/files/{file_id}")
async def _delete_file(w):
    item, file = await _file(w)
    return "DELETE", f"/api/hardware/{item}/files/{file}", {}


def _library_too(route: str, build, **expect) -> None:
    """``route`` under ``/api`` and, with the actor's key, under the library API."""
    case(f"{route.split()[0]} /api{route.split()[1]}", **expect)(build)

    async def lib(w):
        verb, url, kw = await build(w)
        headers = await w.key("library", "inventory")
        return verb, url.replace("/api/", "/api/ext/v2/library/", 1), {**kw, "headers": headers}

    case(f"{route.split()[0]} /api/ext/v2/library{route.split()[1]}", **expect)(lib)


async def _put_file(w):
    url = f"/api/hardware/{(await _hardware(w)).id}/files"
    return "PUT", url, {"params": {"name": "a.stl"}, "content": b"x"}


async def _pose(w):
    url = f"/api/hardware/{(await _hardware(w)).id}/cad"
    return "PATCH", url, {"json": {"seat": [0, 0, 1]}}


_library_too("PUT /hardware/{hardware_id}/files", _put_file)
_library_too("PATCH /hardware/{hardware_id}/cad", _pose, allowed=(409,))  # nothing converted


@case("PATCH /api/ext/v2/library/hardware/{hardware_id}")
async def _lib_patch_hardware(w):
    verb, url, kw = await _patch_hardware(w)
    headers = await w.key("library", "inventory")
    return verb, url.replace("/api/", "/api/ext/v2/library/"), {**kw, "headers": headers}


@case("DELETE /api/ext/v2/library/hardware/{hardware_id}")
async def _lib_delete_hardware(w):
    verb, url, kw = await _delete_hardware(w)
    headers = await w.key("library", "inventory")
    return verb, url.replace("/api/", "/api/ext/v2/library/"), {**kw, "headers": headers}


# -- the tests --------------------------------------------------------------------

# -- hardware stock and makers --------------------------------------------------

simple(
    "PATCH /api/hardware-stock/{stock_id}",
    "stock",
    lambda s: f"/api/hardware-stock/{s.id}",
    json={"add": 1},
)
simple("DELETE /api/hardware-stock/{stock_id}", "stock", lambda s: f"/api/hardware-stock/{s.id}")
simple(
    "PATCH /api/hardware/{hardware_id}/sources/{source_id}",
    "source",
    lambda s: f"/api/hardware/{s.hardware_id}/sources/{s.id}",
    json={"notes": "changed"},
)
simple(
    "DELETE /api/hardware/{hardware_id}/sources/{source_id}",
    "source",
    lambda s: f"/api/hardware/{s.hardware_id}/sources/{s.id}",
)

# -- hardware imports: private to who made them -----------------------------------


async def _import(w, state: str) -> int:
    row = HardwareImport(
        user_id=w.owner.id, state=state, filename="l.txt", columns={}, total=0, done=0
    )
    return (await w.add(row)).id


def _on_import(method: str, action: str, state: str, body: dict | None = None) -> None:
    async def build(w):
        url = f"/api/hardware/imports/{await _import(w, state)}{action}"
        return method, url, {} if body is None else {"json": body}

    case(f"{method} /api/hardware/imports/{{import_id}}{action}", refused=(404,))(build)
    if action in ("", "/undo"):
        return

    async def lib(w):
        verb, url, kw = await build(w)
        headers = await w.key("library", "inventory")
        return verb, url.replace("/api/", "/api/ext/v2/library/", 1), {**kw, "headers": headers}

    route = f"{method} /api/ext/v2/library/hardware/imports/{{import_id}}{action}"
    case(route, refused=(404,))(lib)


_on_import("PUT", "/mapping", "ready", {"columns": {}})
_on_import("POST", "/apply", "ready", {})
_on_import("POST", "/cancel", "reading")
_on_import("POST", "/resume", "cancelled")
_on_import("POST", "/undo", "done")
_on_import("DELETE", "", "ready")


@case("DELETE /api/hardware/mappings/{mapping_id}", refused=(404,))
async def _delete_mapping(w):
    row = await w.add(HardwareMapping(user_id=w.owner.id, name="m", mapping={}))
    return "DELETE", f"/api/hardware/mappings/{row.id}", {}


_MCP = {e for e in rules.entries("OWNED") if e[0] == "MCP"}
_OWNED = [e for e in rules.entries("OWNED") if e not in _MCP]
_SHARED = rules.entries("SHARED_ADMIN")
# The library API has no admin bypass.
# Also the upload plane: an ``upload`` key carries no admin right.
_NO_ADMIN = {e for e in _OWNED if e[1].startswith("/api/ext/v2/library/")} | {
    ("POST", "/api/ext/v2/models/{model_id}/revisions"),
    ("PUT", "/api/ext/v2/uploads"),
    ("DELETE", "/api/hardware/mappings/{mapping_id}"),  # one's own way of reading
}


def test_every_owned_route_has_a_case():
    assert set(_OWNED + _SHARED) == set(CASES)


async def _snapshot(db) -> dict[str, list[str]]:
    """Every row of every table, bar the request's own bookkeeping."""
    skip = ("audit_log", "sessions", "api_tokens", "api_keys")
    names = [t.name for t in Base.metadata.sorted_tables if t.name not in skip]
    # One round trip for all tables.
    query = " UNION ALL ".join(f"SELECT '{n}', t::text FROM \"{n}\" t" for n in names)
    out: dict[str, list[str]] = {n: [] for n in names}
    for name, row in await db.execute(text(f"{query} ORDER BY 1, 2")):
        out[name].append(row)
    await db.rollback()
    return out


def _unchanged(before: dict, after: dict) -> None:
    changed = {t: (before[t], after[t]) for t in before if before[t] != after[t]}
    assert not changed


@pytest.fixture
async def people(db_session, make_user, make_group, login_as, printer_row):
    owner, intruder = await make_user("member"), await make_user("member")
    # A queue reviewer may manage others' entries, so neither holds queue:review.
    perms = [p for p in PERMS if p not in ("admin", "queue:review")]
    await make_group(
        "all",
        permissions=perms,
        members=[owner, intruder],
        printer_access={printer_row.id: (True, True, False)},
    )
    admin = await make_user("admin")
    clients = {
        "owner": await login_as(owner),
        "intruder": await login_as(intruder),
        "admin": await login_as(admin),
    }
    return World(db_session, owner, clients["owner"], printer_row), clients


_RUNS = [
    (method, path, actor)
    for method, path in _OWNED + _SHARED
    for actor in ("intruder", "owner", "admin")
    # Shared lists: the member who added the row is refused like anyone else.
    if not (actor == "admin" and (method, path) in _NO_ADMIN)
]


@pytest.mark.parametrize("method,path,actor", _RUNS, ids=[f"{a} {m} {p}" for m, p, a in _RUNS])
async def test_access(people, db_session, _cloud, method, path, actor):
    w, clients = people
    build, expect = CASES[(method, path)]
    shared = (method, path) in _SHARED
    w.client = clients[actor]
    verb, url, kw = await build(w)
    refuse = actor == "intruder" or (shared and actor == "owner")
    if actor != "owner" and url.endswith("/import/commit"):
        pytest.skip("a preview token belongs to whoever uploaded the file")  # see below
    before = await _snapshot(db_session)
    r = await w.client.request(verb, url, **kw)
    if refuse:
        assert r.status_code in expect.get("refused", (403,)), r.text
        _unchanged(before, await _snapshot(db_session))
    else:
        assert r.status_code < 300 or r.status_code in expect.get("allowed", ()), r.text


async def test_commit_rechecks_ownership(people, db_session):
    """A spool that changed hands after the preview is left alone."""
    w, clients = people
    s = await w.spool()
    preview = await w.post("/api/spools/import", files=_csv(s.id))
    admin_id = (
        await db_session.execute(text("SELECT id FROM users WHERE role = 'admin'"))
    ).scalar_one()
    s.created_by_user_id = admin_id
    await db_session.commit()
    r = await w.post("/api/spools/import/commit", json={"token": preview["token"]})
    assert (r["updated"], r["skipped"]) == (0, 1)


@pytest.mark.parametrize("tool", sorted(name for _, name in _MCP))
async def test_mcp_write_tools_refuse_others(people, db_session, app, tool):  # noqa: F811
    w, clients = people
    m, fid = await w.model(), await w.file_id()
    spool = await w.spool()
    job = await w.add(SliceJob(file_id=fid, created_by_user_id=w.owner.id, via="key"))
    profile = await w.profile()
    entry = (await _hardware(w)).id
    w.client = clients["intruder"]
    hw = ("update_hardware", "get_hardware_cad_upload", "set_hardware_cad_pose")
    hw += ("apply_hardware_import",)
    imported = await _import(w, "ready")
    area = dict.fromkeys(hw, "inventory") | {
        "save_spool": "inventory",
        "start_slice": "slice",
        "cancel_slice": "slice",
    }
    area |= dict.fromkeys(("move_files", "copy_file", "set_cover"), "files")
    area["restore_version"] = "profiles"
    headers = await w.key(*{"library", area.get(tool, "library")})
    args = {
        "update_hardware": {"hardware_id": entry, "changes": {"notes": "x"}},
        "get_hardware_cad_upload": {"hardware_id": entry, "filename": "a.stl"},
        "set_hardware_cad_pose": {"hardware_id": entry, "pose": {"seat": [0, 0, 1]}},
        "apply_hardware_import": {"import_id": imported},
        "restore_version": {"kind": "profile", "id": profile.id, "version": 1},
        "save_spool": {"spool_id": spool.id, "spool": {"brand": "x"}},
        "start_slice": {"file_id": fid, "base": "file"},
        "cancel_slice": {"job_id": str(job.id)},
        "move_files": {"moves": [{"file_id": fid, "path": "stolen.stl"}]},
        "copy_file": {"file_id": fid, "path": "stolen.stl"},
        "set_cover": {"model_id": m["id"], "file_id": fid},
        "update_model": {"model_id": m["id"], "changes": {"description": "x"}},
        "create_version": {"model_id": m["id"], "new_version": {"base_version_id": m["rid"]}},
        "set_assembly": {
            "version_id": m["rid"],
            "assembly": {"components": []},
            "expected_version": 1,
        },
        "set_part_colors": {"version_id": m["rid"], "colors": {"a": None}},
        "update_assembly_guide": {
            "version_id": m["rid"],
            "changes": _OPS,
            "expected_version": 0,
        },
        "set_design_source": {
            "file_id": fid,
            "design_source": {"tool": "cad"},
            "expected_version": 0,
        },
    }[tool]
    before = await _snapshot(db_session)
    async with connect(app, headers) as client:
        assert tool in {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool(tool, args)
    assert result.is_error
    _unchanged(before, await _snapshot(db_session))
