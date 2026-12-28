"""Hardware packs: preview, apply, the same again, hostile files, export."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path

import anyio
import pytest
from sqlalchemy import select

from app.models import HardwareImport, HardwareStock
from app.services.hardware_import import files as pack_files
from app.services.hardware_import.kinds import app_kinds
from tests.assembly_helpers import BASE
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

SPEC = Path(__file__).resolve().parents[2] / "docs/superpowers/specs/hardware-pack"
EXAMPLES = SPEC / "examples"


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


def test_the_app_reads_the_published_files():
    data = Path(__file__).resolve().parents[1] / "app/data"
    for mine, theirs in (("hardware_kinds", "kinds"), ("hardware_pack_profile", "profile")):
        assert (data / f"{mine}.json").read_bytes() == (SPEC / f"{theirs}.json").read_bytes()
    assert set(app_kinds()) >= {"screw", "custom"}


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
    assert row["status"] == "changed" and "part" in row["differences"], row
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


async def test_library(authenticated_client):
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
