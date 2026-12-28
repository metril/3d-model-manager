import json

import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic
from tests.test_migrations_guide_steps import DOC

_ROWS = "d4b7e1f9a2c6"  # steps become rows
_PREV = "d7a2c5e9f013"
_REV = "e1b6d4f8a357"

_PLACE = {"id": "p1", "item": "s", "at": [[0, 0, 0]], "axis": [0, 0, 1]}
_MOVE = {"component": "p1", "placements": None, "path": [[0, 0, 0], [0, 0, 9]]}


async def _steps(conn) -> list[tuple]:
    rows = await conn.fetch("select content, motion, summary from guide_steps order by step_id")
    return [tuple(json.loads(v) for v in row) for row in rows]


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, "c8f3a1b5d9e2")
    conn = await asyncpg.connect(dsn)
    try:
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        revision = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1') returning id",
            model,
        )
        await conn.execute(
            "insert into revision_guides (revision_id, version, doc) values ($1, 7, $2)",
            revision,
            json.dumps(DOC),
        )
        await _run_alembic(sa_url, command.upgrade, _PREV)
        before = await _steps(conn)
        # of the built-in entries, those used, changed, stocked, with a maker or in a
        # project stay
        used, changed, stocked, made, planned, finished = [
            r["id"] for r in await conn.fetch("select id from hardware_items order by id limit 6")
        ]
        user = await conn.fetchval(
            "insert into users (username, password_hash, role) values ('u', 'x', 'member') "
            "returning id"
        )
        stock = "insert into hardware_stock (user_id, hardware_id, quantity) values ($1, $2, $3)"
        await conn.execute(stock, user, stocked, 0)
        source = await conn.fetchval(
            "insert into hardware_sources (hardware_id, brand, part_number, maker_key) "
            "values ($1, 'ruthex', 'RX-M3', 'ruthex|rx-m3') returning id",
            made,
        )
        project = await conn.fetchval("insert into projects (name) values ('p') returning id")
        await conn.execute(
            "insert into project_items (project_id, kind, name, hardware_id, source_id) "
            "values ($1, 'purchased', 'x', $2, null)",
            project,
            planned,
        )
        await conn.execute(
            "insert into guide_builds (model_id, user_id, finished_at, taken) "
            "values ($1, $2, now(), $3)",
            model,
            user,
            json.dumps({"ticks": {}, "stock": [{"hardware_id": finished, "quantity": "1"}]}),
        )
        await conn.execute(
            "update hardware_items set notes = 'mine', updated_at = now() + interval '1 s' "
            "where id = $1",
            changed,
        )
        await conn.execute(
            "update revision_guides set doc = jsonb_set(doc, '{items}', $1)",
            json.dumps([{"id": "s", "hardware_id": used, "quantity": 1}]),
        )
        await _run_alembic(sa_url, command.upgrade, _REV)
        for content, motion, summary in await _steps(conn):
            assert summary["placed"] == []
            assert [a["places"] for a in content["actions"]] == [[]]
            assert [a["places"] for a in motion] == [[]]
        kept = await conn.fetch("select id, search, sort_key from hardware_items order by id")
        assert [r["id"] for r in kept] == [used, changed, stocked, made, planned, finished]
        assert " ruthex " in kept[3]["search"]
        assert await conn.fetchval("select count(*) from hardware_stock") == 1
        assert all(r["search"].strip() and r["sort_key"] for r in kept)

        # a place in step one, moved in step two
        for sid, key, value in (("one", "places", [_PLACE]), ("two", "moves", [_MOVE])):
            await conn.execute(
                "update guide_steps set content = jsonb_set(content, $2, $3), "
                "motion = jsonb_set(motion, $4, $3), summary = jsonb_set(summary, "
                "'{components,p1}', '1') where step_id = $1",
                sid,
                ["actions", "0", key],
                json.dumps(value),
                ["0", key],
            )
        for kind, ref, sid in (
            ("place", "p1", "one"),
            ("placed", "s", "one"),
            ("component", "p1", "two"),
        ):
            await conn.execute(
                "insert into guide_uses (revision_id, step_id, kind, ref, seq) "
                "values ($1, $2, $3, $4, 0)",
                revision,
                sid,
                kind,
                ref,
            )
        blob = "insert into blobs (hash, size, kind, format) values ($1, 1, 'mesh', 'stl')"
        await conn.execute(blob, "a" * 64)
        await conn.execute(
            "insert into part_holes (blob_hash, part_key, v, holes) values ($1, '', 1, '[]')",
            "a" * 64,
        )
        await conn.execute("delete from blobs")
        assert await conn.fetchval("select count(*) from part_holes") == 0

        # a file of the maker, drawn for it
        await conn.execute(blob, "b" * 64)
        file = await conn.fetchval(
            "insert into hardware_files (hardware_id, source_id, blob_hash, name, kind, size) "
            "values ($1, $2, $3, 'a.stl', 'cad', 1) returning id",
            made,
            source,
            "b" * 64,
        )
        await conn.execute(
            "update hardware_sources set cad_file_id = $1, cad_state = 'pending'", file
        )

        # kinds the schema before cannot read, used by a guide, a project and stock
        new = "insert into hardware_items (key, category, spec, name) "
        new += "values ($1, $2, $3, $4) returning id"
        clip = await conn.fetchval(new, "c", "custom", '{"category": "custom"}', "Clip")
        thumb = await conn.fetchval(
            new, "t", "screw", '{"category": "screw", "head": "thumb"}', "Thumb screw"
        )
        items = [
            {"id": "s", "hardware_id": used, "quantity": 1},
            {"id": "c", "hardware_id": clip, "quantity": 2},
            {"id": "t", "hardware_id": thumb, "name": "mine", "quantity": 1},
        ]
        await conn.execute(
            "update revision_guides set doc = jsonb_set(doc, '{items}', $1)", json.dumps(items)
        )
        await conn.execute(stock, user, clip, 3)
        await conn.execute(
            "insert into project_items (project_id, kind, hardware_id) "
            "values ($1, 'purchased', $2)",
            project,
            thumb,
        )

        await _run_alembic(sa_url, command.downgrade, _PREV)
        doc = json.loads(await conn.fetchval("select doc from revision_guides"))
        assert [(i["id"], i["hardware_id"], i.get("name")) for i in doc["items"]] == [
            ("s", used, None),
            ("c", None, "Clip"),
            ("t", None, "mine"),
        ]
        left = await conn.fetch("select id from hardware_items where id = any($1)", [clip, thumb])
        assert left == []
        names = await conn.fetch("select name from project_items where hardware_id is null")
        assert [r["name"] for r in names] == ["Thumb screw"]
        assert await conn.fetchval("select count(*) from hardware_stock") == 1
        assert await conn.fetchval("select brand from hardware_sources") == "ruthex"
        assert await _steps(conn) == before
        left = await conn.fetch(
            "select ref from guide_uses where ref in ('p1') or kind in ('place', 'placed')"
        )
        assert left == []
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select count(*) from part_holes") == 0
    finally:
        await conn.close()
