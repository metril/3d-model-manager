import json

import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "c3e8f1a6b924"
_REV = "d7a2c5e9f013"


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        user = await conn.fetchval("insert into users (username) values ('a') returning id")
        add = (
            "insert into hardware_items (key, category, spec, name, brand, part_number, hole_mm) "
            "values ($1, 'nut', '{}', 'n', $2, $3, $4) returning id"
        )
        made = await conn.fetchval(
            add, "nut|finish=black|material=a2|thread=m3", " Acme  Co ", "N-1", 4.0
        )
        bare = await conn.fetchval(add, "nut|thread=m3", None, None, None)

        await _run_alembic(sa_url, command.upgrade, _REV)
        keys = await conn.fetch(
            "select base_key from hardware_items where id = any($1) order by id", [made, bare]
        )
        assert [r["base_key"] for r in keys] == ["nut|thread=m3"] * 2
        sources = await conn.fetch("select hardware_id, maker_key, hole_mm from hardware_sources")
        assert [tuple(r) for r in sources] == [(made, "acme co|n-1", 4.0)]
        stock = "insert into hardware_stock (user_id, hardware_id, quantity) values ($1, $2, 1)"
        await conn.execute(stock, user, bare)
        try:
            await conn.execute(stock, user, bare)
            raise AssertionError("two rows of an unknown maker")
        except asyncpg.UniqueViolationError:
            pass

        await conn.execute("update print_jobs set skipped_objects = '[1]'")
        await conn.execute("update file_parts set object_ids = '[1]'")

        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'M') returning id"
        )
        rev = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'rev-001') "
            "returning id",
            model,
        )
        await conn.execute(
            "insert into revision_guides (revision_id, doc) values ($1, $2)",
            rev,
            '{"items": [{"id": "b", "source_id": 1, "quantity": 2}, {"id": "a"}], "x": 1}',
        )

        await _run_alembic(sa_url, command.downgrade, _PREV)
        doc = json.loads(await conn.fetchval("select doc from revision_guides"))
        assert doc == {"items": [{"id": "b", "quantity": 2}, {"id": "a"}], "x": 1}
        row = await conn.fetchrow("select * from hardware_items where id = $1", made)
        assert (row["brand"], row["part_number"], row["hole_mm"]) == (" Acme  Co ", "N-1", 4.0)
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select count(*) from hardware_sources") == 1
    finally:
        await conn.close()
