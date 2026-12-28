import asyncpg

from alembic import command
from tests.migration_helpers import _run_alembic

_PREV = "e9a4c2b7d5f1"
_REV = "c3e8f1a6b924"


async def test_up_and_down_with_rows(scratch_db) -> None:
    sa_url, dsn = scratch_db
    conn = await asyncpg.connect(dsn)
    try:
        await _run_alembic(sa_url, command.upgrade, _PREV)
        user = await conn.fetchval("insert into users (username) values ('a') returning id")
        model = await conn.fetchval(
            "insert into models (slug, name) values ('m', 'm') returning id"
        )
        revision = await conn.fetchval(
            "insert into revisions (model_id, number, dir_name) values ($1, 1, 'v1') returning id",
            model,
        )
        blob = "a" * 64
        await conn.execute(
            "insert into blobs (hash, size, kind, format) values ($1, 1, 'sliced', 'gcode_3mf')",
            blob,
        )
        file = await conn.fetchval(
            "insert into files (revision_id, blob_hash, rel_path, storage_path) "
            "values ($1, $2, 'p', 'p') returning id",
            revision,
            blob,
        )
        await conn.execute(
            "insert into file_parts (file_id, name, position) values ($1, 'gear', 0)", file
        )

        await conn.execute(
            "insert into file_parts (file_id, name, position) "
            "select $1, 'n', i from generate_series(1, 20000) i",
            file,
        )
        where = "select pg_relation_filenode('files'), pg_relation_filenode('file_parts')"
        before = await conn.fetchrow(where)

        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchrow(where) == before  # neither table was rewritten
        await conn.execute("update file_parts set plate = 2, part_key = 'k', part_print = 'p'")
        await conn.execute("update file_parts set part_hash = $1", blob)
        await conn.execute("update files set plate_parts_error = 'e', plate_parts_tries = 1")
        await conn.execute("update files set plate_parts_v = 1")
        add = "insert into guide_builds (model_id, revision_id, user_id) values ($1, $2, $3)"
        await conn.execute(add, model, revision, user)
        try:
            await conn.execute(add, model, revision, user)
            raise AssertionError("two open builds")
        except asyncpg.UniqueViolationError:
            pass
        await conn.execute("delete from revisions where id = $1", revision)
        assert await conn.fetchval("select revision_id from guide_builds") is None

        await _run_alembic(sa_url, command.downgrade, _PREV)
        assert not await conn.fetchval("select to_regclass('guide_builds') is not null")
        await _run_alembic(sa_url, command.upgrade, _REV)
        assert await conn.fetchval("select count(*) from guide_builds") == 0
    finally:
        await conn.close()
