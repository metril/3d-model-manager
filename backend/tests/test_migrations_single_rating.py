import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "e7f9a1b3c5d8"
_REV = "a1c3e5f7b9d2"


async def test_single_rating_backfill(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "INSERT INTO printers (name, kind, host, serial, access_code_enc) "
            "VALUES ('p','bambu_lan','h','s','x')"
        )
        pid = await conn.fetchval("SELECT id FROM printers")

        async def arc(result="completed", verdict=None, override=None, quality=None, run="success"):
            j = await conn.fetchval(
                "INSERT INTO print_jobs (printer_id, state) VALUES ($1,'finished') RETURNING id",
                pid,
            )
            a = await conn.fetchval(
                "INSERT INTO print_archives (print_job_id, result, user_verdict, result_override,"
                " confirm_requested) VALUES ($1,$2,$3,$4,true) RETURNING id",
                j,
                result,
                verdict,
                override,
            )
            r = await conn.fetchval(
                "INSERT INTO prints (print_job_id, archive_id, source, quality, result)"
                " VALUES ($1,$2,'auto',$3,$4) RETURNING id",
                j,
                a,
                quality,
                run,
            )
            return a, r

        a_rej, r_rej = await arc(quality="reject")
        a_good, r_good = await arc(quality="good")
        a_rej_failed, _ = await arc(result="failed", quality="reject", run="fail")
        # conflict: verdict good + label reject -> verdict wins
        a_conf, r_conf = await arc(verdict="good", quality="reject")
        # verdict, no label -> label backfilled
        a_ver, r_ver = await arc(result="failed", verdict="bad", override=None)
        # older archived run (no verdict row of its own) rejected
        old = await conn.fetchval(
            "INSERT INTO prints (archive_id, source, quality, result)"
            " VALUES ($1,'auto','reject','success')"
            " RETURNING id",
            a_good,
        )
        manual = await conn.fetchval(
            "INSERT INTO prints (source, quality, result) VALUES ('manual','reject','success')"
            " RETURNING id"
        )
    finally:
        await conn.close()

    for _ in range(2):  # second pass: downgrade is a no-op, upgrade again -> idempotent
        await _run_alembic(sa_url, command.upgrade, _REV)
        conn = await asyncpg.connect(dsn)
        try:

            async def a_row(i, conn=conn):
                return await conn.fetchrow(
                    "SELECT user_verdict, user_verdict_source, result_override, confirm_requested,"
                    " verdict_at IS NOT NULL AS has_at FROM print_archives WHERE id=$1",
                    i,
                )

            async def p_row(i, conn=conn):
                return await conn.fetchrow("SELECT quality, result FROM prints WHERE id=$1", i)

            r = await a_row(a_rej)
            assert (r["user_verdict"], r["user_verdict_source"], r["result_override"]) == (
                "bad",
                "card",
                "failed",
            )
            assert r["confirm_requested"] is False and r["has_at"]
            assert dict(await p_row(r_rej)) == {"quality": "reject", "result": "fail"}
            r = await a_row(a_good)
            assert (r["user_verdict"], r["result_override"]) == ("good", None)
            r = await a_row(a_rej_failed)
            assert r["user_verdict"] == "bad" and r["result_override"] is None
            r = await a_row(a_conf)
            assert r["user_verdict"] == "good" and r["user_verdict_source"] is None
            assert dict(await p_row(r_conf)) == {"quality": "good", "result": "success"}
            assert dict(await p_row(r_ver)) == {"quality": "reject", "result": "fail"}
            assert (await p_row(old))["result"] == "fail"
            assert dict(await p_row(manual)) == {"quality": "reject", "result": "success"}
        finally:
            await conn.close()
        await _run_alembic(sa_url, command.downgrade, _PREV)
