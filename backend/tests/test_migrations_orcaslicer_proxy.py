import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "c5d7e9f1a3b6"
_REV = "d6e8f0a2b4c7"


async def test_proxy_columns_round_trip(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "insert into virtual_printers (name, model, serial, access_code_enc, mode) "
            "values ('LAN', 'N1', 'S1', 'x', 'review')"
        )
    finally:
        await conn.close()
    await _run_alembic(sa_url, command.upgrade, _REV)
    conn = await asyncpg.connect(dsn)
    try:
        row = await conn.fetchrow(
            "select internal, serial_secondary, proxy_slot from virtual_printers"
        )
        assert row["internal"] is False  # existing rows are LAN printers
        assert row["serial_secondary"] is None and row["proxy_slot"] is None
        cols = {
            r["column_name"]
            for r in await conn.fetch(
                "select column_name from information_schema.columns where table_name='print_queue'"
            )
        }
        assert {"source", "slots"} <= cols
    finally:
        await conn.close()
    await _run_alembic(sa_url, command.downgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        cols = {
            r["column_name"]
            for r in await conn.fetch(
                "select column_name from information_schema.columns "
                "where table_name in ('print_queue', 'virtual_printers')"
            )
        }
        assert not ({"source", "slots", "internal", "serial_secondary", "proxy_slot"} & cols)
    finally:
        await conn.close()
