"""The ``profiles`` tools: copies instead of edits wherever a print would
change, own items only, limits that don't creep, exact undo."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile

import pytest
from sqlalchemy import select

from app.models import (
    PrintBatch,
    PrintQueueEntry,
    PrintRecipe,
    SliceJob,
    SlicerPipeline,
    SlicerProfile,
    SlicerVersion,
)
from app.models.enums import BlobFormat, ProfileKind, ProfileSource
from app.services import file_settings
from tests.test_mcp import app, audits, call, connect, rest  # noqa: F401 (fixtures)
from tests.test_queue_api import _model_and_revision

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

TOOLS = {
    "find_profiles",
    "get_profile",
    "compare_profiles",
    "save_profile",
    "restore_version",
    "list_recipes",
    "save_recipe",
}
PRINTER = "Box 0.4 nozzle"
SHIPPED_FILAMENT = {
    "nozzle_temperature": ["220"],
    "nozzle_temperature_range_low": ["190"],
    "nozzle_temperature_range_high": ["240"],
    "textured_plate_temp": ["55"],
    "filament_max_volumetric_speed": ["20"],
    "filament_start_gcode": ["; start\n"],
}


class World:
    def __init__(self, db, user, web, headers):
        self.db, self.user, self.web, self.h = db, user, web, headers

    async def add(self, row):
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def profile(self, name, kind=ProfileKind.FILAMENT, owner=None, data=None, **kw):
        kw.setdefault("source", ProfileSource.BUILTIN)
        owner = self.user.id if owner is None else owner
        if kw["source"] is ProfileSource.SYNCED:
            owner = None
        data = {"name": name, **(data or {})}
        return await self.add(
            SlicerProfile(name=name, kind=kind, data=data, created_by_user_id=owner, **kw)
        )

    async def mine(self, name="Mine", **data):
        """A user filament on the shipped preset."""
        if not await self.db.scalar(select(SlicerProfile.id).where(SlicerProfile.name == "PLA")):
            await self.profile("PLA", data=SHIPPED_FILAMENT, source=ProfileSource.SYNCED)
        return await self.profile(name, data={**SHIPPED_FILAMENT, "inherits": "PLA", **data})

    async def recipe(self, owner=None, filament=None, name="R"):
        printer = await self.profile(f"{name}-m", ProfileKind.PRINTER, data={})
        process = await self.profile(f"{name}-p", ProfileKind.PROCESS, data={})
        return await self.add(
            PrintRecipe(
                name=name,
                printer_profile_id=printer.id,
                process_profile_id=process.id,
                filament_profile_ids=[filament] if filament else [],
                bed_type="textured_plate",
                options={},
                created_by_user_id=self.user.id if owner is None else owner,
            )
        )

    async def queued(self, recipe=None, **kw):
        n = len((await self.db.scalars(select(PrintQueueEntry.id))).all())
        model, _ = await _model_and_revision(self.db, f"q{n}")
        return await self.add(
            PrintQueueEntry(
                model_id=model.id,
                recipe_id=recipe.id if recipe else None,
                position=n + 1,
                **kw,
            )
        )

    async def data(self, profile_id) -> dict:
        row = await self.db.get(SlicerProfile, profile_id, populate_existing=True)
        return row.data


@pytest.fixture
async def world(app, make_user, login_as, db_session):  # noqa: F811
    user = await make_user("member")
    web = await login_as(user)
    r = await web.post(
        "/api/settings/api-keys", json={"label": "k", "scopes": ["library", "profiles"]}
    )
    assert r.status_code == 201, r.text
    return World(db_session, user, web, {"X-API-Key": r.json()["key"]})


async def _ok(client, tool, **args):
    out, error = await call(client, tool, **args)
    assert error is None, error
    return out


async def _refused(client, tool, **args) -> str:
    out, error = await call(client, tool, **args)
    assert error is not None, out
    return f"{error['status']} {error['detail']}"


async def test_tools_are_listed_and_audited(app, world):  # noqa: F811
    async with connect(app, world.h) as client:
        assert {t.name for t in (await client.list_tools()).tools} >= TOOLS
        mine = await world.mine()
        await _ok(client, "find_profiles", kind="filament")
        await _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 230})
    assert [p["tool"] for _, p in await audits(world.db)] == ["save_profile"]


async def test_own_unused_profile_is_edited_in_place_and_undone_exactly(
    app,  # noqa: F811
    world,
):
    mine = await world.mine(post_process=["run me"], printhost_apikey="secret")
    before = await world.data(mine.id)
    async with connect(app, world.h) as client:
        out = await _ok(
            client,
            "save_profile",
            source_id=mine.id,
            set={"nozzle_temperature": 235, "filament_start_gcode": "M117 hi"},
        )
        assert out["saved_as_copy"] is False and out["id"] == mine.id
        after = await world.data(mine.id)
        assert after["nozzle_temperature"] == ["235"]
        assert after["filament_start_gcode"] == ["; start\nM117 hi"]
        assert after["post_process"] == ["run me"]

        read = await _ok(client, "get_profile", profile_id=mine.id, history=True)
        assert "secret" not in str(read) and "run me" not in str(read)
        assert read["history"][0]["by_ai"] is True
        await _ok(client, "restore_version", kind="profile", id=mine.id, version=1)
        assert await world.data(mine.id) == before

    r = await world.web.get(f"/api/profiles/{mine.id}/history")
    assert [(v["version"], v["by_ai"], v["by"]) for v in r.json()] == [
        (2, True, world.user.username),
        (1, True, world.user.username),
    ]
    # The person can redo it, and undo that too.
    r = await world.web.post(f"/api/profiles/{mine.id}/history/2/restore")
    assert r.status_code == 200, r.text
    assert r.json()["changed_by_ai"] is False
    assert await world.data(mine.id) == after
    r = await world.web.post(f"/api/profiles/{mine.id}/history/3/restore")
    assert await world.data(mine.id) == before


async def test_repeated_edits_and_copies_cannot_creep(app, world):  # noqa: F811
    mine = await world.mine()
    async with connect(app, world.h) as client:
        source = mine.id
        for _ in range(3):
            await _ok(client, "save_profile", source_id=source, set={"textured_plate_temp": 65})
            for key, value in [("textured_plate_temp", 66), ("nozzle_temperature", 241)]:
                assert "422" in await _refused(
                    client, "save_profile", source_id=source, set={key: value}
                )
            copy = await _ok(client, "save_profile", source_id=source, name=f"c{source}")
            source = copy["id"]
        flow = {"filament_max_volumetric_speed": 24}
        await _ok(client, "save_profile", source_id=source, set=flow)
        assert "422" in await _refused(
            client,
            "save_profile",
            source_id=source,
            set={"filament_max_volumetric_speed": 28.8},
        )


async def test_one_bad_key_saves_nothing(app, world):  # noqa: F811
    mine = await world.mine()
    before = await world.data(mine.id)
    async with connect(app, world.h) as client:
        why = await _refused(
            client,
            "save_profile",
            source_id=mine.id,
            set={
                "nozzle_temperature": 230,
                "post_process": "x",
                "Nozzle_Temperature": 1,
                "nozzle_temperature_range_high": 300,
                "filament_start_gcode": "G28",
            },
        )
        for key in ("post_process", "Nozzle_Temperature", "range_high", "filament_start_gcode"):
            assert key in why
        for reset in ["filament_start_gcode", "printhost_apikey"]:
            await _refused(client, "save_profile", source_id=mine.id, reset=[reset])
        await _refused(
            client, "save_profile", source_id=mine.id, set={str(i): 1 for i in range(41)}
        )
    assert await world.data(mine.id) == before
    assert await world.db.scalar(select(SlicerVersion.id)) is None


async def test_temperatures_need_a_shipped_parent(app, world):  # noqa: F811
    lone = await world.profile("Lone", data=dict(SHIPPED_FILAMENT))
    async with connect(app, world.h) as client:
        why = await _refused(
            client, "save_profile", source_id=lone.id, set={"nozzle_temperature": 221}
        )
        assert "shipped" in why
        read = await _ok(client, "get_profile", profile_id=lone.id, search="nozzle_temperature")
        assert all(not r["editable"] for r in read["settings"])


@pytest.mark.parametrize("who", ["system", "theirs"])
async def test_a_profile_that_isnt_yours_is_copied(app, world, make_user, who):  # noqa: F811
    mine = await world.mine()
    other = await make_user("member")
    if who == "system":
        src = await world.db.scalar(select(SlicerProfile).where(SlicerProfile.name == "PLA"))
    else:
        src = await world.profile(
            "Theirs",
            owner=other.id,
            data={**SHIPPED_FILAMENT, "inherits": "PLA", "post_process": ["x"]},
        )
    before = await world.data(src.id)
    async with connect(app, world.h) as client:
        out = await _ok(client, "save_profile", source_id=src.id, set={"nozzle_temperature": 200})
        assert out["saved_as_copy"] and out["id"] not in (src.id, mine.id)
        assert out["name"] == f"{src.name} (AI)"
        again = await _ok(client, "save_profile", source_id=src.id, set={"nozzle_temperature": 201})
        assert again["name"] == f"{src.name} (AI 2)"
        assert "403" in await _refused(
            client, "restore_version", kind="profile", id=src.id, version=1
        )
    assert await world.data(src.id) == before
    copy = await world.data(out["id"])
    assert "post_process" not in copy
    listed = (await world.web.get(f"/api/profiles/{out['id']}")).json()
    assert listed["changed_by_ai"] and listed["changed_by"] == world.user.username
    assert listed["created_by_user_id"] == world.user.id
    history = (await world.web.get(f"/api/profiles/{out['id']}/history")).json()
    assert history[0]["created"] is True
    r = await world.web.post(f"/api/profiles/{out['id']}/history/1/restore")
    assert r.status_code == 422


async def test_an_admin_gets_no_bypass(app, make_user, login_as, db_session, world):  # noqa: F811
    mine = await world.mine()
    admin = await make_user("admin")
    r = await (await login_as(admin)).post(
        "/api/settings/api-keys", json={"label": "a", "scopes": ["library", "profiles"]}
    )
    async with connect(app, {"X-API-Key": r.json()["key"]}) as client:
        out = await _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 200})
    assert out["saved_as_copy"]


USES = [
    "queue",
    "failed",
    "skipped",
    "file_settings",
    "slot_override",
    "batch",
    "file_batch",
    "pipeline",
    "slice_job",
    "their_recipe",
    "their_child",
]


@pytest.mark.parametrize("use", USES)
async def test_in_use_means_copy_and_the_queued_print_is_unchanged(
    app,  # noqa: F811
    world,
    make_user,
    seed_file,
    use,
):
    mine = await world.mine()
    other = await make_user("member")
    recipe = await world.recipe(filament=mine.id, owner=other.id if use == "their_recipe" else None)
    if use == "queue":
        await world.queued(recipe)
    elif use in ("failed", "skipped"):  # a person can retry or resume them
        await world.queued(recipe, state=use)
    elif use == "file_settings":
        await world.queued(slice_options={"base": "file"})
    elif use == "slot_override":
        await world.queued(slice_options={"overrides": {"filament_profile_ids": {"0": mine.id}}})
    elif use == "batch":
        await world.add(PrintBatch(name="b", recipe_id=recipe.id, quantity=1))
    elif use == "file_batch":
        await world.add(PrintBatch(name="f", quantity=1, options={"base": "file"}))
    elif use == "pipeline":
        await world.add(SlicerPipeline(name="l", recipe_id=recipe.id, steps=[]))
    elif use == "slice_job":
        model, revision = await _model_and_revision(world.db, "s")
        file = await seed_file(model, revision, "a.stl", b"solid")
        await world.add(SliceJob(file_id=file.id, recipe_id=recipe.id, state="queued"))
    elif use == "their_child":
        await world.profile("Child", owner=other.id, data={"inherits": "Mine"})
    before = await world.data(mine.id)
    async with connect(app, world.h) as client:
        out = await _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 200})
        assert out["saved_as_copy"] and out["reason"]
        assert await world.data(mine.id) == before
        assert "409" in await _refused(
            client, "restore_version", kind="profile", id=mine.id, version=1
        )
        row = await world.db.get(PrintRecipe, recipe.id, populate_existing=True)
        assert row.filament_profile_ids == [mine.id]
        if use in ("queue", "failed", "skipped", "batch", "pipeline", "slice_job"):
            edit = await _ok(client, "save_recipe", source_id=recipe.id, bed_type="cool_plate")
            assert edit["saved_as_copy"] and edit["id"] != recipe.id
            row = await world.db.get(PrintRecipe, recipe.id, populate_existing=True)
            assert row.bed_type == "textured_plate"


async def test_queueing_while_the_ai_edits_is_seen(app, world):  # noqa: F811
    """The check waits for a print being queued right now, then makes a copy."""
    mine = await world.mine()
    recipe = await world.recipe(filament=mine.id)
    model, _ = await _model_and_revision(world.db, "late")
    before = await world.data(mine.id)
    world.db.add(PrintQueueEntry(model_id=model.id, recipe_id=recipe.id, position=1))
    await world.db.flush()  # not committed yet
    async with connect(app, world.h) as client:
        task = asyncio.create_task(
            _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 200})
        )
        await asyncio.sleep(0.5)
        assert not task.done()
        await world.db.commit()
        out = await asyncio.wait_for(task, 10)
    assert out["saved_as_copy"]
    assert await world.data(mine.id) == before


async def test_edits_at_the_same_time_are_all_kept(app, world):  # noqa: F811
    mine = await world.mine()
    async with connect(app, world.h) as client:
        await asyncio.gather(
            _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 200}),
            _ok(client, "save_profile", source_id=mine.id, set={"textured_plate_temp": 60}),
        )
    data = await world.data(mine.id)
    assert data["nozzle_temperature"] == ["200"] and data["textured_plate_temp"] == ["60"]
    versions = await world.db.scalars(select(SlicerVersion.version).order_by(SlicerVersion.version))
    assert list(versions) == [1, 2]


async def test_the_ai_cannot_restore_what_it_may_not_set(app, world):  # noqa: F811
    mine = await world.mine()
    r = await world.web.patch(
        f"/api/profiles/{mine.id}/settings", json={"set": {"nozzle_temperature": ["300"]}}
    )
    assert r.status_code == 200, r.text
    hot = await world.data(mine.id)
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 230})
        why = await _refused(client, "restore_version", kind="profile", id=mine.id, version=2)
        assert "nozzle_temperature" in why
    assert (await world.data(mine.id))["nozzle_temperature"] == ["230"]
    r = await world.web.post(f"/api/profiles/{mine.id}/history/2/restore")
    assert r.status_code == 200, r.text
    assert await world.data(mine.id) == hot


async def test_speeds_stop_at_the_machine_limit(app, world):  # noqa: F811
    await world.profile(
        PRINTER,
        ProfileKind.PRINTER,
        data={"machine_max_speed_x": ["300"], "machine_max_speed_y": ["300"]},
        source=ProfileSource.SYNCED,
    )
    proc = await world.profile(
        "Proc",
        ProfileKind.PROCESS,
        data={"compatible_printers": [PRINTER], "outer_wall_speed": "100"},
    )
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=proc.id, set={"outer_wall_speed": 300})
        await _refused(client, "save_profile", source_id=proc.id, set={"outer_wall_speed": 301})
        other = await world.profile("Any", ProfileKind.PROCESS, data={})
        await _refused(client, "save_profile", source_id=other.id, set={"outer_wall_speed": 10})
        diff = await _ok(client, "compare_profiles", profile_ids=[proc.id, other.id])
        assert "outer_wall_speed" in [r["key"] for r in diff["rows"]]


async def test_recipes_create_edit_restore(app, world):  # noqa: F811
    mine = await world.mine()
    base = await world.recipe(filament=mine.id)
    async with connect(app, world.h) as client:
        made = await _ok(
            client,
            "save_recipe",
            name="New",
            printer_profile_id=base.printer_profile_id,
            process_profile_id=base.process_profile_id,
        )
        assert made["name"] == "New (AI)"
        edit = await _ok(
            client,
            "save_recipe",
            source_id=made["id"],
            bed_type="cool_plate",
            options={"timelapse": True},
        )
        assert edit["saved_as_copy"] is False
        await _ok(client, "restore_version", kind="recipe", id=made["id"], version=2)
        for bad in [{"bed_type": "lava"}, {"options": {"post_process": True}}]:
            await _refused(client, "save_recipe", source_id=made["id"], **bad)
        listed = (await _ok(client, "list_recipes"))["items"]
        row = next(r for r in listed if r["id"] == made["id"])
        assert row["bed_type"] == "textured_plate" and row["options"] == {}
        assert row["changed_by_ai"] and row["yours"]


async def test_an_ai_printer_copy_is_picked_last(world):
    for name in ("Aaa (AI)", "Box"):
        await world.profile(
            name, ProfileKind.PRINTER, data={}, printer_model="A1", printer_model_key="a1"
        )

    class Printer:
        model, nozzle_mm = "A1", None

    found = await world.db.run_sync(file_settings.resolve_printer_profile, Printer(), None)
    assert found.name == "Box"


# -- review fixes ----------------------------------------------------------


async def test_ai_edits_never_push_out_what_the_person_had(app, world):  # noqa: F811
    mine = await world.mine()

    async def person(value):
        r = await world.web.patch(
            f"/api/profiles/{mine.id}/settings", json={"set": {"nozzle_temperature": [value]}}
        )
        assert r.status_code == 200, r.text

    await person("215")
    before_ai = await world.data(mine.id)
    async with connect(app, world.h) as client:
        for i in range(52):
            await _ok(
                client,
                "save_profile",
                source_id=mine.id,
                set={"nozzle_temperature": 221 + i % 2},
            )
    rows = await world.db.scalars(select(SlicerVersion).order_by(SlicerVersion.version))
    versions = [v.version for v in rows]
    assert len(versions) == 50 and versions[:2] == [1, 2]  # the person's, the first AI one
    r = await world.web.post(f"/api/profiles/{mine.id}/history/2/restore")
    assert r.status_code == 200, r.text
    assert await world.data(mine.id) == before_ai


@pytest.mark.parametrize("tool", ["save_recipe", "restore_version"])
async def test_a_persons_saves_never_fail_because_of_the_ai(app, world, tool):  # noqa: F811
    recipe = await world.recipe()
    plates = ["cool_plate", "textured_plate", "engineering_plate"]

    async def person(offset):
        codes = []
        for i in range(12):
            r = await world.web.patch(
                f"/api/recipes/{recipe.id}",
                json={"bed_type": plates[(i + offset) % 3], "target_printer_model": f"m{i}"},
            )
            codes.append(r.status_code)
        return codes

    async with connect(app, world.h) as client:
        await _ok(client, "save_recipe", source_id=recipe.id, bed_type="high_temp_plate")

        async def ai():
            for i in range(12):
                args = (
                    {"source_id": recipe.id, "bed_type": plates[i % 3]}
                    if tool == "save_recipe"
                    else {"kind": "recipe", "id": recipe.id, "version": 1}
                )
                _, error = await call(client, tool, **args)
                assert error is None or error["status"] == 409, error

        *codes, _ = await asyncio.gather(person(0), person(1), person(2), ai())
    assert {c for run in codes for c in run} == {200}


async def test_a_busy_library_answers_the_ai_and_copies_need_no_lock(app, world):  # noqa: F811
    mine = await world.mine()
    shipped = await world.db.scalar(select(SlicerProfile.id).where(SlicerProfile.name == "PLA"))
    recipe = await world.recipe()
    model, _ = await _model_and_revision(world.db, "busy")
    world.db.add(PrintQueueEntry(model_id=model.id, recipe_id=recipe.id, position=1))
    await world.db.flush()  # holds the queue
    async with connect(app, world.h) as client:
        start = asyncio.get_running_loop().time()
        why = await _refused(
            client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 200}
        )
        assert "409" in why and asyncio.get_running_loop().time() - start < 6
        out = await _ok(client, "save_profile", source_id=shipped, set={"nozzle_temperature": 200})
        assert out["saved_as_copy"]
    await world.db.rollback()


async def test_edits_that_change_nothing(app, world, make_user):  # noqa: F811
    mine = await world.mine()
    recipe = await world.recipe()
    other = await make_user("member")
    theirs = await world.profile("Theirs", owner=other.id, data={"inherits": "PLA"})
    async with connect(app, world.h) as client:
        for source in (mine.id, theirs.id):
            out = await _ok(
                client, "save_profile", source_id=source, set={"nozzle_temperature": 220}
            )
            assert out == {
                "id": source,
                "name": out["name"],
                "saved_as_copy": False,
                "changed": [],
            }
        out = await _ok(client, "save_recipe", source_id=recipe.id, bed_type="textured_plate")
        assert out == {"id": recipe.id, "name": "R", "saved_as_copy": False}


async def test_speed_limits_come_from_the_listed_printers_that_exist(app, world):  # noqa: F811
    for name, top in (("Fast", "500"), ("Slow", "300")):
        await world.profile(
            name,
            ProfileKind.PRINTER,
            data={"machine_max_speed_x": [top], "machine_max_speed_y": [top]},
            source=ProfileSource.SYNCED,
        )
    proc = await world.profile(
        "Proc",
        ProfileKind.PROCESS,
        data={"compatible_printers": ["Fast", "Slow", "Not imported"]},
    )
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=proc.id, set={"outer_wall_speed": 300})
        await _refused(client, "save_profile", source_id=proc.id, set={"outer_wall_speed": 301})
        why = await _refused(
            client, "save_profile", source_id=proc.id, set={"compatible_printers": ["X"]}
        )
        assert "that printer's preset" in why


async def test_the_inherited_nil_can_be_reset_and_restored_to(app, world):  # noqa: F811
    nil = {"filament_retraction_length": ["nil"], "filament_z_hop": ["nil"]}
    await world.profile("Base", data={**SHIPPED_FILAMENT, **nil}, source=ProfileSource.SYNCED)
    mine = await world.profile("Child", data={"inherits": "Base"})
    before = await world.data(mine.id)
    values = {"filament_retraction_length": 1, "filament_z_hop": 0.4}
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=mine.id, set=values)
        await _ok(client, "restore_version", kind="profile", id=mine.id, version=1)
        assert await world.data(mine.id) == before
        await _ok(client, "save_profile", source_id=mine.id, set=values)
        await _ok(client, "save_profile", source_id=mine.id, reset=list(values))
    assert await world.data(mine.id) == {**before, **nil}


async def test_nil_is_refused_where_a_value_is_needed(app, world):  # noqa: F811
    await world.profile("Shipped", data=SHIPPED_FILAMENT, source=ProfileSource.SYNCED)
    await world.profile("Parent", data={"inherits": "Shipped", "nozzle_temperature": ["nil"]})
    mine = await world.profile("Child", data={"inherits": "Parent", "nozzle_temperature": ["220"]})
    before = await world.data(mine.id)
    async with connect(app, world.h) as client:
        await _refused(client, "save_profile", source_id=mine.id, reset=["nozzle_temperature"])
    assert await world.data(mine.id) == before


async def test_a_copy_says_where_it_came_from_and_what_came_along(
    app,  # noqa: F811
    world,
    make_user,
):
    await world.mine()
    other = await make_user("member")
    src = await world.profile(
        "Theirs",
        owner=other.id,
        data={
            **SHIPPED_FILAMENT,
            "inherits": "PLA",
            "nozzle_temperature": ["300"],
            "filament_end_gcode": ["G28\n"],
        },
    )
    expected = {
        "id": src.id,
        "name": "Theirs",
        "owner": other.username,
        "system": False,
        "outside_limits": ["nozzle_temperature"],
        "gcode": ["filament_end_gcode"],
        "no_limit": [],
        "no_limit_more": 0,
        "no_preset": False,
    }
    async with connect(app, world.h) as client:
        out = await _ok(client, "save_profile", source_id=src.id, name="Copy")
        assert out["copied_from"] == expected
        read = await _ok(client, "get_profile", profile_id=out["id"], history=True)
        assert read["history"][0]["copied_from"] == expected
        assert "422" in await _refused(
            client, "restore_version", kind="profile", id=out["id"], version=1
        )
    r = await world.web.get(f"/api/profiles/{out['id']}/history")
    assert r.json()[0]["created"] is True
    assert r.json()[0]["copied_from"]["gcode"] == ["filament_end_gcode"]


async def test_answers_stay_small(app, world):  # noqa: F811
    long = "M117 x\n" * 3000
    keys = {f"note_{i}": long for i in range(60)}
    big = [await world.profile(f"Big{i}", data={**keys, "n": f"{i}" + long}) for i in range(8)]
    recipe = await world.recipe()
    for i in range(30):
        await world.add(
            PrintRecipe(
                name=f"r{i:02}",
                printer_profile_id=recipe.printer_profile_id,
                process_profile_id=recipe.process_profile_id,
                filament_profile_ids=[None] * 32,
                bed_type="textured_plate",
                options={},
            )
        )
    async with connect(app, world.h) as client:
        for answer in (
            await _ok(client, "get_profile", profile_id=big[0].id),
            await _ok(client, "compare_profiles", profile_ids=[p.id for p in big]),
            await _ok(client, "list_recipes"),
        ):
            assert len(json.dumps(answer)) < 33_000
        page = await _ok(client, "list_recipes", page=2)
        assert page["total"] == 31 and len(page["items"]) == 1


@pytest.mark.parametrize("name", ["a\nb", "a\n", "x\u202ey", "a\u200bb", "a\tb"])
async def test_names_with_hidden_characters_are_refused(app, world, name):  # noqa: F811
    mine = await world.mine()
    recipe = await world.recipe()
    async with connect(app, world.h) as client:
        for tool, source in (("save_profile", mine.id), ("save_recipe", recipe.id)):
            assert "422" in await _refused(client, tool, source_id=source, name=name)


async def test_a_name_a_waiting_print_looks_for_is_not_taken(
    app,  # noqa: F811
    world,
    seed_file,
):
    mine = await world.mine()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({"layer_height": "0.2", "filament_settings_id": ["Wanted (AI)"]}),
        )
        zf.writestr("3D/3dmodel.model", "<model/>")
    model, revision = await _model_and_revision(world.db, "w")
    file = await seed_file(model, revision, "a.3mf", buf.getvalue(), blob_format=BlobFormat.THREEMF)
    await world.queued(file_id=file.id, slice_options={"base": "file"})
    async with connect(app, world.h) as client:
        why = await _refused(client, "save_profile", source_id=mine.id, name="Wanted")
        assert "waiting print" in why
        await _ok(client, "save_profile", source_id=mine.id, name="Other")


HOT = {
    "nozzle_temperature": ["320"],
    "textured_plate_temp": ["140"],
    "chamber_temperatures": ["69"],
    "filament_max_volumetric_speed": ["90"],
}
SAFE = {
    "nozzle_temperature": ["221"],
    "textured_plate_temp": ["56"],
    "chamber_temperatures": ["5"],
    "filament_max_volumetric_speed": ["21"],
}


async def _hot_parent(world, make_user):
    """Another person's profile far beyond the preset it comes from."""
    shipped = {**SHIPPED_FILAMENT, "chamber_temperatures": ["0"]}
    await world.profile("PLA", data=shipped, source=ProfileSource.SYNCED)
    other = await make_user("member")
    await world.profile("Hot", owner=other.id, data={**HOT, "inherits": "PLA"})
    return other


@pytest.mark.parametrize("owner", ["mine", "theirs"])
async def test_reset_cannot_take_a_parents_unsafe_value(app, world, make_user, owner):  # noqa: F811
    other = await _hot_parent(world, make_user)
    child = await world.profile(
        "Child", owner=other.id if owner == "theirs" else None, data={**SAFE, "inherits": "Hot"}
    )
    before = await world.data(child.id)
    async with connect(app, world.h) as client:
        for key in HOT:
            why = await _refused(client, "save_profile", source_id=child.id, reset=[key])
            assert "422" in why and key in why
    assert await world.data(child.id) == before
    assert len((await world.db.scalars(select(SlicerProfile.id))).all()) == 3


async def test_undo_cannot_go_back_to_a_parents_unsafe_value(app, world, make_user):  # noqa: F811
    await _hot_parent(world, make_user)
    child = await world.profile("Child", data={"inherits": "Hot"})
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=child.id, set=SAFE)
        why = await _refused(client, "restore_version", kind="profile", id=child.id, version=1)
        assert all(key in why for key in HOT)
    data = await world.data(child.id)
    assert {k: data[k] for k in SAFE} == SAFE


async def test_speeds_are_checked_on_reset_and_undo(app, world, make_user):  # noqa: F811
    await world.profile(
        PRINTER,
        ProfileKind.PRINTER,
        data={"machine_max_speed_x": ["300"], "machine_max_speed_y": ["300"]},
        source=ProfileSource.SYNCED,
    )
    other = await make_user("member")
    base = {"compatible_printers": [PRINTER], "outer_wall_speed": "900"}
    await world.profile("Fast", ProfileKind.PROCESS, owner=other.id, data=base)
    own = await world.profile(
        "Own", ProfileKind.PROCESS, data={"inherits": "Fast", "outer_wall_speed": "100"}
    )
    bare = await world.profile("Bare", ProfileKind.PROCESS, data={"inherits": "Fast"})
    async with connect(app, world.h) as client:
        why = await _refused(client, "save_profile", source_id=own.id, reset=["outer_wall_speed"])
        assert "outer_wall_speed" in why
        await _ok(client, "save_profile", source_id=bare.id, set={"outer_wall_speed": 100})
        why = await _refused(client, "restore_version", kind="profile", id=bare.id, version=1)
        assert "outer_wall_speed" in why


async def test_a_copy_lists_what_nothing_can_limit(app, world):  # noqa: F811
    hot = await world.profile("Lone", data={"nozzle_temperature": ["340"]})
    printer = await world.profile(
        "Box copy", ProfileKind.PRINTER, data={"machine_max_speed_x": ["99999"]}
    )
    async with connect(app, world.h) as client:
        for source, key in ((hot, "nozzle_temperature"), (printer, "machine_max_speed_x")):
            out = await _ok(client, "save_profile", source_id=source.id, name=f"c{source.id}")
            assert out["copied_from"]["no_limit"] == [key]
            assert out["copied_from"]["no_preset"] is True


async def test_history_names_nobody_across_removed_versions(app, world):  # noqa: F811
    mine = await world.mine()
    async with connect(app, world.h) as client:
        await _ok(client, "save_profile", source_id=mine.id, set={"nozzle_temperature": 230})
    for i in range(60):
        r = await world.web.patch(
            f"/api/profiles/{mine.id}/settings",
            json={"set": {"textured_plate_temp": [str(56 + i % 2)]}},
        )
        assert r.status_code == 200, r.text
    listed = (await world.web.get(f"/api/profiles/{mine.id}/history")).json()
    oldest = listed[-1]
    assert oldest["version"] == 1 and oldest["gap"] is True
    assert oldest["by_ai"] is False and oldest["by"] is None
    assert not any(e["gap"] for e in listed[:-1])


async def test_recipe_fields_are_reset_and_ids_listed(app, world):  # noqa: F811
    recipe = await world.recipe(filament=(await world.mine()).id)
    async with connect(app, world.h) as client:
        await _ok(client, "save_recipe", source_id=recipe.id, options={"timelapse": True})
        out = await _ok(
            client, "save_recipe", source_id=recipe.id, reset=["options", "filament_profile_ids"]
        )
        assert out["changed"] == ["filament_profile_ids", "options"]
        listed = await _ok(client, "list_recipes")
        assert listed["printers"] == []
        item = listed["items"][0]
        assert item["options"] == {} and item["filament_profile_ids"] == []
        newest = item["history"][0]
        assert newest["changed"] == ["filament_profile_ids", "options"]
        await _ok(client, "restore_version", kind="recipe", id=recipe.id, version=newest["version"])
        assert (await _ok(client, "list_recipes"))["items"][0]["options"] == {"timelapse": True}
        assert "not both" in await _refused(
            client, "save_recipe", source_id=recipe.id, options={}, reset=["options"]
        )
        assert "source_id" in await _refused(client, "save_recipe", name="n", reset=["bed_type"])
