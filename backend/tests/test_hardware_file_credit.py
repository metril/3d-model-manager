"""Where a catalogue file came from and its licence: upload, export and import,
and the parts that have no CAD file."""

# ruff: noqa: F811  (imported fixtures)
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

import anyio
import asyncpg
import pytest
from jsonschema import Draft7Validator
from referencing import Registry, Resource
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from alembic import command
from app.config import get_settings
from app.services import hardware_export
from app.tasks import base
from tests.assembly_helpers import BASE
from tests.migration_helpers import _run_alembic
from tests.test_guides import env, rds  # noqa: F401  (fixtures)
from tests.test_hardware import mint
from tests.test_hardware_import import apply, entries, upload, zipped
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

    async def sourced(**choice) -> int:
        r = await client.post("/api/hardware/export", json={**choice, "count": True})
        assert r.status_code == 200, r.text
        return r.json()["sourced"]

    assert await sourced() == 2
    assert await sourced(ids=[hid + 1]) == 0
    assert await sourced(match={"q": "m3"}) == 2
    assert await sourced(match={"q": "m3"}, exclude=[hid]) == 0
    assert await sourced(groups=[{"category": "screw", "key": "socket|M3"}]) == 2
    assert await sourced(files="none") == 0
    assert await sourced(files="cad") == 1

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
    await _run_alembic(sa_url, command.downgrade, "a9d3c6f1b2e4")
    assert not new & await columns()
    await _run_alembic(sa_url, command.upgrade, "head")
    assert new <= await columns()


async def test_cad_missing_pages_hold_while_files_arrive(env, client, app, rds):
    ids = [(await add(env.session, {**M3X8, "length": n}))["id"] for n in (6, 8, 10, 12, 16)]
    keys = await mint(env.session, "library")

    async def page(cursor=None) -> dict:
        params = {"cad": "missing", "page_size": 2} | ({"cursor": cursor} if cursor else {})
        r = await client.get(EXT, params=params, headers=keys)
        assert r.status_code == 200, r.text
        return r.json()

    first = await page()
    assert [i["id"] for i in first["items"]] == ids[:2] and first["total"] == 5
    assert (await put(env.session, ids[0], "a.step", b"x")).status_code == 200
    second = await page(first["next_cursor"])
    assert [i["id"] for i in second["items"]] == ids[2:4] and second["total"] == 4
    third = await page(second["next_cursor"])
    assert [i["id"] for i in third["items"]] == ids[4:] and third["next_cursor"] is None
    async with connect(app, keys) as mcp_client:
        out, error = await call(mcp_client, "find_hardware", cad="missing", page_size=2)
        assert error is None and [i["id"] for i in out["items"]] == ids[1:3], (out, error)
        assert (await put(env.session, ids[1], "a.step", b"y")).status_code == 200
        out, error = await call(
            mcp_client, "find_hardware", cad="missing", page_size=2, cursor=out["next_cursor"]
        )
        assert error is None and [i["id"] for i in out["items"]] == ids[3:], (out, error)
        assert "next_cursor" not in out


NAME = re.compile(r"^([-a-zA-Z0-9._])+$")  # the Data Package standard's


def check_profile(pack: bytes) -> None:
    """Against our profile; what it takes from the standard is written here, not fetched."""
    path = Path(__file__).parents[1] / "app" / "data" / "hardware_pack_profile.json"
    licence = {
        "type": "object",
        "anyOf": [{"required": ["name"]}, {"required": ["path"]}],
        "properties": {
            "name": {"type": "string", "pattern": NAME.pattern},
            "path": {"type": "string"},
            "title": {"type": "string"},
        },
    }
    source = {"type": "object", "minProperties": 1}
    both = {
        "licenses": {"type": "array", "minItems": 1, "items": licence},
        "sources": {"type": "array", "items": source},
    }
    standard = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "properties": {**both, "resources": {"type": "array", "items": {"properties": both}}},
    }
    registry = Registry().with_resource(
        "https://datapackage.org/profiles/2.0/datapackage.json",
        Resource.from_contents(standard),
    )
    with zipfile.ZipFile(io.BytesIO(pack)) as zf:
        descriptor = json.loads(zf.read("datapackage.json"))
    Draft7Validator(json.loads(path.read_text()), registry=registry).validate(descriptor)


async def test_a_licence_in_words_stays_within_the_profile(authenticated_client):
    client = authenticated_client
    hid = (await add(client, M3X8))["id"]
    words = {"a.pdf": "CC BY 4.0", "b.pdf": "© free to use (ask)", "c.pdf": "Unstated!"}
    for name, licence in words.items():
        assert (await put(client, hid, name, name.encode(), license=licence)).status_code == 200
    pack = (await client.get("/api/hardware/export")).content
    check_profile(pack)
    found = files_of(pack)
    assert found["a.pdf"]["licenses"] == [{"name": "CC-BY-4.0", "title": "CC BY 4.0"}]
    assert (await client.delete(f"/api/hardware/{hid}")).status_code == 204
    await apply(client, await upload(client, pack, "e.zip"))
    assert {n: f["license"] for n, f in (await catalogue_files(client)).items()} == words


def descriptor_pack(files: dict, version="1.0.0", table=None, **more) -> bytes:
    """One M3 x 8 with these files: ``{name: (bytes, its resource's extras)}``."""
    row = {"kind": "screw", "head": "socket", "thread": "M3", "length": 8}
    row["files"] = ";".join(files)
    descriptor = {
        "$schema": "x/hardware-pack/1.0/profile.json",
        "name": "filed",
        "version": version,
        **more,
        "resources": [
            {"name": "t", "type": "table", "part:role": "parts", "data": [row], **(table or {})},
            *(
                {"name": name.replace(".", "-"), "path": name, "part:role": "file", **extra}
                for name, (_, extra) in files.items()
            ),
        ],
    }
    members = {name: body for name, (body, _) in files.items()}
    return zipped({"datapackage.json": json.dumps(descriptor), **members})


async def test_bad_credit_rows_of_a_pack_are_left_out(authenticated_client):
    client = authenticated_client
    bad = [None, 5, "x", {}, {"name": 7}, {"name": "MIT", "title": None}]
    good = [{"name": "MIT"}]
    nothing = {"licenses": [None], "sources": [None]}
    pack = descriptor_pack(
        {"a.pdf": (b"a", nothing), "b.pdf": (b"b", {"licenses": [*bad, *good]})},
        table={"licenses": [None], "sources": [None, 5]},
        licenses=[None, *good],
        sources="nonsense",
    )  # fmt: skip
    found = await upload(client, pack, "p.zip")
    assert found["pack"]["licenses"] == good and not found["pack"].get("sources"), found["pack"]
    await apply(client, found)
    now = await catalogue_files(client)
    assert (now["a.pdf"]["licenses"], now["b.pdf"]["licenses"]) == (None, good)
    (item,) = (await client.get("/api/hardware")).json()["items"]
    assert item["packs"][0]["licenses"] in (None, good)


CREDIT = ("source_url", "license", "licenses")


def credit(file: dict) -> tuple:
    return tuple(file[k] for k in CREDIT)


def versioned(body: bytes, version: str, licence: str, url: str) -> bytes:
    extra = {"licenses": [{"name": licence}], "sources": [{"path": url}]}
    return descriptor_pack({"s.pdf": (body, extra)}, version)


async def replaced(client) -> tuple[dict, tuple]:
    """Version 2 of a pack's file taken over version 1; the import and what was."""
    first = versioned(b"one", "1.0.0", "MIT", "https://example.com/1")
    await apply(client, await upload(client, first, "a.zip"))
    before = credit((await catalogue_files(client))["s.pdf"])
    second = versioned(b"two!", "2.0.0", "CC0-1.0", "https://example.com/2")
    found = await upload(client, second, "a.zip")
    await apply(client, found, take=[1])
    return found, before


async def undo(client, found) -> None:
    r = await client.post(f"/api/hardware/imports/{found['id']}/undo")
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("drop_credit", [False, True])
async def test_take_and_undo_keep_source_and_licence(authenticated_client, db_session, drop_credit):
    client = authenticated_client
    found, before = await replaced(client)
    now = await catalogue_files(client)
    spare = next(f for n, f in now.items() if n != "s.pdf")
    assert credit(spare) == before == ("https://example.com/1", "MIT", [{"name": "MIT"}])
    assert now["s.pdf"]["license"] == "CC0-1.0"
    if drop_credit:
        await db_session.execute(
            text("delete from hardware_pack_files where file_id = :id"), {"id": now["s.pdf"]["id"]}
        )
        await db_session.commit()
    await undo(client, found)
    after = await catalogue_files(client)
    assert list(after) == ["s.pdf"] and credit(after["s.pdf"]) == before


async def test_undo_leaves_a_file_whose_licence_changed(authenticated_client):
    client = authenticated_client
    found, _ = await replaced(client)
    hid = (await client.get("/api/hardware")).json()["items"][0]["id"]
    assert (await put(client, hid, "s.pdf", b"two!", license="GPL-3.0")).status_code == 200
    await undo(client, found)
    now = await catalogue_files(client)
    assert len(now) == 2 and now["s.pdf"]["license"] == "GPL-3.0" and now["s.pdf"]["size"] == 4


async def test_importing_bytes_already_held_fills_what_is_empty(
    authenticated_client, member_client
):
    client = authenticated_client
    hid = (await add(client, M3X8))["id"]
    await put(client, hid, "mine.pdf", b"same")
    await put(client, hid, "set.pdf", b"kept", license="GPL-3.0")
    extra = {"licenses": [{"name": "MIT"}], "sources": [{"path": "https://example.com/x"}]}
    pack = descriptor_pack({"mine.pdf": (b"same", extra), "set.pdf": (b"kept", extra)})

    theirs = await upload(member_client, pack, "p.zip")
    (row,) = await entries(member_client, theirs)
    assert "added by someone else" in row["reason"], row
    await apply(member_client, theirs, take_all=True)
    assert (await catalogue_files(client))["mine.pdf"]["license"] is None

    found = await upload(client, pack, "p.zip")
    (row,) = await entries(client, found)
    assert row["status"] == "adds", row
    await apply(client, found)
    now = await catalogue_files(client)
    assert (now["mine.pdf"]["source_url"], now["mine.pdf"]["license"]) == (
        "https://example.com/x",
        "MIT",
    )
    assert (now["set.pdf"]["source_url"], now["set.pdf"]["license"]) == (
        "https://example.com/x",
        "GPL-3.0",
    )
    await undo(client, found)
    now = await catalogue_files(client)
    assert (now["mine.pdf"]["source_url"], now["mine.pdf"]["license"]) == (None, None)
    assert (now["set.pdf"]["source_url"], now["set.pdf"]["license"]) == (None, "GPL-3.0")


async def test_unstated_is_known_by_its_name(authenticated_client):
    client = authenticated_client
    await apply(
        client,
        await upload(
            client,
            descriptor_pack({"a.pdf": (b"a", {"licenses": [{"name": "unstated"}]})}),
            "p.zip",
        ),
    )
    assert (await catalogue_files(client))["a.pdf"]["license"] is None


async def test_export_asks_as_much_for_many_files_as_for_one(authenticated_client):
    client = authenticated_client
    await apply(client, await upload(client, licensed_pack(), "p.zip"))
    hid = (await client.get("/api/hardware")).json()["items"][0]["id"]

    def asked() -> int:
        seen = []

        def note(conn, cursor, statement, *rest):
            seen.append(statement)

        event.listen(Engine, "before_cursor_execute", note)
        try:
            hardware_export.build(get_settings(), []).unlink()
        finally:
            event.remove(Engine, "before_cursor_execute", note)
        return len(seen)

    one_file = await anyio.to_thread.run_sync(asked)
    for n in range(8):
        await put(client, hid, f"{n}.pdf", bytes([n + 65]))
    # pack files without licences of their own: the pack's are looked up
    await anyio.to_thread.run_sync(without_own_licences)
    assert await anyio.to_thread.run_sync(asked) <= one_file


def without_own_licences() -> None:
    with base.sync_session() as s:
        s.execute(
            text(
                "insert into hardware_pack_files (file_id, pack) "
                "select id, 'p' from hardware_files on conflict do nothing"
            )
        )
        s.execute(text("update hardware_pack_files set licenses = null"))
        s.commit()
