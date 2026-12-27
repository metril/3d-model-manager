"""Speed only: nothing here changes what is checked.

Each case still starts from an empty database with its own users, items and
clients. Two costs that are not under test are shared or cut:

* the app is built once per worker. FastAPI works out every route's models on
  an app's first requests, which took longer than the case itself.
* password hashing uses the cheapest argon2 parameters.
* the database is emptied by deleting rows, not by truncating some 80 tables.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from functools import lru_cache

import httpx
import pytest
from argon2 import PasswordHasher
from sqlalchemy import text

from app import security
from app.db import get_engine
from app.main import create_app
from app.models import Base
from app.services import ha_entities, redis_pool, two_factor

_shared_app = lru_cache(create_app)
_cheap = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture(autouse=True)
def _cheap_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_hasher", _cheap)
    monkeypatch.setattr("tests.auth_fixtures.create_app", _shared_app)


@pytest.fixture
async def client(migrated_db: str, redis_url: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    transport = httpx.ASGITransport(app=_shared_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# Sequences owned by a column restart, as TRUNCATE ... RESTART IDENTITY does.
_RESTART = text(
    "SELECT setval(s.seqrelid::regclass, s.seqstart, false) FROM pg_sequence s "
    "JOIN pg_depend d ON d.objid = s.seqrelid AND d.classid = 'pg_class'::regclass "
    "AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')"
)


@pytest.fixture(autouse=True)
async def _truncate_all_tables(migrated_db: str) -> None:
    """Replaces the fixture in ``tests/conftest.py``: same empty start, same
    seeded ``server`` row, same cache resets."""
    two_factor.reset_require_cache()
    redis_pool.reset_pools()
    ha_entities.clear_cache()
    async with get_engine().begin() as conn:
        await conn.execute(text("SET LOCAL lock_timeout = '20s'"))
        # Skips foreign-key triggers, so the order of the deletes doesn't matter.
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        for table in Base.metadata.sorted_tables:
            await conn.exec_driver_sql(f'DELETE FROM "{table.name}"')
        await conn.execute(_RESTART)
        await conn.execute(
            text("INSERT INTO settings (key, value) VALUES ('server', CAST(:v AS jsonb))"),
            {"v": '{"slicer_enabled": false}'},
        )
