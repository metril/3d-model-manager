"""Printer targets in recipes, pages that neither repeat nor skip, write answers
without cursors, and texts that are true."""

# ruff: noqa: F811 -- fixtures are imported by name

from __future__ import annotations

import io
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image as PILImage
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine

from app.mcp_tools import answers
from app.mcp_tools import library as mcp_library
from app.models import File, PrintRecipe, SlicerVersion
from app.models.inventory import Spool
from app.models.printing import Printer
from tests.assembly_helpers import BASE, file_id, make_model, upload
from tests.oauth_helpers import (  # noqa: F401  (fixtures)
    RESOURCE,
    documents,
    make_flow,
    public_url,
)
from tests.test_mcp import app, call, connect, rest  # noqa: F401 (fixtures)
from tests.test_mcp_profiles import World, _ok, _refused

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

SCOPES = ["library", "profiles", "inventory", "slice", "files"]


@pytest.fixture
def person(make_user, login_as, db_session):
    async def _make(role="member", user=None, scopes=SCOPES):
        user = user or await make_user(role)
        web = await login_as(user)
        r = await web.post("/api/settings/api-keys", json={"label": "k", "scopes": scopes})
        assert r.status_code == 201, r.text
        return World(db_session, user, web, {"X-API-Key": r.json()["key"]})

    return _make


async def _printer(db, name="P") -> int:
    printer = Printer(
        name=name, model="A1", kind="bambu_lan", host="h", serial=name, access_code_enc="x"
    )
    db.add(printer)
    await db.commit()
    return printer.id


async def _targeted(world, printer_id, name="R"):
    recipe = await world.recipe(name=name)
    recipe.target_printer_id = printer_id
    await world.db.commit()
    return recipe


async def _target(db, recipe_id) -> int | None:
    return (await db.get(PrintRecipe, recipe_id, populate_existing=True)).target_printer_id


# -- printers ------------------------------------------------------------


async def test_an_owner_with_access_names_a_printer_in_a_recipe(app, person, make_group):
    world = await person()
    pid = await _printer(world.db)
    await make_group("g", members=[world.user], printer_access={pid: (True, False, False)})
    recipe = await _targeted(world, pid)
    async with connect(app, world.h) as client:
        listed = await _ok(client, "list_recipes", printer_id=pid)
        assert listed["printers"] == [{"id": pid, "name": "P", "model": "A1", "can_print": True}]
        copy = await _ok(client, "save_recipe", source_id=recipe.id, name="copy")
        assert await _target(world.db, copy["id"]) == pid
        out = await _ok(client, "save_recipe", source_id=recipe.id, bed_type="cool_plate")
        assert out["saved_as_copy"] is False
        new = await _ok(
            client,
            "save_recipe",
            name="new",
            printer_profile_id=recipe.printer_profile_id,
            process_profile_id=recipe.process_profile_id,
            target_printer_id=pid,
        )
        assert await _target(world.db, new["id"]) == pid
        version = (await _ok(client, "list_recipes"))["items"]
        newest = next(i for i in version if i["id"] == recipe.id)["history"][0]["version"]
        await _ok(client, "restore_version", kind="recipe", id=recipe.id, version=newest)
    # Naming only: the key itself gains nothing.
    r = await world.web.get("/api/settings/api-keys")
    assert sorted(r.json()[0]["scopes"]) == sorted(SCOPES)


@pytest.mark.parametrize("lacks", ["permission", "access"])
async def test_naming_a_printer_still_needs_permission_and_access(
    app, person, make_user, make_group, db_session, lacks
):
    user = await make_user("viewer" if lacks == "permission" else "member")
    pid = await _printer(db_session)
    await make_group(
        "g",
        permissions=["library:write", "inventory:write"],
        members=[user],
        printer_access={pid: (lacks != "access", False, False)},
    )
    world = await person(user=user, scopes=["library", "profiles"])
    recipe = await world.recipe()
    async with connect(app, world.h) as client:
        listed = await _ok(client, "list_recipes")
        assert listed["printers"][0]["can_print"] is False
        assert "403" in await _refused(client, "list_recipes", printer_id=pid)
        assert "403" in await _refused(
            client, "save_recipe", source_id=recipe.id, target_printer_id=pid
        )
    assert await _target(world.db, recipe.id) is None


async def test_an_admin_sees_the_same_printers_over_a_key_and_signed_in(
    app, make_flow, db_session, monkeypatch
):
    user, flow = await make_flow("admin")
    r = await flow.browser.post(
        "/api/settings/api-keys",
        json={"label": "k", "scopes": ["library", "profiles"]},
        headers={"Origin": "https://models.test"},
    )
    assert r.status_code == 201, r.text
    world = World(db_session, user, flow.browser, {"X-API-Key": r.json()["key"]})
    pid = await _printer(world.db)
    recipe = await world.recipe()
    async with connect(app, world.h) as client:
        by_key = (await _ok(client, "list_recipes"))["printers"]
    tokens = await flow.connect(scopes=("library", "profiles"), scope="library profiles")
    monkeypatch.setattr("tests.test_mcp.URL", RESOURCE)
    async with connect(app, {"Authorization": f"Bearer {tokens['access_token']}"}) as client:
        assert (await _ok(client, "list_recipes"))["printers"] == by_key
        assert by_key[0]["id"] == pid and by_key[0]["can_print"] is True
        await _ok(client, "save_recipe", source_id=recipe.id, target_printer_id=pid)
    assert await _target(world.db, recipe.id) == pid


# -- queries -------------------------------------------------------------


async def test_recipe_history_takes_the_same_queries_for_any_number(app, person):
    world = await person()

    async def add(i):
        recipe = await world.recipe(name=f"r{i}")
        async with connect(app, world.h) as client:
            await _ok(client, "save_recipe", source_id=recipe.id, bed_type="cool_plate")

    async def queries() -> int:
        seen = []

        def note(conn, cursor, statement, *_):
            seen.append(statement)

        async with connect(app, world.h) as client:
            event.listen(Engine, "before_cursor_execute", note)
            try:
                listed = await _ok(client, "list_recipes")
            finally:
                event.remove(Engine, "before_cursor_execute", note)
        assert all(i["history"][0]["changed"] == ["bed_type"] for i in listed["items"])
        return sum("slicer_versions" in s for s in seen)

    await add(0)
    one = await queries()
    for i in range(1, 5):
        await add(i)
    assert await queries() == one
    assert await world.db.scalar(select(SlicerVersion.id).limit(1))


# -- pages ---------------------------------------------------------------


def _read_all(data, keys, **kw):
    cursor = None
    while True:
        page = json.loads(answers.paged(data(), keys, cursor, **kw))
        yield page
        if not (cursor := page.get("next_cursor")):
            return


def test_pages_by_id_neither_repeat_nor_skip():
    items = [{"id": i, "name": f"{100 - i:03}" + "n" * 5000} for i in range(1, 31)]

    def changing():
        out = {"items": sorted(items, key=lambda x: x["name"])}
        # Between pages: one is added, and one already read is renamed.
        items.append({"id": len(items) + 1, "name": "000" + "n" * 5000})
        items[0]["name"] = "999"
        del items[1:2]
        items.append({"id": 100 + len(items), "name": "a"})
        return out

    seen = []
    for n, page in enumerate(_read_all(changing, ("items",), by_id=True)):
        seen += [i["id"] for i in page["items"]]
        assert n < 20
    assert len(seen) == len(set(seen))
    assert set(range(3, 31)) <= set(seen)


def test_pages_of_a_changing_order_say_to_start_again():
    data = {"items": [{"id": i, "name": "n" * 5000} for i in range(30)]}
    first = json.loads(answers.paged(data, ("items",), None))
    data["items"].insert(0, data["items"].pop())
    with pytest.raises(ToolError, match="without cursor"):
        answers.paged(data, ("items",), first["next_cursor"])


@pytest.mark.parametrize("by_id", [True, False])
def test_bad_foreign_and_far_cursors_are_refused(by_id):
    data = {"items": [{"id": i, "name": "n" * 5000} for i in range(30)]}
    first = json.loads(answers.paged(data, ("items",), None, by_id=by_id, of="a"))
    good = first["next_cursor"]
    tag = good.split("-")[0]
    far = f"{tag}-k.0.0.0.999" if by_id else good.rsplit(".", 1)[0] + ".999"
    for cursor, of in (("nonsense", "a"), ("1.2", "a"), (good, "b"), (far, "a")):
        with pytest.raises(ToolError, match="without cursor"):
            answers.paged(data, ("items",), cursor, by_id=by_id, of=of)


async def test_a_model_changed_between_pages_is_noticed(app, rest, person):
    world = await person()
    ids = []
    for i in range(4):
        body = {"name": f"m{i}", "description": "d" * 20_000}
        r = await rest.post(f"{BASE}/models", json=body, headers=world.h)
        ids.append(r.json()["id"])
    async with connect(app, world.h) as client:
        first = await _ok(client, "search_models")
        await _ok(client, "update_model", model_id=ids[0], changes={"name": "changed"})
        why = await _refused(client, "search_models", cursor=first["next_cursor"])
        assert "without cursor" in why
        first = await _ok(client, "search_models")
        why = await _refused(client, "search_models", q="m", cursor=first["next_cursor"])
        assert "without cursor" in why
        await _ok(client, "search_models", page=1, cursor=first["next_cursor"])


async def test_long_descriptions_and_tags_stay_small(app, person):
    world = await person()
    model = {
        "name": "big",
        "description": '"\\' * 10_000,
        "tags": [f"{i:03}" + '"' * 97 for i in range(100)],
        "metadata": {f"k{i}": '"' * 500 for i in range(50)},
    }
    async with connect(app, world.h) as client:
        made = await client.call_tool("create_model", {"model": model})
        assert not made.is_error, made.content[0].text
        made = made.content[0].text
        assert len(made) <= 50_000
        made = json.loads(made)
        assert "next_cursor" not in made and "get_model" in made["rest"]
        out = await client.call_tool("update_model", {"model_id": made["id"], "changes": {}})
        out = json.loads(out.content[0].text)
        assert "next_cursor" not in out and "get_model" in out["rest"]

        pieces: dict[str, str] = {}
        tags, metadata, cursor = [], {}, None
        for _ in range(20):
            extra = {"cursor": cursor} if cursor else {}
            raw = await client.call_tool("get_model", {"model_id": made["id"], **extra})
            raw = raw.content[0].text
            assert len(raw) <= 50_000
            page = json.loads(raw)
            if piece := page.get("piece"):
                pieces[piece["of"]] = pieces.get(piece["of"], "") + piece["json"]
            tags += page.get("tags", [])
            metadata |= page.get("metadata", {})
            if "description" in page:
                pieces["description"] = json.dumps(page["description"])
            if not (cursor := page.get("next_cursor")):
                break
    assert json.loads(pieces["description"]) == model["description"]
    assert tags == model["tags"]
    assert metadata == model["metadata"]


# -- texts ---------------------------------------------------------------


async def test_get_model_names_the_cover_and_move_is_not_all_or_nothing(app, rest, person):
    world = await person()
    mid, vid = await make_model(rest, world.h)
    await upload(rest, world.h, vid, "a.png", b"\x89PNG a")
    fid = await file_id(world.db, vid, "a.png")
    async with connect(app, world.h) as client:
        await _ok(client, "set_cover", model_id=mid, file_id=fid)
        assert (await _ok(client, "get_model", model_id=mid))["cover_file_id"] == fid
        tools = {t.name: t.description for t in (await client.list_tools()).tools}
        assert "all or nothing" not in tools["move_files"]
        assert "check them" not in tools["move_files"]
        assert "cover_file_id" in tools["set_cover"]
        assert "new one or a copy" in tools["save_recipe"]
        file = await world.db.get(File, fid)
        file.verified_at = None
        await world.db.commit()
        why = await _refused(client, "copy_file", file_id=fid, path="b.png")
        assert "shows it ready" not in why and "tell the person" in why


async def test_another_persons_spool_does_not_point_at_create_model(app, person):
    world, other = await person(), await person()
    spool = Spool(material_type="PLA", created_by_user_id=other.user.id)
    world.db.add(spool)
    await world.db.commit()
    async with connect(app, world.h) as client:
        _, error = await call(client, "save_spool", spool_id=spool.id, spool={})
    assert error["code"] == "not_owner" and "next" not in error


async def test_guide_texts_say_what_a_guide_writer_needs(app, person):
    world = await person()
    async with connect(app, world.h) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert "later actions" in json.dumps(tools["update_assembly_guide"].input_schema)
    assert "accept_changed" in tools["create_version"].description
    assert "before its placements" in tools["get_assembly"].description
    image = tools["get_guide_step_image"]
    assert "without arrows" in image.description and "not all" in image.description
    assert image.input_schema["properties"]["size"]["minimum"] == 256


def test_a_step_picture_can_be_smaller():
    out = io.BytesIO()
    PILImage.new("RGB", (1024, 1024)).save(out, format="PNG")
    png = out.getvalue()
    assert PILImage.open(io.BytesIO(mcp_library._fit(png, 512))).size == (512, 512)
    assert mcp_library._fit(png) == png


async def test_set_cover_refuses_a_trashed_revisions_file(app, rest, person):
    world = await person()
    mid, vid = await make_model(rest, world.h)
    await upload(rest, world.h, vid, "a.png", b"\x89PNG a")
    fid = await file_id(world.db, vid, "a.png")
    r = await rest.post(
        f"{BASE}/models/{mid}/versions", json={"base_version_id": vid}, headers=world.h
    )
    assert r.status_code == 201, r.text
    await world.db.execute(
        text("update revisions set deleted_at = now() where id = :i"), {"i": vid}
    )
    await world.db.commit()
    async with connect(app, world.h) as client:
        await _refused(client, "set_cover", model_id=mid, file_id=fid)
