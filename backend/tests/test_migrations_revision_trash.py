import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "c5b9e2d7a4f1"
_REV = "a7d3e9f1c5b2"


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        await conn.execute(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1')", model
        )
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select deleted_at from revisions") is None
        await _run_alembic(sa_url, command.downgrade, _PREV)
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select count(*) from revisions") == 1
    finally:
        await conn.close()


async def test_down_drops_only_the_finished_rows_that_clash(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _REV)
        rows = {}
        for slug, states in (
            ("waits", ("done", "waiting", "done")),
            ("twice", ("done", "done")),
            ("once", ("done",)),
        ):
            model = await conn.fetchval(
                "insert into models (slug, name) values ($1, $1) returning id", slug
            )
            rows[slug] = [
                await conn.fetchval(
                    "insert into print_queue (model_id, position, state) values ($1, 1, $2) "
                    "returning id",
                    model,
                    state,
                )
                for state in states
            ]
        await _run_alembic(sa_url, command.downgrade, _PREV)
        kept = [r["id"] for r in await conn.fetch("select id from print_queue order by id")]
        assert kept == [rows["waits"][1], rows["twice"][1], rows["once"][0]]
    finally:
        await conn.close()
