import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "c4e8a2f6d9b1"
_REV = "f1b7d3a9c5e2"


async def _tables(dsn: str) -> set[str]:
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "select table_name from information_schema.tables where table_name like 'oauth_%'"
        )
        return {r["table_name"] for r in rows}
    finally:
        await conn.close()


async def test_oauth_tables_round_trip(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    assert await _tables(dsn) == set()
    await _run_alembic(sa_url, command.upgrade, _REV)
    assert await _tables(dsn) == {"oauth_grants", "oauth_tokens"}
    await _run_alembic(sa_url, command.downgrade, _PREV)
    assert await _tables(dsn) == set()
