"""f2c7a9d4b6e1 up and down on a database that is in use."""

from __future__ import annotations

import json

import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "e1b6d4f8a357"
_REV = "f2c7a9d4b6e1"

_SCREW = {"category": "screw", "head": "socket", "thread": "#4-40", "length": 4.7625}
_BEARING = {"category": "bearing", "code": "688", "bore": 8, "outside_diameter": 16, "width": 4}


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        user = await conn.fetchval(
            "insert into users (username, email, role) values ('a', 'a@b.c', 'member') returning id"
        )
        add = (
            "insert into hardware_items (key, category, spec, name, search) "
            "values ($1, $2, $3, $4, '') returning id"
        )
        screw = await conn.fetchval(add, "s", "screw", json.dumps(_SCREW), "old screw")
        bearing = await conn.fetchval(add, "b", "bearing", json.dumps(_BEARING), "Bearing 688")
        source = await conn.fetchval(
            "insert into hardware_sources (hardware_id, brand, maker_key) "
            "values ($1, 'Acme', 'acme|') returning id",
            screw,
        )
        await conn.execute(
            "insert into blobs (hash, size, kind, format) values ($1, 1, 'mesh', 'stl')", "a" * 64
        )
        await conn.execute(
            "insert into hardware_files (hardware_id, source_id, blob_hash, name, kind, size) "
            "values ($1, $2, $3, 'a.stl', 'cad', 1)",
            screw,
            source,
            "a" * 64,
        )
        await conn.execute(
            "insert into hardware_stock (user_id, hardware_id, quantity) values ($1, $2, 3)",
            user,
            screw,
        )
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        revision = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1') returning id",
            model,
        )
        doc = json.dumps({"items": [{"id": "a", "hardware_id": screw, "source_id": source}]})
        await conn.execute(
            "insert into revision_guides (revision_id, doc) values ($1, $2)", revision, doc
        )

        async def held() -> list:
            tables = ("hardware_items", "hardware_sources", "hardware_files", "hardware_stock")
            return [await conn.fetchval(f"select count(*) from {t}") for t in tables]

        before = await held()
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await held() == before
        names = dict(await conn.fetch("select id, name from hardware_items"))
        assert names[screw] == 'Screw, socket head, #4-40 x 3/16"'
        assert names[bearing] == "Bearing 688, 8 x 16 x 4"
        search = await conn.fetchval("select search from hardware_items where id = $1", screw)
        assert " 3/16 " in search and " 4.7625 " in search and " acme " in search
        assert await conn.fetchval("select bool_or(changed) from hardware_items") is False
        # what an import leaves behind goes down with its tables
        await conn.execute(
            "insert into hardware_imports (user_id, state, filename) values ($1, 'done', 'a')", user
        )
        await conn.execute(
            "insert into hardware_pack_entries (hardware_id, pack, resource) values ($1, 'p', 't')",
            screw,
        )
        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert await held() == before
        assert not await conn.fetchval("select to_regclass('hardware_imports') is not null")
        assert await conn.fetchval("select doc from revision_guides")
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await held() == before
    finally:
        await conn.close()
