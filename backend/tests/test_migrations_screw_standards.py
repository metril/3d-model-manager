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
    ("countersunk", "slotted", "ISO 10642", None),
    ("pan", "phillips", None, "ISO 7045"),
    ("pan", "pozidriv", None, "ISO 7045"),
    ("pan", "torx", None, "ISO 14583"),
    # stated by a file: main guessed nothing for a pan
    ("pan", "torx", "DIN 7985", "DIN 7985"),
    ("pan", "phillips", "DIN 7985", "DIN 7985"),
    ("pan", "slotted", None, None),
    ("pan", None, None, None),
    ("countersunk", "hex", "ISO 10642", "ISO 10642"),
    ("countersunk", None, "ISO 10642", "ISO 10642"),
    ("countersunk", "torx", "DIN 7991", "DIN 7991"),
]
# what a pan screw without a standard is not given one for
_NOT_GUESSED = [
    ({"thread": "#4-40"}, None),
    ({"self_tapping": True}, None),
    ({}, {"id": "a:b"}),  # a pack's own kind
]


def _spec(head: str, drive: str | None, **more) -> dict:
    spec = {"category": "screw", "head": head, "thread": "M4", "length": 10}
    return spec | ({"drive": drive} if drive else {}) | more


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        ids = []
        for n, (head, drive, stored, _) in enumerate(_CASES):
            spec = _spec(head, drive)
            ids.append(
                await conn.fetchval(
                    "insert into hardware_items (key, category, spec, name, standard, search) "
                    "values ($1, 'screw', $2, 'Screw', $3, '') returning id",
                    f"k{n}",
                    json.dumps(spec),
                    stored,
                )
            )
        others = []
        for n, (more, kind) in enumerate(_NOT_GUESSED):
            others.append(
                await conn.fetchval(
                    "insert into hardware_items (key, category, spec, name, pack_kind, search) "
                    "values ($1, 'screw', $2, 'Screw', $3, '') returning id",
                    f"o{n}",
                    json.dumps(_spec("pan", "torx", **more)),
                    kind and json.dumps(kind),
                )
            )
        user = await conn.fetchval(
            "insert into users (username, email, role) values ('a', 'a@b.c', 'member') returning id"
        )
        job = await conn.fetchval(
            "insert into hardware_imports (user_id, state, filename) "
            "values ($1, 'ready', 'a') returning id",
            user,
        )
        torx = _spec("countersunk", "torx")
        data = {"candidate": {"spec": torx, "standard": "ISO 10642", "pack_kind": None}}
        pan = _spec("pan", "torx")
        newer = {"candidate": {"spec": pan, "standard": None, "pack_kind": None}}
        undo = {
            "spec": [torx, torx],
            "standard": ["ISO 10642", "ISO 10642"],
            "pack_kind": [None, None],
        }
        made = {"files": [], "taken": [["item", ids[0], undo], ["file", 1, [2, "x"]]]}
        add_row = (
            "insert into hardware_import_rows (import_id, n, resource, line, status, data, made) "
            "values ($1, $2, 't', 1, 'new', $3, $4)"
        )
        for n, (row_data, row_made) in enumerate([(data, made), (newer, None)]):
            await conn.execute(
                add_row,
                job,
                n,
                json.dumps(row_data),
                row_made and json.dumps(row_made),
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
            assert " iso7045 " in rows[ids[4]]["search"]
            assert "iso10642" not in rows[ids[3]]["search"] and rows[ids[3]]["search"]
            assert rows[ids[7]]["search"] == ""  # left alone
            assert [rows[i]["standard"] for i in others] == [None] * len(others)
            kept = await conn.fetch("select data, made from hardware_import_rows order by n")
            first, second = (json.loads(r["data"])["candidate"]["standard"] for r in kept)
            assert (first, second) == ("ISO 14581", "ISO 14583")
            taken = json.loads(kept[0]["made"])["taken"]
            assert taken[0][2]["standard"] == ["ISO 14581", "ISO 14581"]
            assert taken[1] == ["file", 1, [2, "x"]]
    finally:
        await conn.close()
