import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "f1b7d3a9c5e2"
_REV = "a9d4c7e2f1b8"


async def test_passed_stages_are_marked(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        user = await conn.fetchval(
            "insert into users (username, role) values ('u', 'member') returning id"
        )
        for label, left in (
            ("gone", "-1 day"),
            ("day", "2 hours"),
            ("week", "3 days"),
            ("later", "30 days"),
        ):
            await conn.execute(
                "insert into api_tokens (token_hash, user_id, label, scopes, expires_at) "
                f"values ($1, $2, $1, '{{read}}', now() + interval '{left}')",
                label,
                user,
            )
        await _run_alembic(sa_url, command.upgrade, _REV)
        rows = await conn.fetch("select label, expiry_notified from api_tokens")
        assert dict(rows) == {"gone": 3, "day": 2, "week": 1, "later": 0}
        await _run_alembic(sa_url, command.downgrade, _PREV)
    finally:
        await conn.close()
