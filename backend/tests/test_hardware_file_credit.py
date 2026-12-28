"""Where a catalogue file came from and its licence: upload, export and import,
and the parts that have no CAD file."""

# ruff: noqa: F811  (imported fixtures)
from __future__ import annotations

import io
import json
import zipfile

import asyncpg
import pytest

from alembic import command
from tests.assembly_helpers import BASE
from tests.migration_helpers import _run_alembic
from tests.test_guides import env, rds  # noqa: F401  (fixtures)
from tests.test_hardware import mint
from tests.test_hardware_import import apply, upload, zipped
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

EXT = f"{BASE}/hardware"
M3X8 = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}
M3X10 = {**M3X8, "length": 10}
URL = "http://example.com/parts/m3.stl"
UNSTATED = [{"name": "unstated", "title": "Licence not stated"}]

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def add(session, spec, **more) -> dict:
    r = await session.post("/api/hardware", json={"items": [{"spec": spec, **more}]})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]["item"]


async def put(session, hid: int, name: str, body: bytes, base="/api/hardware", headers=None, **p):
    url = f"{base}/{hid}/files"
    return await session.put(url, params={"name": name, **p}, content=body, headers=headers)


def one(r, name: str) -> dict:
    assert r.status_code == 200, r.text
    return next(f for f in r.json()["files"] if f["name"] == name)


async def test_source_and_licence_of_an_upload(env, client, rds):
    hid = (await add(env.session, M3X8))["id"]
    r = await put(env.session, hid, "a.pdf", b"1", source_url=URL, license=" CC-BY-4.0 ")
    assert (one(r, "a.pdf")["source_url"], one(r, "a.pdf")["license"]) == (URL, "CC-BY-4.0")
    # the same bytes again keep what is not said, and take what is
    r = await put(env.session, hid, "a.pdf", b"1", license="MIT")
    assert (one(r, "a.pdf")["source_url"], one(r, "a.pdf")["license"]) == (URL, "MIT")
    # other bytes: only what is said of them
    r = await put(env.session, hid, "a.pdf", b"2")
    assert (one(r, "a.pdf")["source_url"], one(r, "a.pdf")["license"]) == (None, None)
    for bad in (
        "javascript:alert(1)",
        "ftp://example.com/a",
        "file:///etc/passwd",
        "https://",
        "https://user:pw@example.com/a",
        "https://exa mple.com/a",
        "",
    ):
        r = await put(env.session, hid, "a.pdf", b"3", source_url=bad)
        assert r.status_code == 422, (bad, r.text)
    for bad in ("", "x" * 201):
        r = await put(env.session, hid, "a.pdf", b"3", license=bad)
        assert r.status_code == 422, (bad, r.text)
    keys = await mint(env.session, "library", "inventory")
    r = await put(client, hid, "b.pdf", b"4", EXT, keys, source_url="https://example.com/b")
    assert one(r, "b.pdf")["source_url"] == "https://example.com/b"


async def test_cad_missing(env, client, app, rds):
    bare = (await add(env.session, M3X8))["id"]
    own = (await add(env.session, M3X10))["id"]
    made = await add(env.session, {**M3X8, "length": 12}, brand="Acme")
    docs = (await add(env.session, {**M3X8, "length": 16}))["id"]
    assert (await put(env.session, own, "a.step", b"x")).status_code == 200
    r = await put(env.session, made["id"], "a.stl", b"x", source_id=made["sources"][0]["id"])
    assert r.status_code == 200, r.text
    assert (await put(env.session, docs, "a.pdf", b"x")).status_code == 200
    keys = await mint(env.session, "library")
    r = await client.get(EXT, params={"cad": "missing"}, headers=keys)
    assert r.status_code == 200, r.text
    assert {i["id"] for i in r.json()["items"]} == {bare, docs}
    assert r.json()["total"] == 2
    # a typed size that no entry is, is no entry without CAD
    r = await client.get(EXT, params={"cad": "missing", "q": "m5x20 shcs"}, headers=keys)
    assert r.json()["suggested"] == [] and r.json()["items"] == []
    assert (await client.get(EXT, params={"cad": "no"}, headers=keys)).status_code == 422
    async with connect(app, keys) as mcp_client:
        out, error = await call(mcp_client, "find_hardware", cad="missing")
        assert error is None and {i["id"] for i in out["items"]} == {bare, docs}, (out, error)


def files_of(pack: bytes) -> dict[str, dict]:
    with zipfile.ZipFile(io.BytesIO(pack)) as zf:
        found = json.loads(zf.read("datapackage.json"))["resources"]
    return {r["path"].rsplit("/", 1)[-1]: r for r in found if r.get("part:role") == "file"}


def licensed_pack() -> bytes:
    descriptor = {
        "$schema": "https://example.com/hardware-pack/1.0/profile.json",
        "name": "p",
        "version": "1.0.0",
        "licenses": [{"name": "CC0-1.0"}],
        "resources": [
            {
                "name": "t",
                "type": "table",
                "part:role": "parts",
                "licenses": [{"name": "CC0-1.0"}],
                "schema": {"fields": []},
                "data": [
                    {
                        "kind": "screw",
                        "head": "socket",
                        "thread": "M3",
                        "length": 8,
                        "files": "pack.pdf",
                    }
                ],
            }
        ],
    }
    return zipped({"datapackage.json": json.dumps(descriptor), "pack.pdf": b"from the pack"})


async def catalogue_files(client) -> dict[str, dict]:
    items = (await client.get("/api/hardware")).json()["items"]
    return {f["name"]: f for i in items for f in i["files"]}


async def test_export_and_import_carry_each_file(authenticated_client):
    client = authenticated_client
    await apply(client, await upload(client, licensed_pack(), "p.zip"))
    hid = (await client.get("/api/hardware")).json()["items"][0]["id"]
    await put(client, hid, "web.stl", b"solid a", source_url=URL, license="CC-BY-4.0")
    await put(client, hid, "site.pdf", b"site", source_url="https://example.com/s")
    await put(client, hid, "mine.pdf", b"mine")
    r = await client.post("/api/hardware/export/sourced", json={})
    assert r.json() == {"files": 2}, r.text
    r = await client.post("/api/hardware/export/sourced", json={"ids": [hid + 1]})
    assert r.json() == {"files": 0}, r.text

    first = (await client.get("/api/hardware/export")).content
    found = files_of(first)
    assert found["web.stl"]["licenses"] == [{"name": "CC-BY-4.0"}]
    assert found["web.stl"]["sources"] == [{"title": "example.com", "path": URL}]
    assert found["site.pdf"]["licenses"] == found["mine.pdf"]["licenses"] == UNSTATED
    assert "sources" not in found["mine.pdf"]
    assert found["pack.pdf"]["licenses"] == [{"name": "CC0-1.0"}]

    assert (await client.delete(f"/api/hardware/{hid}")).status_code == 204
    await apply(client, await upload(client, first, "e.zip"))
    now = await catalogue_files(client)
    got = {n: (f["source_url"], f["license"]) for n, f in now.items()}
    assert got == {
        "web.stl": (URL, "CC-BY-4.0"),
        "site.pdf": ("https://example.com/s", None),
        "mine.pdf": (None, None),
        "pack.pdf": (None, "CC0-1.0"),
    }
    assert now["mine.pdf"]["licenses"] == UNSTATED
    second = files_of((await client.get("/api/hardware/export")).content)
    for name, resource in found.items():
        for key in ("licenses", "sources"):
            assert second[name].get(key) == resource.get(key), (name, key)


async def test_new_bytes_over_a_pack_file_are_not_the_packs(authenticated_client):
    client = authenticated_client
    await apply(client, await upload(client, licensed_pack(), "p.zip"))
    hid = (await client.get("/api/hardware")).json()["items"][0]["id"]
    r = await put(client, hid, "pack.pdf", b"other")
    assert one(r, "pack.pdf")["licenses"] is None
    found = files_of((await client.get("/api/hardware/export")).content)
    assert found["pack.pdf"]["licenses"] == UNSTATED


async def test_migration_up_and_down(scratch_db) -> None:
    sa_url, dsn = scratch_db

    async def columns() -> set[str]:
        conn = await asyncpg.connect(dsn)
        try:
            rows = await conn.fetch(
                "select column_name from information_schema.columns "
                "where table_name = 'hardware_files'"
            )
            return {r[0] for r in rows}
        finally:
            await conn.close()

    new = {"source_url", "license"}
    await _run_alembic(sa_url, command.upgrade, "head")
    assert new <= await columns()
    await _run_alembic(sa_url, command.downgrade, "f2c7a9d4b6e1")
    assert not new & await columns()
    await _run_alembic(sa_url, command.upgrade, "head")
    assert new <= await columns()
