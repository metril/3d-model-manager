"""Hardware packs: preview, apply, the same again, hostile files, export."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from functools import partial
from pathlib import Path

import anyio
import pytest
from sqlalchemy import select

from app.models import HardwareImport, HardwareStock
from app.services.hardware_import import files as pack_files
from tests.assembly_helpers import BASE
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

EXAMPLES = Path(__file__).parent / "hardware_packs"


def zipped(members: dict[str, bytes | str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


def folder(name: str) -> bytes:
    root = EXAMPLES / name
    return zipped(
        {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    )


async def upload(client, data: bytes, filename: str) -> dict:
    r = await client.post(f"/api/hardware/imports?filename={filename}", content=data)
    assert r.status_code == 202, r.text
    return r.json()


async def apply(client, found: dict, **select_) -> dict:
    r = await client.post(f"/api/hardware/imports/{found['id']}/apply", json=select_)
    assert r.status_code == 200, r.text
    return r.json()


async def entries(client, found: dict, **params) -> list[dict]:
    url = f"/api/hardware/imports/{found['id']}/entries"
    return (await client.get(url, params={"limit": 500, **params})).json()["items"]


async def catalogue(client) -> list[dict]:
    return (await client.get("/api/hardware?page_size=200")).json()["items"]


def shown(items: list[dict]) -> list[tuple]:
    return sorted(
        (
            i["name"],
            i["notes"] or "",
            tuple(
                sorted(
                    (s["brand"], s["part_number"] or "", s["hole_mm"] or 0) for s in i["sources"]
                )
            ),
            tuple(sorted(f["name"] for f in i["files"])),
        )
        for i in items
    )


async def test_the_example_pack_and_again(authenticated_client, db_session):
    found = await upload(authenticated_client, folder("metric-screws"), "metric-screws.zip")
    assert found["state"] == "ready", found
    assert found["counts"]["refused"] == 0 and found["counts"]["new"] > 20
    assert await catalogue(authenticated_client) == []  # nothing until applied
    done = await apply(authenticated_client, found)
    assert done["state"] == "done" and done["done"] == done["total"] == found["counts"]["new"]
    items = await catalogue(authenticated_client)
    assert items[0]["packs"][0]["name"] == "metric-screws"
    assert items[0]["packs"][0]["licenses"] == [{"name": "CC0-1.0"}]
    again = await upload(authenticated_client, folder("metric-screws"), "metric-screws.zip")
    assert again["counts"]["same"] == sum(again["counts"].values()), await entries(
        authenticated_client, again
    )
    await apply(authenticated_client, again)
    assert shown(await catalogue(authenticated_client)) == shown(items)


async def test_own_kinds_files_and_round_trip(authenticated_client, db_session):
    found = await upload(authenticated_client, folder("acme-hinges"), "acme.zip")
    rows = await entries(authenticated_client, found)
    assert [r["status"] for r in rows] == ["new"] * 4, rows
    assert rows[0]["name"] == "Hinge, 38.1 x 25.4, steel, zinc plated"
    assert rows[0]["files"] == ["AH-1510.stl", "hinges.pdf", "hinge.png"]
    assert (await apply(authenticated_client, found))["state"] == "done"
    items = await catalogue(authenticated_client)
    first = next(i for i in items if i["sources"][0]["part_number"] == "AH-1510")
    assert first["shape"]["solids"] and first["cad"]["state"] == "ready", first["cad"]
    assert first["cad"]["pose"]["unit"] == "inch" and first["cad"]["pose_sure"]
    licenses = {f["name"]: f["licenses"] for f in first["files"]}
    assert licenses["AH-1510.stl"] == [{"name": "CC0-1.0"}]
    assert first["packs"][0]["extra"]["Load class"] == "A"

    pack = await authenticated_client.get("/api/hardware/export")
    assert pack.status_code == 200
    with zipfile.ZipFile(io.BytesIO(pack.content)) as zf:
        descriptor = json.loads(zf.read("datapackage.json"))
        assert descriptor["name"] == "acme-hinges" and "kinds.json" in zf.namelist()
        assert any(r.get("part:role") == "acme-prices" for r in descriptor["resources"])
    again = await upload(authenticated_client, pack.content, "export.zip")
    rows = await entries(authenticated_client, again)
    assert [r["status"] for r in rows] == ["same"] * 4, rows

    # into an empty catalogue: the same entries
    for item in items:
        assert (await authenticated_client.delete(f"/api/hardware/{item['id']}")).status_code == 204
    fresh = await upload(authenticated_client, pack.content, "export.zip")
    assert (await apply(authenticated_client, fresh))["state"] == "done"
    assert shown(await catalogue(authenticated_client)) == shown(items)


async def test_plain_list_and_what_people_changed(authenticated_client, db_session):
    data = (EXAMPLES / "plain-list.csv").read_bytes()
    found = await upload(authenticated_client, data, "plain.csv")
    rows = await entries(authenticated_client, found)
    refused = [r for r in rows if r["status"] == "refused"]
    assert len(rows) == 13 and [r["name"] for r in refused] == ["M5x16"], refused
    assert found["columns"]["Qty"] == "quantity" and found["columns"]["Item"] == "text"
    done = await apply(authenticated_client, found, stock=True)
    assert done["state"] == "done"
    stock = list(await db_session.scalars(select(HardwareStock)))
    assert len(stock) >= 10
    item = (await catalogue(authenticated_client))[0]
    await authenticated_client.patch(f"/api/hardware/{item['id']}", json={"notes": "mine"})
    before = shown(await catalogue(authenticated_client))
    again = await upload(authenticated_client, data, "plain.csv")
    assert again["counts"]["new"] == 0
    await apply(authenticated_client, again, stock=True)
    assert shown(await catalogue(authenticated_client)) == before
    after = list(
        await db_session.scalars(select(HardwareStock).execution_options(populate_existing=True))
    )
    assert [s.quantity for s in after] == [s.quantity for s in stock]


async def test_a_corrected_size_is_a_difference(authenticated_client):
    def pack(length, version):
        return json.dumps(
            {
                "name": "acme",
                "version": version,
                "resources": [
                    {
                        "name": "a",
                        "type": "table",
                        "data": [
                            {
                                "kind": "screw",
                                "head": "socket",
                                "thread": "M3",
                                "length": length,
                                "id": 1,
                            }
                        ],
                        "schema": {"primaryKey": "id", "fields": []},
                    }
                ],
            }
        ).encode()

    await apply(
        authenticated_client, await upload(authenticated_client, pack(8, "1.0.0"), "a.json")
    )
    newer = await upload(authenticated_client, pack(10, "1.1.0"), "a.json")
    [row] = await entries(authenticated_client, newer)
    assert row["status"] == "differs" and "part" in row["differences"], row
    await apply(authenticated_client, newer)
    assert [i["spec"]["length"] for i in await catalogue(authenticated_client)] == [8]


async def test_undo_keeps_what_is_used(authenticated_client, db_session):
    done = await apply(
        authenticated_client,
        await upload(authenticated_client, b"M3x8 socket head, 5\nM4x10 button head\n", "l.txt"),
    )
    items = await catalogue(authenticated_client)
    assert len(items) == 2
    await authenticated_client.post(
        "/api/hardware-stock", json={"entries": [{"hardware_id": items[0]["id"], "add": 1}]}
    )
    r = await authenticated_client.post(f"/api/hardware/imports/{done['id']}/undo")
    assert r.json()["state"] == "undone", r.text
    assert [i["id"] for i in await catalogue(authenticated_client)] == [items[0]["id"]]


async def test_resumes_after_a_killed_worker(authenticated_client, db_session, monkeypatch):
    from app.services.hardware_import import run
    from app.tasks.hardware_import import run_import

    monkeypatch.setattr(run, "READ_BATCH", 3)
    monkeypatch.setattr(run, "APPLY_BATCH", 3)
    real = run._progress
    calls = []

    class Killed(BaseException):
        pass

    def die(*args):
        real(*args)
        calls.append(1)
        if len(calls) == 2:
            raise Killed

    lines = "".join(f"M3x{n} socket head\n" for n in range(4, 24)).encode()
    found = await upload(authenticated_client, lines, "l.txt")
    from app.tasks import hardware_import as task

    monkeypatch.setattr(task, "queue", lambda import_id: None)
    await apply(authenticated_client, found)
    monkeypatch.setattr(run, "_progress", die)

    def work() -> None:
        with pytest.raises(Killed):
            run_import(found["id"])

    await anyio.to_thread.run_sync(work)
    monkeypatch.setattr(run, "_progress", real)
    await anyio.to_thread.run_sync(run_import, found["id"])
    row = await db_session.get(HardwareImport, found["id"], populate_existing=True)
    assert row.state == "done" and row.done == 20
    assert len(await catalogue(authenticated_client)) == 20


async def test_hostile_packs(authenticated_client, monkeypatch):
    async def failed(data: bytes, name="p.zip") -> str:
        found = await upload(authenticated_client, data, name)
        assert found["state"] == "failed", found
        return found["error"]

    bomb = zipped({"datapackage.json": "{}", "big.csv": b"0" * (300 * 1024**2)})
    assert "zip bomb" in await failed(bomb)
    assert "newer version" in await failed(
        json.dumps({"$schema": "x/hardware-pack/2.0/profile.json", "resources": []}).encode(),
        "p.json",
    )
    assert "key twice" in await failed(b'{"resources": [], "resources": []}', "p.json")

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        link = zipfile.ZipInfo("link.stl")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link, "/etc/passwd")
        zf.writestr("real.stl", "solid x\nendsolid x\n")
        zf.writestr(
            "datapackage.json",
            json.dumps(
                {
                    "resources": [
                        {
                            "name": "a",
                            "path": "a.csv",
                            "type": "table",
                        },
                        {
                            "name": "r",
                            "path": "real.stl",
                            "part:role": "file",
                            "hash": "sha256:" + "0" * 64,
                        },
                    ]
                }
            ),
        )
        zf.writestr(
            "a.csv",
            "kind,label,files,url\n"
            "clip,a,../x.stl;link.stl;https://example.com/a.stl;/etc/passwd;real.stl,javascript:1\n",
        )
    found = await upload(authenticated_client, out.getvalue(), "p.zip")
    [row] = await entries(authenticated_client, found)
    assert row["status"] == "new" and row["files"] == [], row
    for word in ("outside", "never fetched", "not in the pack", "hash", "not an http"):
        assert word in row["reason"], (word, row["reason"])


def test_file_hash():
    package = type("P", (), {"files": {}, "open_file": lambda self, p: io.BytesIO(b"abc")})()
    package.files = {"a": {"hash": f"sha256:{hashlib.sha256(b'abc').hexdigest()}", "bytes": 3}}
    assert "hash" in pack_files.read(package, "a", 10)


async def test_formulas_are_escaped_and_come_back(authenticated_client):
    spec = {"category": "custom", "kind": "=cmd", "label": "@x", "fields": {"brand": "+1+1"}}
    await authenticated_client.post(
        "/api/hardware", json={"items": [{"spec": spec, "notes": "-2"}]}
    )
    pack = (await authenticated_client.get("/api/hardware/export")).content
    with zipfile.ZipFile(io.BytesIO(pack)) as zf:
        text = zf.read("parts.csv").decode()
    assert "'=cmd" in text and "'@x" in text and "'+1+1" in text
    again = await upload(authenticated_client, pack, "e.zip")
    assert again["counts"]["same"] == 1, await entries(authenticated_client, again)


async def test_xlsx(authenticated_client):
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

    def cell(ref, text):
        return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'

    sheet = (
        f'<worksheet xmlns="{ns}"><sheetData><row>{cell("A1", "Item")}{cell("B1", "Qty")}</row>'
        f'<row>{cell("A2", "M3x8 socket head")}<c r="B2"><v>4</v></c></row></sheetData></worksheet>'
    )
    data = zipped({"xl/workbook.xml": "<workbook/>", "xl/worksheets/sheet1.xml": sheet})
    found = await upload(authenticated_client, data, "a.xlsx")
    [row] = await entries(authenticated_client, found)
    assert row["name"] == "Screw, socket head, M3 x 8" and row["quantity"] == 4, row


async def test_library(authenticated_client, monkeypatch):
    from app.services import hardware_imports, server_config

    default = server_config.ServerConfig().hardware_library_url
    assert default.endswith("/3d-model-manager-hardware/releases/latest/download/datapackage.json")
    monkeypatch.setattr(hardware_imports, "_fetch", lambda *a: pytest.fail("no fetch expected"))
    r = await authenticated_client.put("/api/settings/server", json={"hardware_library_url": ""})
    assert r.status_code == 200, r.text
    assert (await authenticated_client.get("/api/hardware/packs")).json() == {
        "enabled": False,
        "packs": [],
    }


async def test_keys_and_others(authenticated_client, member_client):
    found = await upload(authenticated_client, b"M3x8 socket head\n", "l.txt")
    assert (await member_client.get(f"/api/hardware/imports/{found['id']}")).status_code == 404
    r = await member_client.post(f"/api/hardware/imports/{found['id']}/apply", json={})
    assert r.status_code == 404


async def test_mcp(app, authenticated_client):  # noqa: F811
    r = await authenticated_client.post(
        "/api/settings/api-keys", json={"label": "k", "scopes": ["library", "inventory"]}
    )
    h = {"X-API-Key": r.json()["key"]}
    async with connect(app, h) as client:
        found, error = await call(client, "preview_hardware_import", text="M3x8 socket head, 3")
        assert not error and found["state"] == "ready", (found, error)
        got, _ = await call(client, "get_hardware_import", import_id=found["id"])
        assert got["rows"][0]["status"] == "new"
        done, error = await call(client, "apply_hardware_import", import_id=found["id"])
        assert not error and done["state"] == "done", (done, error)
    r = await authenticated_client.get(f"{BASE}/hardware/imports", headers=h)
    assert r.status_code == 200, r.text


def sized(*rows: dict, version: str) -> bytes:
    """A pack whose rows are addressed by ``id``."""
    return json.dumps(
        {
            "$schema": "x/hardware-pack/1.0/profile.json",
            "name": "sizes",
            "version": version,
            "resources": [
                {
                    "name": "t",
                    "type": "table",
                    "part:role": "parts",
                    "data": [
                        {"kind": "screw", "head": "socket", "thread": "M3", "notes": "", **r}
                        for r in rows
                    ],
                    "schema": {"primaryKey": "id", "fields": []},
                }
            ],
        }
    ).encode()


async def test_ticked_differences_are_taken_and_undone(authenticated_client):
    first = sized({"id": 1, "length": 8, "notes": "a"}, {"id": 2, "length": 20}, version="1.0.0")
    await apply(authenticated_client, await upload(authenticated_client, first, "a.json"))
    before = shown(await catalogue(authenticated_client))
    second = sized({"id": 1, "length": 10, "notes": "b"}, {"id": 2, "length": 20}, version="1.1.0")
    found = await upload(authenticated_client, second, "a.json")
    row, other = await entries(authenticated_client, found)
    assert set(row["differences"]) == {"part", "notes"} and row["blocked"] == {}, row
    assert other["status"] == "same"

    # applied without a tick: nothing changes
    await apply(authenticated_client, found)
    assert shown(await catalogue(authenticated_client)) == before
    done = await apply(authenticated_client, found, rows=[1], take=[1])
    assert done["state"] == "done", done
    row, _ = await entries(authenticated_client, found)
    assert sorted(row["taken"]) == ["notes", "part"], row
    after = shown(await catalogue(authenticated_client))
    assert {a[0] for a in after} != {b[0] for b in before} and "b" in {a[1] for a in after}

    r = await authenticated_client.post(f"/api/hardware/imports/{found['id']}/undo")
    assert r.status_code == 200, r.text
    assert shown(await catalogue(authenticated_client)) == before


async def test_differences_that_cannot_be_taken(authenticated_client, member_client):
    await apply(
        authenticated_client,
        await upload(
            authenticated_client, sized({"id": 1, "length": 8}, version="1.0.0"), "a.json"
        ),
    )
    pack = sized({"id": 1, "length": 10}, version="1.1.0")
    theirs = await upload(member_client, pack, "a.json")
    (row,) = await entries(member_client, theirs)
    assert row["blocked"] == {"part": "added by someone else"}, row
    before = shown(await catalogue(authenticated_client))
    await apply(member_client, theirs, take_all=True)
    assert shown(await catalogue(authenticated_client)) == before

    (item,) = await catalogue(authenticated_client)
    r = await member_client.post(
        "/api/hardware-stock", json={"entries": [{"hardware_id": item["id"], "quantity": 2}]}
    )
    assert r.status_code < 300, r.text
    found = await upload(authenticated_client, pack, "a.json")
    (row,) = await entries(authenticated_client, found)
    assert "stock or guide" in row["blocked"]["part"], row
    await apply(authenticated_client, found, take_all=True)
    assert shown(await catalogue(authenticated_client)) == before


async def test_a_taken_file_replaces_and_undo_puts_it_back(authenticated_client):
    def pack(stl: bytes, version: str) -> bytes:
        rows = [{"kind": "screw", "head": "socket", "thread": "M3", "length": 8, "cad": "s.stl"}]
        descriptor = {
            "$schema": "x/hardware-pack/1.0/profile.json",
            "name": "filed",
            "version": version,
            "resources": [
                {"name": "t", "type": "table", "part:role": "parts", "data": rows},
                {"name": "s", "path": "s.stl", "part:role": "file"},
            ],
        }
        return zipped({"datapackage.json": json.dumps(descriptor).encode(), "s.stl": stl})

    def solid(z: int) -> bytes:
        return f"solid s\nfacet normal 0 0 1\nouter loop\nvertex 0 0 {z}\nvertex 3 0 {z}\n"\
            f"vertex 0 3 {z}\nendloop\nendfacet\nendsolid\n".encode()  # fmt: skip

    async def files_of() -> dict:
        (item,) = await catalogue(authenticated_client)
        return {f["name"]: f["size"] for f in item["files"]}

    await apply(
        authenticated_client, await upload(authenticated_client, pack(solid(1), "1"), "a.zip")
    )
    before = await files_of()
    found = await upload(authenticated_client, pack(solid(100), "2"), "a.zip")
    (row,) = await entries(authenticated_client, found)
    assert row["differences"] == {"file s.stl": ["kept", "another"]}, row
    await apply(authenticated_client, found, take=[1])
    now = await files_of()
    assert len(now) == 2 and now["s.stl"] != before["s.stl"], now
    r = await authenticated_client.post(f"/api/hardware/imports/{found['id']}/undo")
    assert r.status_code == 200, r.text
    assert await files_of() == before


async def test_include_samples_units_and_export_of_ticked(authenticated_client):
    data = b"thread,length,head,kind\nM3,1,socket,screw\nM4,2,socket,screw\n"
    r = await authenticated_client.post("/api/hardware/imports?filename=a.csv", content=data)
    found = r.json()
    assert found["samples"]["thread"] == ["M3", "M4"], found
    r = await authenticated_client.put(
        f"/api/hardware/imports/{found['id']}/mapping", json={"units": {"length": "cm"}}
    )
    rows = await entries(authenticated_client, found)
    assert [r["spec"]["length"] for r in rows] == [10, 20], rows
    done = await apply(authenticated_client, found, kind="nothing", include=[2])
    assert done["picked"] == 1, done
    (item,) = await catalogue(authenticated_client)
    r = await authenticated_client.post("/api/hardware/export", json={"ids": [item["id"]]})
    assert r.status_code == 200 and r.content[:2] == b"PK", r.text


async def test_two_import_the_same_pack(authenticated_client, member_client):
    data = "".join(f"M3x{n} socket head\n" for n in range(4, 304)).encode()
    one = await upload(authenticated_client, data, "l.txt")
    two = await upload(member_client, data, "l.txt")
    async with anyio.create_task_group() as group:
        group.start_soon(apply, authenticated_client, one)
        group.start_soon(apply, member_client, two)
    for client, found in ((authenticated_client, one), (member_client, two)):
        assert (await entries(client, found, status="refused")) == []
    r = await authenticated_client.get("/api/hardware?page_size=200")
    assert r.json()["total"] == 300


async def test_a_refused_value_names_its_column(authenticated_client):
    data = b"kind,head,thread,length\nscrew,socket,M8,??\n"
    (row,) = await entries(authenticated_client, await upload(authenticated_client, data, "x.csv"))
    assert row["reason"] == "length: '??' is not a number", row


async def test_one_person_two_overlapping_imports(authenticated_client):
    def lines(*ns) -> bytes:
        return "".join(f"M3x{n} socket head, 1\n" for n in ns).encode()

    one = await upload(authenticated_client, lines(*range(4, 154)), "a.txt")
    two = await upload(authenticated_client, lines(*range(253, 78, -1)), "b.txt")
    async with anyio.create_task_group() as group:
        group.start_soon(partial(apply, authenticated_client, one, stock=True))
        group.start_soon(partial(apply, authenticated_client, two, stock=True))
    for found in (one, two):
        assert (await entries(authenticated_client, found, status="refused")) == []
    r = await authenticated_client.get("/api/hardware?page_size=200")
    assert r.json()["total"] == 250


async def test_adds_differs_and_the_number_of_changes(authenticated_client):
    first = sized({"id": 1, "length": 8, "notes": "a"}, {"id": 2, "length": 20}, version="1.0.0")
    await apply(authenticated_client, await upload(authenticated_client, first, "a.json"))
    second = sized(
        {"id": 1, "length": 8, "notes": "b", "brand": "Acme"},
        {"id": 2, "length": 20, "brand": "Acme"},
        {"id": 3, "length": 30},
        version="1.1.0",
    )
    found = await upload(authenticated_client, second, "a.json")
    rows = await entries(authenticated_client, found)
    assert [r["status"] for r in rows] == ["differs", "adds", "new"], rows
    assert rows[0]["adds"] == ["maker"] and set(rows[0]["differences"]) == {"notes"}
    assert found["counts"]["adds"] == 1 and found["counts"]["differs"] == 1
    assert found["changes"] == 3
    only = await entries(authenticated_client, found, status="adds")
    assert [r["n"] for r in only] == [2]
    body = {"status": ["new", "adds"], "dry_run": True}
    said = await apply(authenticated_client, found, **body)
    assert (said["state"], said["picked"], said["changes"]) == ("ready", 3, 3), said
    done = await apply(authenticated_client, found, status=["new", "adds"])
    assert done["changes"] == 3, done
    again = await upload(authenticated_client, second, "a.json")
    assert again["changes"] == 0, again


async def test_rows_that_would_only_give_stock(authenticated_client):
    data = b"M3x8 socket head, 5\n"
    await apply(authenticated_client, await upload(authenticated_client, data, "l.txt"))
    found = await upload(authenticated_client, data, "l.txt")
    assert (found["stock_only"], found["changes"]) == (1, 0), found
    (row,) = await entries(authenticated_client, found)
    assert row["status"] == "same" and row["stocks"]
    said = await apply(authenticated_client, found, status=["new"], stock=True, dry_run=True)
    assert said["changes"] == 1, said
    await apply(authenticated_client, found, status=["new"], stock=True)
    assert (await upload(authenticated_client, data, "l.txt"))["stock_only"] == 0


async def test_unknown_headings_are_guessed_from_the_values(authenticated_client):
    data = (
        b"Artikel;Abmessung;Kopf;Anzahl\n"
        b"Zylinderschraube M4x12;M3;socket;100\n"
        b"Zylinderschraube M4x16;M3;button;20\n"
        b"Zylinderschraube M5x20;M4;socket;7\n"
    )
    found = await upload(authenticated_client, data, "teile.csv")
    assert found["guessed"] == {
        "Artikel": "text",
        "Abmessung": "thread",
        "Kopf": "head",
        "Anzahl": "quantity",
    }, found
    r = await authenticated_client.post(f"/api/hardware/imports/{found['id']}/apply", json={})
    assert (r.status_code, r.json()["code"]) == (409, "confirm_guesses"), r.text
    done = await apply(authenticated_client, found, confirm_guesses=True)
    assert done["state"] == "done", done
    found = await upload(authenticated_client, data, "teile.csv")
    r = await authenticated_client.put(
        f"/api/hardware/imports/{found['id']}/mapping",
        json={"columns": {"Artikel": "text", "Abmessung": "thread"}},
    )
    assert set(r.json()["guessed"]) == {"Kopf", "Anzahl"}, r.text


async def test_a_messy_german_list(authenticated_client):
    data = (
        b"Artikel;Abmessung;L (in);Stk;Lieferant;Regal\n"
        b"Socket head screws;M3;0.5;100;Amazon;A1\n"
        b"M4x10 button head screw;;;25;;A2\n"
        b"M5x16;;;30;;B\n"
        b"Cable clip;;;12;;C\n"
        b";;;;;\n"
        b"Washers;M3;;200;;D\n"
    )
    found = await upload(authenticated_client, data, "messy.csv")
    assert found["guessed"] == {"Artikel": "text", "Abmessung": "thread", "Stk": "quantity"}, found
    rows = await entries(authenticated_client, found)
    assert [r["status"] for r in rows][1] == "new" and found["counts"]["new"] >= 2, rows


async def test_a_stated_standard_is_kept(authenticated_client):
    pack = (
        "kind,head,thread,length,drive,standard\n"
        "screw,countersunk,M4,10,,DIN 7991\n"
        "screw,countersunk,M4,12,torx,\n"
        "screw,pan,M4,10,phillips,DIN 7985\n"
    )
    found = await upload(authenticated_client, pack.encode(), "standards.csv")
    done = await apply(authenticated_client, found)
    assert done["done"] == 3, (found, await entries(authenticated_client, found))
    items = {
        (i["spec"]["head"], i["spec"]["length"]): i for i in await catalogue(authenticated_client)
    }
    assert [items[k]["standard"] for k in sorted(items)] == ["DIN 7991", "ISO 14581", "DIN 7985"]
    r = await authenticated_client.get(f"/api/hardware/{items['countersunk', 10]['id']}")
    assert r.json()["dimensions"]["head_diameter"]["from"] == "estimate"


def standards(*rows: dict, version: str = "1.0.0") -> bytes:
    return sized(*({"length": 8, "head": "countersunk", **r} for r in rows), version=version)


async def test_a_new_standard_is_offered_and_can_be_undone(authenticated_client):
    async def stored() -> str | None:
        [item] = await catalogue(authenticated_client)
        return item["standard"]

    first = standards({"id": 1})
    await apply(authenticated_client, await upload(authenticated_client, first, "a.json"))
    assert await stored() == "ISO 10642"
    # the same one written another way, and none at all, are no difference
    for said in ({"standard": "ISO10642:2019"}, {}):
        again = standards({"id": 1, **said}, version="1.0.1")
        [row] = await entries(
            authenticated_client, await upload(authenticated_client, again, "a.json")
        )
        assert row["status"] == "same", row

    newer = standards({"id": 1, "standard": "DIN 965"}, version="1.1.0")
    found = await upload(authenticated_client, newer, "a.json")
    [row] = await entries(authenticated_client, found)
    assert row["differences"] == {"standard": ["ISO 10642", "DIN 965"]}, row
    await apply(authenticated_client, found)
    assert await stored() == "ISO 10642"  # not without a tick

    found = await upload(authenticated_client, newer, "a.json")
    done = await apply(authenticated_client, found, take_all=True)
    assert await stored() == "DIN 965"

    async def search(q: str) -> int:
        r = await authenticated_client.get("/api/hardware", params={"q": q})
        return len(r.json()["items"])

    assert await search("din965") == 1
    r = await authenticated_client.post(f"/api/hardware/imports/{done['id']}/undo")
    assert r.status_code == 200, r.text
    assert await stored() == "ISO 10642" and await search("din965") == 0


async def test_a_second_row_that_states_another_standard_says_so(authenticated_client):
    pack = standards({"id": 1}, {"id": 2, "standard": "DIN 7991"})
    found = await upload(authenticated_client, pack, "a.json")
    _, second = await entries(authenticated_client, found)
    assert "DIN 7991" in second["reason"] and "ISO 10642" in second["reason"], second


async def test_a_stated_standard_is_what_is_drawn(authenticated_client):
    pack = standards({"id": 1, "standard": "ISO 7046-1"}, {"id": 2, "length": 10, "standard": "x"})
    await apply(authenticated_client, await upload(authenticated_client, pack, "a.json"))
    one, two = sorted(await catalogue(authenticated_client), key=lambda i: i["spec"]["length"])
    full = (await authenticated_client.get(f"/api/hardware/{one['id']}")).json()
    drawn = max(r for r, _ in full["shape"]["solids"][0]["profile"]) * 2
    assert drawn == full["dimensions"]["head_diameter"]["value"] == 5.5
    r = await authenticated_client.get(f"/api/hardware/{two['id']}/shape.stl")
    assert r.status_code == 200 and "head" in r.headers["X-Shape-Estimated"], r.text


async def test_two_makers_of_a_new_part_in_two_tables(authenticated_client):
    def table(name, licence, brand):
        row = {"kind": "insert", "thread": "M3", "length": 5.7, "outside_diameter": 4.6}
        return {"name": name, "licenses": [{"name": licence}], "data": [row | {"brand": brand}]}

    tables = [table("one", "Apache-2.0", "ruthex"), table("two", "CC0-1.0", "CNC Kitchen")]
    data = json.dumps({"name": "acme", "resources": tables}).encode()

    async def brands() -> list[str]:
        [item] = await catalogue(authenticated_client)
        return sorted(s["brand"] for s in item["sources"])

    await apply(authenticated_client, await upload(authenticated_client, data, "datapackage.json"))
    assert await brands() == ["CNC Kitchen", "ruthex"]

    # out again, and into an empty catalogue
    pack = (await authenticated_client.get("/api/hardware/export")).content
    [item] = await catalogue(authenticated_client)
    assert (await authenticated_client.delete(f"/api/hardware/{item['id']}")).status_code == 204
    await apply(authenticated_client, await upload(authenticated_client, pack, "export.zip"))
    assert await brands() == ["CNC Kitchen", "ruthex"]
