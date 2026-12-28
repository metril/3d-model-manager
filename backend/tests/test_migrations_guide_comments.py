import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "d4b7e1f9a2c6"
_REV = "e9a4c2b7d5f1"


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        pid = await conn.fetchval("insert into projects (name) values ('p') returning id")
        await conn.execute(
            "insert into project_items (project_id, kind, name, notes) "
            "values ($1, 'purchased', 'screw', 'n')",
            pid,
        )
        await _run_alembic(sa_url, command.upgrade, _REV)
        await conn.execute("update project_items set guide_ref = 'item:a', guide_values = '{}'")
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        revision = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1') returning id",
            model,
        )
        await conn.execute(
            "insert into guide_comments (revision_id, body) values ($1, 'hi')", revision
        )
        await conn.execute("delete from revisions where id = $1", revision)
        assert await conn.fetchval("select count(*) from guide_comments") == 0
        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert await conn.fetchval("select notes from project_items") == "n"
        assert not await conn.fetchval("select to_regclass('guide_comments') is not null")
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select name from project_items") == "screw"
    finally:
        await conn.close()
