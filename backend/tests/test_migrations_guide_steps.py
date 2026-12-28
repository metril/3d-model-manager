import json

import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "c8f3a1b5d9e2"
_REV = "d4b7e1f9a2c6"


def _step(sid: str) -> dict:
    return {
        "id": sid,
        "title": sid,
        "text": "t",
        "minutes": 2,
        "difficulty": None,
        "warnings": [],
        "photos": [{"path": "p.jpg", "caption": ""}],
        "hardware": [{"item": "s", "quantity": 1.5, "where": ""}],
        "parts": [{"part": "p", "quantity": 1}],
        "actions": [
            {
                "id": f"{sid}a",
                "text": "go",
                "adds": [{"component": "c", "placements": [1]}],
                "moves": [],
                "camera": None,
            }
        ],
    }


DOC = {
    "notes": [],
    "parts": [],
    "items": [],
    "tools": [],
    "sections": [
        {"id": "a", "title": "A", "steps": [_step("one"), _step("two")]},
        {"id": "b", "title": "B", "steps": []},
    ],
}


async def test_guides_move_to_rows_and_back(scratch_db) -> None:
    sa_url, dsn = scratch_db
    await _run_alembic(sa_url, command.upgrade, _PREV)
    conn = await asyncpg.connect(dsn)
    try:
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        revision = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1') returning id",
            model,
        )
        await conn.execute(
            "insert into revision_guides (revision_id, version, doc) values ($1, 7, $2)",
            revision,
            json.dumps(DOC),
        )
        await _run_alembic(sa_url, command.upgrade, _REV)
        rows = await conn.fetch(
            "select step_id, section_id, position, version from guide_steps order by position"
        )
        first = 1 << 40  # positions are apart
        assert [tuple(r) for r in rows] == [
            ("one", "a", first, 7),
            ("two", "a", first + (1 << 20), 7),
        ]
        uses = await conn.fetch("select kind, ref from guide_uses where step_id = 'one'")
        assert {tuple(r) for r in uses} == {
            ("photo", "p.jpg"),
            ("part", "p"),
            ("item", "s"),
            ("action", "onea"),
            ("component", "c"),
            ("placement", "1:c"),
        }
        head = json.loads(await conn.fetchval("select doc from revision_guides"))
        assert head["sections"] == [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
        assert await conn.fetchval("select size from revision_guides") > 0

        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert json.loads(await conn.fetchval("select doc from revision_guides")) == DOC
        await _run_alembic(sa_url, command.upgrade, _REV)
    finally:
        await conn.close()
