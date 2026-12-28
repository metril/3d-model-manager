import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "b7e2c9a4d1f6"
_REV = "c8f3a1b5d9e2"


async def test_up_and_down(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        exists = "select to_regclass('guide_progress') is not null"
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval(exists)
        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert not await conn.fetchval(exists)
        await _run_alembic(sa_url, command.upgrade, _REV)
    finally:
        await conn.close()
