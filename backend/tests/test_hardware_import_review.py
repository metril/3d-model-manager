"""Hardware imports: what a review of them found."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import time
import zipfile

import anyio
import pytest
from sqlalchemy import select, text

from app.models import HardwareImport, HardwareItem, HardwareStock, User
from app.services import hardware_typed
from app.services.hardware_import import kinds as pack_kinds
from app.services.hardware_import import readers, rows, run, safety
from app.services.hardware_import.safety import PackError
from tests.test_hardware_import import apply, catalogue, entries, upload, zipped
from tests.test_mcp import app  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

SCHEMA = "https://x/hardware-pack/1.0/profile.json"
ONE = b"M3x8 socket head\n"


def pack(name, tables, version="1.0.0", files=None, more=()):
    """``tables``: ``[(rows, primaryKey | None)]``."""
    resources = [
        {
            "name": f"t{i}",
            "type": "table",
            "part:role": "parts",
            "data": data,
            "schema": {
                "fields": [{"name": k} for k in {k: 1 for r in data for k in r}],
                **({"primaryKey": key} if key else {}),
            },
        }
        for i, (data, key) in enumerate(tables)
    ]
    descriptor = {"$schema": SCHEMA, "name": name, "version": version}
    descriptor["resources"] = resources + list(more)
    return zipped({"datapackage.json": json.dumps(descriptor), **(files or {})})


def screw(length, **more):
    return {"kind": "screw", "head": "socket", "thread": "M3", "length": length, **more}


def with_kind(name, kind):
    more = [{"name": "k", "part:role": "kinds", "data": {"kinds": [kind]}}]
    return pack(name, [([screw(8)], None)], more=more)


def thing(**more):
    base = {"id": "acme:thing", "version": 1, "title": "Thing", "name": "Thing[, {w}]"}
    return base | {"fields": [{"name": "w", "title": "W", "type": "number"}]} | more


async def undo(client, found) -> dict:
    r = await client.post(f"/api/hardware/imports/{found['id']}/undo")
    assert r.status_code == 200, r.text
    return (await client.get(f"/api/hardware/imports/{found['id']}")).json()


async def imported(client, data=ONE, name="l.txt", **select_) -> dict:
    return await apply(client, await upload(client, data, name), **select_)


async def stock(client) -> list:
    return (await client.get("/api/hardware-stock?page_size=200")).json()["items"]


async def names(client) -> list[str]:
    return sorted(i["name"] for i in await catalogue(client))


async def why(client, found) -> list[str]:
    return [k["why"] for r in await entries(client, found) for k in r["kept"]]


# -- 1: undo leaves what others made or changed -----------------------------


async def test_undo_keeps_another_persons_maker(authenticated_client, member_client):
    found = await imported(authenticated_client)
    theirs = b"Item,Maker,Part no\nM3x8 socket head screw,Bob,B1\n"
    await imported(member_client, theirs, "m.csv")
    done = await undo(authenticated_client, found)
    [item] = await catalogue(authenticated_client)
    assert [s["brand"] for s in item["sources"]] == ["Bob"]
    assert done["undo"]["kept"]["entries"] == 1 and done["undo"]["removed"]["entries"] == 0
    [left] = await entries(authenticated_client, found, kept=True)
    assert left["kept"][0]["hardware_id"] == item["id"] and left["kept"][0]["name"] == item["name"]
    assert "maker" in (await why(authenticated_client, found))[0]


@pytest.mark.parametrize("change", ["notes", "file"])
async def test_undo_keeps_what_was_changed(authenticated_client, change):
    client = authenticated_client
    found = await imported(client)
    [item] = await catalogue(client)
    if change == "notes":
        r = await client.patch(f"/api/hardware/{item['id']}", json={"notes": "my long notes"})
    else:
        r = await client.put(f"/api/hardware/{item['id']}/files?name=a.txt", content=b"a")
    assert r.status_code < 300, r.text
    done = await undo(client, found)
    assert len(await catalogue(client)) == 1
    assert done["undo"]["kept"]["entries"] == 1
    assert await why(client, found)


async def test_undo_keeps_a_changed_maker(authenticated_client):
    client = authenticated_client
    found = await imported(client, b"Item,Maker\nM3x8 socket head screw,Acme\n", "m.csv")
    [item] = await catalogue(client)
    source = item["sources"][0]["id"]
    r = await client.patch(f"/api/hardware/{item['id']}/sources/{source}", json={"notes": "n"})
    assert r.status_code == 200, r.text
    done = await undo(client, found)
    assert [len(i["sources"]) for i in await catalogue(client)] == [1]
    assert done["undo"]["kept"]["makers"] == 1


async def test_undo_takes_all_of_two_applies(authenticated_client):
    client = authenticated_client
    data = b"Item,Maker\nM3x8 socket head screw,A\nM3x8 socket head screw,B\n"
    found = await upload(client, data, "m.csv")
    await apply(client, found, rows=[2])
    await apply(client, found, rows=[1])
    done = await undo(client, found)
    assert await catalogue(client) == [] and done["undo"]["removed"]["makers"] == 2, done


# -- 5: undo and stock ------------------------------------------------------


async def test_undo_takes_back_its_stock(authenticated_client):
    client = authenticated_client
    data = b"M3x8 socket head, 5\nM4x10 button head, 7\n"
    found = await imported(client, data, stock=True)
    assert len(await stock(client)) == 2
    done = await undo(client, found)
    assert await stock(client) == [] and await catalogue(client) == []
    assert done["undo"]["removed"] == {"entries": 2, "makers": 0, "stock": 2}


async def test_undo_leaves_a_changed_amount(authenticated_client, db_session):
    client = authenticated_client
    found = await imported(client, b"M3x8 socket head, 5\n", stock=True)
    await db_session.execute(text("update hardware_stock set quantity = 2"))
    await db_session.commit()
    done = await undo(client, found)
    assert len(await catalogue(client)) == 1 and len(await stock(client)) == 1
    assert done["undo"]["kept"] == {"entries": 1, "makers": 0, "stock": 1}
    assert "stock" in (await why(client, found))[0]


# -- 15: two lines of one part, reindex, ids --------------------------------


async def test_two_lines_of_a_part_add_up(authenticated_client, db_session, monkeypatch):
    monkeypatch.setattr(run, "APPLY_BATCH", 1)
    client = authenticated_client
    found = await upload(client, b"M3x8 socket head, 100\nM3x8 socket head, 50\n", "l.txt")
    second = (await entries(client, found))[1]
    assert "add up" in second["reason"], second
    await apply(client, found, stock=True)
    assert [float(q) for q in await db_session.scalars(select(HardwareStock.quantity))] == [150]
    await undo(client, found)
    assert await stock(client) == []


async def test_search_after_undoing_a_maker(authenticated_client):
    client = authenticated_client
    await imported(client)
    found = await imported(client, b"Item,Maker\nM3x8 socket head screw,Zorblax\n", "m.csv")
    await undo(client, found)
    assert (await client.get("/api/hardware?q=Zorblax")).json()["total"] == 0


@pytest.mark.parametrize(
    "path,body",
    [
        ("apply", {"rows": [2**40]}),
        ("apply", {"exclude": [2**40]}),
        ("apply", {"take": [2**70]}),
        ("export", {"ids": [2**70]}),
    ],
)
async def test_ids_out_of_range(authenticated_client, path, body):
    client = authenticated_client
    found = await upload(client, ONE, "l.txt")
    url = (
        f"/api/hardware/imports/{found['id']}/apply" if path == "apply" else "/api/hardware/export"
    )
    assert (await client.post(url, json=body)).status_code == 422


async def test_ids_out_of_range_in_the_address(authenticated_client):
    assert (await authenticated_client.get(f"/api/hardware/imports/{2**70}")).status_code == 422
    assert (await authenticated_client.get(f"/api/hardware/export?ids={2**70}")).status_code == 422


async def test_old_temp_folders_are_swept(data_dir):
    from app.config import get_settings
    from app.tasks import hardware_import as task

    old = run.folder(get_settings()) / "tmpdead"
    old.mkdir(parents=True)
    (old / "x").write_bytes(b"x")
    os.utime(old, (0, 0))
    fresh = old.with_name("tmplive")
    fresh.mkdir()
    await anyio.to_thread.run_sync(task.sweep)
    assert not old.exists() and fresh.exists()


# -- 8, 9, 10, 11, 12: the import's states ----------------------------------


async def test_changed_ticks_during_an_apply(authenticated_client, monkeypatch):
    from app.tasks import hardware_import as task

    client = authenticated_client
    monkeypatch.setattr(run, "APPLY_BATCH", 2)
    data = b"".join(b"M3x%d socket head\n" % n for n in range(4, 16))
    found = await upload(client, data, "l.txt")
    queue = task.queue
    monkeypatch.setattr(task, "queue", lambda i: None)
    await apply(client, found, rows=[5, 6, 7, 8])
    real, calls = run._progress, []

    def progress(*args):
        real(*args)
        calls.append(1)
        if len(calls) == 1:

            async def again():
                await client.post(f"/api/hardware/imports/{found['id']}/cancel")
                await apply(client, found)

            anyio.from_thread.run(again)

    monkeypatch.setattr(run, "_progress", progress)
    await anyio.to_thread.run_sync(task.run_import, found["id"])
    got = (await client.get(f"/api/hardware/imports/{found['id']}")).json()
    assert (got["state"], got["done"], len(await catalogue(client))) == ("done", 12, 12), got
    monkeypatch.setattr(task, "queue", queue)


async def test_a_stopped_undo_goes_on(authenticated_client, monkeypatch):
    from app.tasks import hardware_import as task

    client = authenticated_client
    found = await imported(client, b"M3x8 socket head\nM3x10 socket head\n")
    url = f"/api/hardware/imports/{found['id']}"
    queue = task.queue
    monkeypatch.setattr(task, "queue", lambda i: None)
    assert (await client.post(f"{url}/undo")).json()["phase"] == "undoing"
    stopped = (await client.post(f"{url}/cancel")).json()
    assert (stopped["state"], stopped["phase"]) == ("cancelled", "undoing")
    r = await client.post(f"{url}/apply", json={})
    assert r.status_code == 409 and r.json()["code"] == "undoing", r.text
    monkeypatch.setattr(task, "queue", queue)
    assert (await client.post(f"{url}/resume")).json()["state"] == "undone"
    assert await catalogue(client) == []


async def test_no_new_reading_after_a_row_is_applied(authenticated_client, db_session):
    client = authenticated_client
    found = await imported(client)
    await db_session.execute(text("update hardware_imports set state = 'failed'"))
    await db_session.commit()
    r = await client.put(f"/api/hardware/imports/{found['id']}/mapping", json={"columns": {}})
    assert r.status_code == 409 and r.json()["code"] == "applied", r.text
    await undo(client, found)
    assert await catalogue(client) == []


async def test_a_repeated_primary_key_is_refused(authenticated_client):
    client = authenticated_client
    data = [screw(n, id="a", brand="A", part_number=str(n)) for n in (8, 10)]
    found = await upload(client, pack("p", [(data, ["id"])]), "p.zip")
    first, second = await entries(client, found)
    assert (first["status"], second["status"]) == ("new", "refused"), second
    assert "earlier row" in second["reason"]


@pytest.mark.parametrize("lost", ["inactive", "permission"])
async def test_an_account_that_may_no_longer_add(
    authenticated_client, member_client, db_session, monkeypatch, lost
):
    from app.tasks import hardware_import as task

    found = await upload(member_client, ONE, "l.txt")
    queue = task.queue
    monkeypatch.setattr(task, "queue", lambda i: None)
    await apply(member_client, found)
    user = await db_session.scalar(
        select(User).join(HardwareImport, HardwareImport.user_id == User.id)
    )
    if lost == "inactive":
        user.is_active = False
    else:
        user.role = "viewer"
    await db_session.commit()
    monkeypatch.setattr(task, "queue", queue)
    await anyio.to_thread.run_sync(task.run_import, found["id"])
    row = await db_session.get(HardwareImport, found["id"], populate_existing=True)
    assert row.state == "failed" and "no longer" in row.error, (row.state, row.error)
    assert list(await db_session.scalars(select(HardwareItem))) == []


# -- 4: kinds of packs ------------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        {"fields": [{"name": "w", "title": "W", "type": "number", "aliases": 5}]},
        {"fields": [{"name": "w", "type": "number"}]},
        {"name": 5},
        {"plural": 7},
        {"standard": 3},
        {"aliases": "screw"},
        {"interchangeable": 4},
    ],
)
async def test_a_broken_kind_breaks_nothing(authenticated_client, member_client, broken):
    found = await upload(member_client, with_kind("acme", thing(**broken)), "p.zip")
    assert found["state"] == "ready" and any("acme:thing" in n for n in found["notes"]), found
    await apply(member_client, found)
    listed = await upload(authenticated_client, b"Item,Length\nM3 socket head screw,8\n", "l.csv")
    assert listed["state"] == "ready" and listed["counts"]["refused"] == 0, listed


async def test_an_installed_broken_kind_is_skipped(authenticated_client, db_session):
    await db_session.execute(
        text(
            "insert into hardware_kinds (id, version, pack, definition) values "
            """('bad:kind', 1, 'bad', '{"id": "bad:kind", "fields": 5}')"""
        )
    )
    await db_session.commit()
    found = await upload(authenticated_client, ONE, "l.txt")
    assert found["state"] == "ready" and any("bad:kind" in n for n in found["notes"]), found


async def test_the_apps_kinds_win_in_free_text(authenticated_client, member_client):
    kind = thing(aliases=["socket head screw", "gizmo"])
    await imported(member_client, with_kind("acme", kind), "p.zip")
    data = b"M3x8 socket head screw\ngizmo 4\n"
    found = await upload(authenticated_client, data, "l.txt")
    first, second = [r["kind"] for r in await entries(authenticated_client, found)]
    assert (first, second) == ("screw", "gizmo 4"), "a free part: not another pack's kind"
    # named, or in an import of that pack, its words count
    named = await upload(authenticated_client, b"Item,Kind,W\nx,gizmo,4\n", "n.csv")
    assert (await entries(authenticated_client, named))[0]["kind"] == "acme:thing"
    own = pack("acme", [([{"text": "gizmo 4"}], None)], version="1.0.1")
    own = await upload(authenticated_client, own, "o.zip")
    assert (await entries(authenticated_client, own))[0]["kind"] == "acme:thing"


async def test_admin_removes_an_unused_pack_kind(authenticated_client, member_client):
    await imported(member_client, with_kind("acme", thing()), "p.zip")
    url = "/api/hardware/pack-kinds/acme:thing"
    assert (await member_client.delete(url)).status_code == 403
    assert (await authenticated_client.delete(url)).status_code == 204
    assert (await authenticated_client.delete(url)).status_code == 404


async def test_a_used_pack_kind_stays(authenticated_client):
    part = pack(
        "acme",
        [([{"kind": "acme:thing", "w": 4}], None)],
        more=[{"name": "k", "part:role": "kinds", "data": {"kinds": [thing()]}}],
    )
    await imported(authenticated_client, part, "p.zip")
    r = await authenticated_client.delete("/api/hardware/pack-kinds/acme:thing")
    assert r.status_code == 409 and r.json()["code"] == "in_use", r.text


# -- 7, 14: export ----------------------------------------------------------


async def test_two_packs_with_the_same_file_name(authenticated_client):
    client = authenticated_client
    for name, length in (("one", 8), ("two", 10)):
        data = pack(name, [([screw(length)], None)], files={"README.md": f"hi {name}"},
                    more=[{"name": "readme", "path": "README.md"}])  # fmt: skip
        await imported(client, data, "p.zip")
    out = (await client.get("/api/hardware/export")).content
    assert len(set(zipfile.ZipFile(io.BytesIO(out)).namelist())) == len(
        zipfile.ZipFile(io.BytesIO(out)).namelist()
    )
    again = await upload(client, out, "e.zip")
    assert again["state"] == "ready", again


async def test_incoming_kept_data_is_dropped(authenticated_client):
    client = authenticated_client
    data = pack("k", [([screw(8)], None)], more=[{"name": "r", "part:kept": "AAAA"}])
    await imported(client, data, "p.zip")
    r = await client.get("/api/hardware/export")
    assert r.status_code == 200


def content(data: bytes) -> dict:
    """What an export says, without the ids its names are made of."""
    zf = zipfile.ZipFile(io.BytesIO(data))
    descriptor = json.loads(zf.read("datapackage.json"))
    out: dict = {"rows": [], "files": [], "other": []}
    for r in descriptor.pop("resources"):
        if r.get("part:role") == "parts":
            for row in csv.DictReader(io.StringIO(zf.read(r["path"]).decode())):
                for k in list(row):
                    if k.endswith(("cad", "files")) and row[k]:
                        row[k] = ";".join(sorted(p.rsplit("/", 1)[1] for p in row[k].split(";")))
                out["rows"].append(sorted((k, v) for k, v in row.items() if v))
        elif r.get("part:role") == "file":
            out["files"].append((r["path"].rsplit("/", 1)[1], r["hash"]))
        else:
            out["other"].append((r.get("path"), zf.read(r["path"]) if "path" in r else None))
    return {k: sorted(v, key=repr) for k, v in out.items()} | {"package": descriptor}


async def test_export_into_an_empty_app(authenticated_client, db_session):
    client = authenticated_client
    for name, length in (("one", 8), ("two", 10)):
        data = pack(name, [([screw(length, notes="=1+1")], None)],
                    files={"README.md": f"hi {name}"},
                    more=[{"name": "readme", "path": "README.md"}])  # fmt: skip
        await imported(client, data, "p.zip")
    await imported(client, b'Item,"=HYPERLINK(""x"")"\nM4x8 socket head screw,y\n', "p.csv")
    await imported(client, b"1/4-20 x 1 1/2 socket head screw\n")
    first = (await client.get("/api/hardware/export")).content
    header = zipfile.ZipFile(io.BytesIO(first))
    for name in header.namelist():
        if name.endswith(".csv"):
            top = next(csv.reader(io.StringIO(header.read(name).decode())))
            assert not any(cell.startswith(("=", "+", "-", "@")) for cell in top), top
    for table in ("hardware_items", "hardware_packs", "hardware_imports"):
        await db_session.execute(text(f"delete from {table}"))
    await db_session.commit()
    found = await upload(client, first, "e.zip")
    assert found["counts"]["refused"] == 0, await entries(client, found)
    await apply(client, found)
    assert content((await client.get("/api/hardware/export")).content) == content(first)


# -- 2, 3: headings and typed sizes -----------------------------------------


def read_rows(data: str, name: str = "a.csv", tmp_path=None) -> list:
    path = tmp_path / name
    path.write_text(data)
    package = readers.read(path, name)
    reader = rows.Reader(pack_kinds.app_kinds())
    table = package.tables[0]
    return [reader.read(table, {}, safety.clean(raw)) for raw in table.rows()]


def key(found) -> str | None:
    return found.candidate and found.candidate["key"]


INCH = "screw|head=socket|length=19.05|thread=1/4-20"


@pytest.mark.parametrize(
    "heading",
    ["Length (in)", "Length (inches)", 'Length (")', "Length (in.)", "Length in", "Length, in",
     "Length inch", "Length/in", "Length [inch]", "Length (IN)", "Length_in", "Length (Zoll)",
     "Length (inch.)", "Length, inches", "Length (″)"],
)  # fmt: skip
def test_inch_headings(tmp_path, heading):
    cell = '"' + heading.replace('"', '""') + '"'
    data = f"Item,Thread,{cell}\nSocket head screw,1/4-20,0.75\n"
    [found] = read_rows(data, tmp_path=tmp_path)
    assert key(found) == INCH, (found.reason, found.candidate)


@pytest.mark.parametrize("heading", ["Length (mm)", "Length (millimetres)", "Length, mm"])
def test_mm_headings(tmp_path, heading):
    [found] = read_rows(f'Item,Thread,"{heading}"\nSocket head screw,M3,8\n', tmp_path=tmp_path)
    assert key(found) == "screw|head=socket|length=8|thread=m3", found.reason


def test_a_unit_not_understood_is_asked(tmp_path):
    [found] = read_rows("Item,Thread,Length (mil)\nSocket head screw,M3,80\n", tmp_path=tmp_path)
    assert found.candidate is None and "mil" in found.reason, found.candidate


@pytest.mark.parametrize(
    "cells,length",
    [("1/4-20,3/4", 19.05), ("1/4-20,1 1/2", 38.1), ("1/4-20,1-1/2", 38.1),
     ('1/4-20,"1-1/2"""', 38.1), ("1/4-20,1", 25.4), ("M3,8", 8), ('M3,"2,5"', 2.5)],
)  # fmt: skip
def test_typed_cells(tmp_path, cells, length):
    [found] = read_rows(f"Item,Thread,Length\nSocket head screw,{cells}\n", tmp_path=tmp_path)
    assert found.candidate, found.reason
    assert found.candidate["spec"]["length"] == length


@pytest.mark.parametrize("cells", ["M3,3/4", "1/4-20,19.05", 'M3,"1,000"'])
def test_cells_that_could_be_two_things(tmp_path, cells):
    [found] = read_rows(f"Item,Thread,Length\nSocket head screw,{cells}\n", tmp_path=tmp_path)
    assert found.candidate is None, found.candidate


TEXTS = [
    f"{thread} x {length} {head} screw"
    for thread in ("1/4-20", "#8-32", "10-24")
    for length in ("1/2", "3/4", "1", "1-1/2", "1 1/2", '1-1/2"', "1/2 in")
    for head in ("socket head", "button head")
]
TEXTS += [
    f"{thread}x{length} {head}"
    for thread in ("M2,5", "M2.5", "M3", "M8")
    for length in ("8", "12,5", "12.5", "20mm")
    for head in ("socket head", "countersunk")
]
TEXTS += ["disc magnet 10x2,5", "dowel pin 3x16", "M3 x 0,5 x 8 socket head", "M5x0,8x16 shcs"]
TEXTS += ["heat set insert M3 x 5,7 x 4,6", "M3x8 socket head, black oxide"]


def test_the_same_text_is_the_same_part(tmp_path):
    from app.schemas.hardware import HardwareEntryIn
    from app.services import hardware

    wrong = []
    for n, typed in enumerate(TEXTS):
        spec = hardware_typed.read(typed)[0]
        if spec is None:
            wrong.append((typed, "typed: not sure", hardware_typed.read(typed)[1]))
            continue
        want = hardware.build(HardwareEntryIn.model_validate({"spec": spec}).spec)["key"]
        cell = '"' + typed.replace('"', '""') + '"'
        [column] = read_rows(f"Item\n{cell}\n", f"{n}.csv", tmp_path)
        [line] = read_rows(f"{typed}, 5\n", f"{n}.txt", tmp_path)
        for where, found in (("list", column), ("lines", line)):
            if key(found) != want:
                wrong.append((typed, where, want, key(found) or found.reason))
        if line.candidate and line.candidate["quantity"] != 5:
            wrong.append((typed, "quantity", line.candidate["quantity"]))
    assert wrong == []


@pytest.mark.parametrize("typed", ["M3x8,10 socket head", "M3x1,000 socket head"])
def test_a_comma_that_could_be_two_things(typed):
    assert hardware_typed.read(typed)[0] is None


# -- 6: hostile files -------------------------------------------------------

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def book(sheet: str) -> bytes:
    xml = f"<worksheet {NS}>{sheet}</worksheet>"
    return zipped({"xl/workbook.xml": "<x/>", "xl/worksheets/sheet1.xml": xml})


@pytest.mark.parametrize(
    "sheet",
    [
        "<row>" + "<c/>" * 100_000 + "</row>",
        "<row>" + "<c><v>1</v></c>" * 20_000 + "</row>",
        "<a>" * 100_000,
        "<row><c>" + "<is/>" * 200_000 + "</c></row>",
    ],
)
def test_a_workbook_that_would_fill_the_memory(tmp_path, sheet):
    path = tmp_path / "a.xlsx"
    path.write_bytes(book(sheet))
    with pytest.raises(PackError):
        list(readers.read(path, "a.xlsx").tables[0].rows())


@pytest.mark.parametrize(
    "name,data",
    [
        ("a.txt", "a" + " " * 200_000 + "b\n"),
        ("a.txt", "a" + "\t" * 200_000 + "b\n"),
        ("a.csv", "Item\n" + "1" * 200_000 + "\n"),
        ("a.csv", "Item,Length\nM3 socket head screw," + "1" * 200_000 + "x\n"),
        ("a.csv", "Item,Size\nclip," + "1 " * 100_000 + "\n"),
        ("a.txt", "M" + "3" * 200_000 + "\n"),
    ],
    ids=["spaces", "tabs", "digits", "cell", "size", "thread"],
)
def test_long_runs_are_read_quickly(tmp_path, name, data):
    started = time.monotonic()
    with contextlib.suppress(PackError):  # refused is as good, when it is quick
        read_rows(data, name, tmp_path)
    assert time.monotonic() - started < 3


# -- names: inches beside an inch thread, a bearing's size -------------------


@pytest.mark.parametrize(
    "kind,more,name",
    [
        ("screw", screw(4.7625, thread="#4-40"), 'Screw, socket head, #4-40 x 3/16"'),
        ("screw", screw(38.1, thread="1/4-20"), 'Screw, socket head, 1/4-20 x 1 1/2"'),
        ("screw", screw(25.4, thread="1/4-20"), 'Screw, socket head, 1/4-20 x 1"'),
        ("screw", screw(20, thread="1/4-20"), "Screw, socket head, 1/4-20 x 20 mm"),
        ("screw", screw(8), "Screw, socket head, M3 x 8"),
        ("bearing", {"code": "688", "bore": 8, "outside_diameter": 16, "width": 4},
         "Bearing 688, 8 x 16 x 4"),
    ],
)  # fmt: skip
def test_names(kind, more, name):
    from app.schemas.hardware import HardwareEntryIn
    from app.services import hardware

    spec = {**more, "category": kind}
    spec.pop("kind", None)
    built = hardware.build(HardwareEntryIn.model_validate({"spec": spec}).spec)
    assert built["name"] == name
    of = pack_kinds.app_kinds()[kind]
    assert of.name(of.read(built["spec"])) == name


async def test_inch_parts_are_found_both_ways_and_in_order(authenticated_client):
    client = authenticated_client
    lengths = ("1", "3/16", "1 1/2", "1/2", "3/4")
    data = "".join(f"1/4-20 x {n} socket head screw\n" for n in lengths)
    await imported(client, data.encode())
    order = [i["name"].split(" x ")[1] for i in await catalogue(client)]
    assert order == ['3/16"', '1/2"', '3/4"', '1"', '1 1/2"']
    for q, want in (("3/16", '3/16"'), ("4.7625", '3/16"'), ('1/4-20 x 1 1/2"', '1 1/2"'),
                    ("1/4-20 x 3/4", '3/4"'), ("1/4-20 38.1", '1 1/2"')):  # fmt: skip
        found = (await client.get("/api/hardware", params={"q": q})).json()["items"]
        assert found and found[0]["name"].endswith(want), (q, [i["name"] for i in found])


async def test_every_change_of_state_is_announced(authenticated_client, monkeypatch):
    from app.services import events
    from app.tasks import hardware_import as task

    client = authenticated_client
    found = await upload(client, ONE, "l.txt")
    url = f"/api/hardware/imports/{found['id']}"
    said: list[str] = []

    async def publish(redis_url, payload):
        if payload["type"] == "hardware_import.updated":
            said.append(payload["state"])

    monkeypatch.setattr(events, "publish_event", publish)
    monkeypatch.setattr(task, "queue", lambda i: None)
    await apply(client, found)
    for action in ("cancel", "resume", "cancel", "undo"):
        assert (await client.post(f"{url}/{action}")).status_code == 200, action
    await client.post(f"{url}/cancel")
    await client.put(f"{url}/mapping", json={"columns": {}})
    await client.post(f"{url}/cancel")
    assert (await client.delete(url)).status_code == 204
    assert said[:4] == ["applying", "cancelled", "applying", "cancelled"], said
    assert said[4:] == ["undoing", "cancelled", "reading", "cancelled", "deleted"], said


# -- also: large answers, many CAD files ------------------------------------


async def test_mcp_answers_stay_small(app, authenticated_client):  # noqa: F811
    from tests.test_mcp import call, connect

    long = "word " * 400
    rows_ = [screw(n, notes=long, **{f"column {i}": long for i in range(80)}) for n in range(4, 54)]
    r = await authenticated_client.post(
        "/api/settings/api-keys", json={"label": "k", "scopes": ["library", "inventory"]}
    )
    async with connect(app, {"X-API-Key": r.json()["key"]}) as client:
        data = pack("big", [(rows_, None)])
        found = await upload(authenticated_client, data, "p.zip")
        await apply(authenticated_client, found)
        again = [dict(row, notes="other " + long) for row in rows_]
        other = await upload(authenticated_client, pack("big", [(again, None)]), "p.zip")
        got, error = await call(client, "get_hardware_import", import_id=other["id"])
        assert not error
    assert len(json.dumps(got)) < 30_000, len(json.dumps(got))


async def test_an_imports_cad_files_take_turns(authenticated_client, monkeypatch):
    import trimesh

    from app.tasks import assembly_views

    queued: list = []
    monkeypatch.setattr(
        assembly_views.convert_import_cad, "apply_async", lambda args: queued.append(args)
    )
    monkeypatch.setattr(
        assembly_views.convert_hardware_cad, "apply_async", lambda args: pytest.fail("flooded")
    )
    files = {
        f"{n}.stl": trimesh.creation.box((3, 3, n)).export(file_type="stl") for n in (8, 10, 12)
    }
    data = pack("cad", [([screw(n, cad=f"{n}.stl") for n in (8, 10, 12)], None)], files=files)
    found = await imported(authenticated_client, data, "p.zip")
    assert queued == [[found["id"]]]
    await anyio.to_thread.run_sync(assembly_views.requeue_hardware_cad)
    assert queued == [[found["id"]]]
    for turn in range(1, 4):  # one file a turn, then to the end of the queue
        await anyio.to_thread.run_sync(assembly_views.convert_import_cad, found["id"])
        states = [i["cad"]["state"] for i in await catalogue(authenticated_client)]
        assert states.count("ready") == turn and len(queued) == turn + 1, states


# -- last check: undo and the pack's note -----------------------------------


async def _note(db) -> tuple | None:
    stmt = text("select version, descriptor->>'title' from hardware_packs where name = 'p'")
    row = (await db.execute(stmt)).first()
    return row and tuple(row)


async def test_undo_takes_back_the_packs_note(authenticated_client, db_session):
    client = authenticated_client
    one = pack("p", [([screw(8)], None)])
    two = pack("p", [([screw(8), screw(10)], None)], version="1.1.0")
    first = await imported(client, one, "a.zip")
    second = await imported(client, two, "b.zip")
    assert (await _note(db_session))[0] == "1.1.0"
    await undo(client, second)
    assert (await _note(db_session))[0] == "1.0.0"
    await undo(client, first)
    assert await _note(db_session) is None


async def test_undo_of_the_older_import_first(authenticated_client, db_session):
    client = authenticated_client
    first = await imported(client, pack("p", [([screw(8)], None)]), "a.zip")
    two = pack("p", [([screw(10)], None)], version="1.1.0")
    second = await imported(client, two, "b.zip")
    await undo(client, first)
    assert (await _note(db_session))[0] == "1.1.0"
    await undo(client, second)
    assert await _note(db_session) is None


async def test_the_note_stays_with_parts_that_stayed(authenticated_client, db_session):
    client = authenticated_client
    found = await imported(client, pack("p", [([screw(8)], None)]), "a.zip")
    [item] = await catalogue(client)
    await client.patch(f"/api/hardware/{item['id']}", json={"notes": "mine"})
    await undo(client, found)
    assert (await _note(db_session))[0] == "1.0.0"


async def test_undoable_parts(authenticated_client):
    client = authenticated_client
    await imported(client, b"M3x8 socket head\n")
    found = await imported(client, b"M3x8 socket head\nM4x10 button head\n", "m.txt")
    assert (found := await client.get(f"/api/hardware/imports/{found['id']}"))
    assert found.json()["undoable_parts"] == 1 and found.json()["applied"] >= 1


async def test_a_key_column_is_not_unknown(authenticated_client):
    fields = [
        {"name": "id", "part:field": None},
        {"name": "kind"},
        {"name": "odd", "part:field": None},
    ]
    fields += [{"name": k} for k in ("head", "thread", "length")]
    row = screw(8, id="a", odd="o")
    table = {"name": "t", "part:role": "parts", "data": [row]}
    table["schema"] = {"fields": fields, "primaryKey": ["id"]}
    descriptor = {"$schema": SCHEMA, "name": "p", "version": "1", "resources": [table]}
    data = zipped({"datapackage.json": json.dumps(descriptor)})
    found = await upload(authenticated_client, data, "a.zip")
    found = (await authenticated_client.get(f"/api/hardware/imports/{found['id']}")).json()
    assert "id" not in found["columns"] and found["columns"]["odd"] is None
    [one] = await entries(authenticated_client, found)
    assert "a" in json.dumps(one)
