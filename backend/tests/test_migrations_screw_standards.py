"""a9d3c6f1b2e4 on stored entries: only a standard the drive contradicts changes."""

from __future__ import annotations

import json

import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "f2c7a9d4b6e1"
_REV = "a9d3c6f1b2e4"

# head, drive, stored, after
_CASES = [
    ("countersunk", "torx", "ISO 10642", "ISO 14581"),
    ("countersunk", "phillips", "ISO 10642", "ISO 7046-1"),
    ("countersunk", "pozidriv", "ISO 10642", "ISO 7046-1"),
    ("pan", "torx", "DIN 7985", "ISO 14583"),
    ("pan", "phillips", "DIN 7985", "DIN 7985"),
    ("countersunk", "hex", "ISO 10642", "ISO 10642"),
    ("countersunk", None, "ISO 10642", "ISO 10642"),
    ("countersunk", "torx", "DIN 7991", "DIN 7991"),
]


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        ids = []
        for n, (head, drive, stored, _) in enumerate(_CASES):
            spec = {"category": "screw", "head": head, "thread": "M4", "length": 10}
            spec |= {"drive": drive} if drive else {}
            ids.append(
                await conn.fetchval(
                    "insert into hardware_items (key, category, spec, name, standard, search) "
                    "values ($1, 'screw', $2, 'Screw', $3, '') returning id",
                    f"k{n}",
                    json.dumps(spec),
                    stored,
                )
            )
        await conn.execute(
            "insert into hardware_sources (hardware_id, brand, maker_key) "
            "values ($1, 'Acme', 'acme|')",
            ids[0],
        )
        for move, revision in ((command.upgrade, _REV), (command.downgrade, _PREV)):
            await _run_alembic(sa_url, move, revision)
            rows = {
                r["id"]: r
                for r in await conn.fetch("select id, standard, search from hardware_items")
            }
            assert [rows[i]["standard"] for i in ids] == [case[3] for case in _CASES]
            assert " iso14581 " in rows[ids[0]]["search"] and " acme " in rows[ids[0]]["search"]
            assert rows[ids[4]]["search"] == ""  # left alone
    finally:
        await conn.close()
