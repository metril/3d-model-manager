import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "d6e8f0a2b4c7"
_REV = "e7f9a1b3c5d8"


async def test_file_parts_round_trip(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _REV)
    conn = await asyncpg.connect(dsn)
    try:
        assert await conn.fetchval("select to_regclass('file_parts')") is not None
        idx = {
            r["indexname"]
            for r in await conn.fetch(
                "select indexname from pg_indexes where tablename='file_parts'"
            )
        }
        assert {"ix_file_parts_file_id", "ix_file_parts_part_file_id"} <= idx
    finally:
        await conn.close()
    await _run_alembic(sa_url, command.downgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        assert await conn.fetchval("select to_regclass('file_parts')") is None
    finally:
        await conn.close()
