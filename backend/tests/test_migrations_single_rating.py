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

        async def arc(
            result="completed",
            verdict=None,
            override=None,
            quality=None,
            run="success",
            source=None,
            token=None,
            reason=None,
        ):
            j = await conn.fetchval(
                "INSERT INTO print_jobs (printer_id, state) VALUES ($1,'finished') RETURNING id",
                pid,
            )
            a = await conn.fetchval(
                "INSERT INTO print_archives (print_job_id, result, user_verdict, result_override,"
                " user_verdict_source, confirm_token, confirm_requested)"
                " VALUES ($1,$2,$3,$4,$5,$6,true) RETURNING id",
                j,
                result,
                verdict,
                override,
                source,
                token,
            )
            r = await conn.fetchval(
                "INSERT INTO prints"
                " (print_job_id, archive_id, source, quality, result, failure_reason)"
                " VALUES ($1,$2,'auto',$3,$4,$5) RETURNING id",
                j,
                a,
                quality,
                run,
                reason,
            )
            return a, r

        a_rej, r_rej = await arc(quality="reject")
        a_good, r_good = await arc(quality="good")
        a_rej_failed, _ = await arc(result="failed", quality="reject", run="fail")
        # conflict: verdict good + label reject -> verdict wins
        a_conf, r_conf = await arc(verdict="good", quality="reject")
        # verdict, no label -> label backfilled
        a_ver, r_ver = await arc(result="failed", verdict="bad", override=None)
        # automatic verdicts lose to a user's label; explicit ones win
        a_auto, r_auto = await arc(
            result="completed",
            verdict="bad",
            override="failed",
            quality="good",
            run="fail",
            source="plate_clear",
            reason="old",
        )
        a_apinull, r_apinull = await arc(
            verdict="good", quality="reject", source="api", token="tok"
        )
        a_explicit, r_explicit = await arc(verdict="good", quality="reject", source="dialog")
        # an existing bad verdict the user later overrode: results stay as they are
        a_oldbad, r_oldbad = await arc(
            verdict="bad", override="completed", run="success", source="card"
        )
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
            assert dict(await p_row(r_ver)) == {
                "quality": "reject",
                "result": "success",
            }  # untouched
            assert (await p_row(old))["result"] == "fail"
            r = await a_row(a_auto)
            assert (r["user_verdict"], r["user_verdict_source"]) == ("good", "card")
            assert r["result_override"] is None
            assert dict(await p_row(r_auto)) == {"quality": "good", "result": "success"}
            assert (
                await conn.fetchval("SELECT failure_reason FROM prints WHERE id=$1", r_auto)
            ) is None
            r = await a_row(a_apinull)
            assert (r["user_verdict"], r["user_verdict_source"], r["result_override"]) == (
                "bad",
                "card",
                "failed",
            )
            assert await conn.fetchval(
                "SELECT confirm_token_used_at IS NOT NULL FROM print_archives WHERE id=$1",
                a_apinull,
            )
            r = await a_row(a_explicit)
            assert (r["user_verdict"], r["user_verdict_source"]) == ("good", "dialog")
            assert dict(await p_row(r_explicit)) == {"quality": "good", "result": "success"}
            r = await a_row(a_oldbad)
            assert r["user_verdict"] == "bad" and r["result_override"] == "completed"
            assert dict(await p_row(r_oldbad)) == {"quality": "reject", "result": "success"}
            assert dict(await p_row(manual)) == {"quality": "reject", "result": "success"}
        finally:
            await conn.close()
        await _run_alembic(sa_url, command.downgrade, _PREV)
