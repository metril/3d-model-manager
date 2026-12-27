import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "a7c3e9f1b5d2"
_REV = "b8d1f4a6c2e9"


async def test_keep_print_history_up_down_with_data(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        pid = await conn.fetchval(
            "insert into printers (name, kind, host, serial, access_code_enc)"
            " values ('Garage', 'bambu_lan', 'h', 's', 'x') returning id"
        )
        job = await conn.fetchval(
            "insert into print_jobs (printer_id, state) values ($1, 'finished') returning id", pid
        )
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select printer_id from print_jobs where id=$1", job) == pid
        await conn.execute("update print_jobs set printer_name='Garage' where id=$1", job)
        await conn.execute("delete from printers where id=$1", pid)
        assert await conn.fetchval("select printer_id from print_jobs where id=$1", job) is None

        await _run_alembic(sa_url, command.downgrade, _PREV)
        row = await conn.fetchrow(
            "select p.name, p.enabled from print_jobs j join printers p on p.id = j.printer_id"
            " where j.id=$1",
            job,
        )
        assert (row["name"], row["enabled"]) == ("Garage (deleted)", False)
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select count(*) from print_jobs") == 1
    finally:
        await conn.close()
