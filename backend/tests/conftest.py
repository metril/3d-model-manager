"""Shared test fixtures: a real Postgres testcontainer + the real migration.

Per the M1 global constraints, DB tests run against REAL PostgreSQL via
testcontainers -- never mocked, never SQLite. The schema is created by
applying the actual Alembic baseline migration (not
``Base.metadata.create_all``), so these tests also validate the migration
itself.
"""

import asyncio
import os
import time
import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import blake3
import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.config import get_settings
from app.db import get_engine, get_sessionmaker
from app.main import create_app
from app.models import Base, Blob, File, Model, Revision, User
from app.models.enums import BlobFormat, BlobKind, UserRole
from app.security import hash_password
from app.storage.local import LocalStorageBackend
from app.tasks.base import get_sync_engine, get_sync_sessionmaker
from tests import corpus as corpus_module
from tests import shared_infra
from tests.corpus import CorpusPaths

BACKEND_DIR = Path(__file__).resolve().parent.parent

# tests/storage_containers.py (M3 Task 2) supplies the MinIO/dperson-samba
# container fixtures + smb_backend/s3_backend factory fixtures consumed by
# tests/test_storage_contract.py and Task 3/4's backend-specific tests.
pytest_plugins = (
    "tests.storage_containers",
    "tests.printer_fixtures",
    "tests.archive_fixtures",
    "tests.importer_fixtures",
    "tests.migration_helpers",
    "tests.auth_fixtures",
    "tests.oidc_fixtures",
    "tests.billing_fixtures",
    "tests.ha_fixtures",
)

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "correct horse battery staple"

# gltfpack WASM shim (M2 Task 1: scripts/fetch-gltfpack.sh; consumed starting
# Task 5's optimize_glb step). Prepending its bin dir to PATH once here, at
# module import time (conftest.py is imported exactly once per test
# session), lets `Settings.gltfpack_path`'s default of plain `"gltfpack"`
# resolve via normal PATH lookup -- mirroring how it resolves in the Docker
# image, where gltfpack is source-built straight onto PATH. A no-op until
# `scripts/fetch-gltfpack.sh` has been run at least once.
_GLTFPACK_BIN_DIR = BACKEND_DIR / ".tools" / "node_modules" / ".bin"
if _GLTFPACK_BIN_DIR.is_dir():
    os.environ["PATH"] = f"{_GLTFPACK_BIN_DIR}{os.pathsep}{os.environ.get('PATH', '')}"


# Conversions run in the test process, where they can be patched;
# tests/test_sandbox.py sets the limit it needs.
os.environ.setdefault("CONVERT_MEM_LIMIT", "0")


def pytest_configure(config: pytest.Config) -> None:
    """xdist controller: start the shared Postgres once, before workers."""
    config.tdmm_infra = None  # type: ignore[attr-defined]
    if hasattr(config, "workerinput") or config.option.collectonly:
        return
    n = getattr(config.option, "numprocesses", None)
    if n and getattr(config.option, "dist", "no") != "no":
        config.tdmm_infra = shared_infra.start_shared()  # type: ignore[attr-defined]


def pytest_configure_node(node) -> None:  # xdist hook
    info = getattr(node.config, "tdmm_infra", None)
    if info:
        node.workerinput["tdmm_infra"] = info


def pytest_unconfigure(config: pytest.Config) -> None:
    if not hasattr(config, "workerinput"):
        shared_infra.stop_shared()


def _shared_info(config: pytest.Config) -> tuple[dict | None, str]:
    wi = getattr(config, "workerinput", None)
    if not wi:
        return None, ""
    return wi.get("tdmm_infra"), wi["workerid"]


def _reset_settings_and_engine_caches() -> None:
    """``get_settings``/``get_engine``/``get_sessionmaker`` (API async world)
    and ``get_sync_engine``/``get_sync_sessionmaker`` (worker sync world, see
    ``app.tasks.base``) are all ``lru_cache``d process-wide singletons. Tests
    that repoint ``DATABASE_URL``/``REDIS_URL`` must clear all of
    them so fresh engines are built against the new URLs.
    """
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    get_sync_engine.cache_clear()
    get_sync_sessionmaker.cache_clear()


@pytest.fixture(scope="session")
def postgres_url(request: pytest.FixtureRequest) -> Iterator[str]:
    """One Postgres per session: a per-worker database on the controller's
    shared container under xdist, else this process's own container."""
    info, wid = _shared_info(request.config)
    if info:
        url = shared_infra.worker_postgres_url(info, wid)
        os.environ["DATABASE_URL"] = url
        _reset_settings_and_engine_caches()
        yield url
    else:
        with shared_infra.make_postgres() as container:
            url = container.get_connection_url(driver="asyncpg")
            os.environ["DATABASE_URL"] = url
            _reset_settings_and_engine_caches()
            yield url
    del os.environ["DATABASE_URL"]
    _reset_settings_and_engine_caches()


_REDIS_URL_STARTED: list[str] = []


@pytest.fixture(autouse=True)
def _flush_redis() -> Iterator[None]:
    """Redis state (e.g. printer status keyed by id, which restarts at 1 every
    test) must not leak between tests: with xdist/sharding the preceding test
    on a worker is arbitrary. Only flushes if this worker already started Redis.
    """
    yield
    if _REDIS_URL_STARTED:
        import redis as redis_lib

        c = redis_lib.Redis.from_url(_REDIS_URL_STARTED[0])
        c.flushall()
        c.close()


@pytest.fixture(scope="session")
def redis_url(request: pytest.FixtureRequest) -> Iterator[str]:
    """Start one Redis container for the whole test session (Task 6: SSE +
    Celery job-event publishing). fakeredis is deliberately not used -- the
    M1 global constraints require real infra for integration tests.
    """
    # Redis pub/sub channels ignore the db index, so each worker keeps its own container.
    with shared_infra.make_redis() as container:
        url = f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(container.port)}/0"
        os.environ["REDIS_URL"] = url
        _REDIS_URL_STARTED.append(url)
        _reset_settings_and_engine_caches()
        yield url
    _REDIS_URL_STARTED.clear()
    del os.environ["REDIS_URL"]
    _reset_settings_and_engine_caches()


@pytest.fixture(scope="session", autouse=True)
def _celery_eager_mode() -> None:
    """Run Celery tasks synchronously, in-process, for the whole test
    session (Task 6 interface decision) -- no worker process, no broker
    round trip; `.delay()`/`.apply_async()` just call the task body inline.
    `task_eager_propagates=True` so a genuinely unexpected exception inside a
    task surfaces as a normal test failure instead of only being recorded in
    the job's `error` column.
    """
    from app.tasks.celery_app import celery_app

    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True


@pytest.fixture(autouse=True)
def _results_can_be_read() -> None:
    """Eager tasks in two threads can leave this process-wide flag set, and then
    every later ``.get()`` on the worker fails."""
    from celery.result import _set_task_join_will_block

    _set_task_join_will_block(False)


@pytest.fixture(autouse=True)
def _one_rate_limit_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key rate limit counts per clock minute, so a test that runs across a
    minute boundary would never hit it. Each test stays in one window."""
    from app.services import api_key_limit

    now = time.time()
    monkeypatch.setattr(api_key_limit, "time", SimpleNamespace(time=lambda: now))


@pytest.fixture(autouse=True)
def _no_plugin_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opening OrcaSlicer with printers shared kicks off the plugin download in the
    background; no test may touch the network. The plugin tests call ``install`` directly."""
    from app.services import orcaslicer_plugin

    async def _noop(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(orcaslicer_plugin, "ensure", _noop)


@pytest.fixture(autouse=True)
def _short_archive_frame_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """archive_print (run eagerly by printerd tests on every terminal
    transition) would otherwise poll 12s for a camera frame that no test
    supplies. Tests that care patch ``attach_snapshot`` themselves or call
    ``archive_media.attach_snapshot`` directly with their own timeout."""
    from app.services import archive_media
    from app.tasks import archive as archive_task

    real = archive_media.attach_snapshot

    def quick(*args, **kwargs):
        kwargs.setdefault("timeout", 0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(archive_task, "attach_snapshot", quick)


@pytest.fixture(scope="session")
def migrated_db(postgres_url: str) -> str:
    """Apply the real baseline Alembic migration against the container."""
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(config, "head")
    return postgres_url


async def _record_blockers(pid: int, out: list[str]) -> None:
    """After 10s, note which connections block backend ``pid`` and their last statement."""
    await asyncio.sleep(10)
    async with get_engine().connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT pid, application_name, state, now() - xact_start AS age, query "
                "FROM pg_stat_activity WHERE pid = ANY(pg_blocking_pids(:pid))"
            ),
            {"pid": pid},
        )
        found = [dict(r._mapping) for r in rows]
        out.extend(str(r) for r in found)
        # Safety net: a leaked idle-in-transaction connection from a previous test
        # would otherwise fail every later test on this worker. Kill it, loudly.
        for r in found:
            if r["state"] == "idle in transaction":
                warnings.warn(f"terminating leaked idle-in-transaction backend: {r}", stacklevel=1)
                await conn.execute(text("SELECT pg_terminate_backend(:p)"), {"p": r["pid"]})


@pytest.fixture(autouse=True)
async def _truncate_all_tables(migrated_db: str) -> AsyncGenerator[None, None]:
    """Empty every app table before each test function runs."""
    from app.services import two_factor

    two_factor.reset_require_cache()  # in-process policy cache must not outlive the DB
    from app.services import redis_pool

    redis_pool.reset_pools()
    from app.services import ha_entities

    ha_entities.clear_cache()
    table_names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    engine = get_engine()
    blockers: list[str] = []
    # The outer cap covers waits that are not locks; its traceback shows where.
    async with asyncio.timeout(60), engine.begin() as conn:
        # A connection an earlier test left open would block TRUNCATE forever. Fail fast
        # and name it, rather than hang until pytest-timeout kills the whole worker.
        await conn.execute(text("SET LOCAL lock_timeout = '20s'"))
        pid = (await conn.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        watch = asyncio.create_task(_record_blockers(pid, blockers))
        try:
            await conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
        except DBAPIError as exc:
            raise RuntimeError(f"TRUNCATE blocked by: {blockers or 'unknown'}") from exc
        finally:
            watch.cancel()
        # Controller decision 4: tests that assume "no slicer" get it via a
        # seeded `server` row (the production default is slicer_enabled=true).
        # Per-field overlay keeps every other field at its default.
        await conn.execute(
            text("INSERT INTO settings (key, value) VALUES ('server', CAST(:v AS jsonb))"),
            {"v": '{"slicer_enabled": false}'},
        )
    yield


@pytest.fixture
async def db_session(_truncate_all_tables: None) -> AsyncGenerator[AsyncSession, None]:
    """A function-scoped async session against the migrated testcontainer DB."""
    async with get_sessionmaker()() as session:
        yield session


@pytest.fixture
async def client(migrated_db: str, redis_url: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    """An ASGI test client for the app, wired to the container DB + Redis."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ---------------------------------------------------------------------------
# Library-domain fixtures (Task 5): a real local storage backend rooted at a
# tmp_path, plus auth/seeding helpers shared by the models/revisions/
# tags/notes test modules.
# ---------------------------------------------------------------------------


@pytest.fixture
def library_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point ``LIBRARY_ROOT`` at a fresh tmp_path for this test.

    ``app.storage.registry.get_backend`` reads ``get_settings()`` fresh on
    every call (it's not baked into the app at ``create_app()`` time), so
    setting the env var and clearing the settings cache before the test body
    issues any HTTP request is sufficient -- fixture instantiation always
    completes before the test function body runs, regardless of the order
    ``client``/``library_root`` appear in a test's parameter list.
    """
    root = tmp_path / "library"
    root.mkdir()
    monkeypatch.setenv("LIBRARY_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def backend(library_root: Path) -> LocalStorageBackend:
    """A ``LocalStorageBackend`` on the same root the app is configured to
    use for this test (see ``library_root``).
    """
    return LocalStorageBackend(library_root)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point ``DATA_DIR`` (spool root, Task 6) at a fresh tmp_path for
    this test -- mirrors ``library_root`` above.
    """
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("DATA_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def printer_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Turn the printer feature flag on for this test, with a tmp
    ``DATA_DIR`` so the Fernet key (``app.crypto``) is isolated per
    test rather than shared/persisted across the suite.
    """
    pdata = tmp_path / "pdata"
    pdata.mkdir()
    monkeypatch.setenv("PRINTER_ENABLED", "true")
    monkeypatch.setenv("DATA_DIR", str(pdata))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        username=ADMIN_USERNAME, password_hash=hash_password(ADMIN_PASSWORD), role=UserRole.ADMIN
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def authenticated_client(client: httpx.AsyncClient, admin_user: User) -> httpx.AsyncClient:
    """The ``client`` fixture, already logged in as the seeded admin user.

    httpx's ``AsyncClient`` keeps a cookie jar, so every subsequent request
    on the same client instance carries the session cookie automatically.
    """
    response = await client.post(
        "/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 204
    return client


@pytest.fixture
def seed_file(
    db_session: AsyncSession, backend: LocalStorageBackend
) -> Callable[..., Awaitable[File]]:
    """Factory to plant a file directly (writing bytes via the backend +
    inserting Blob/File rows) without going through the upload endpoint
    (Task 6). Task 5's interface decision calls for exactly this: tests seed
    revision contents by hand.
    """

    async def _seed(
        model: Model,
        revision: Revision,
        rel_path: str,
        content: bytes,
        *,
        blob_format: BlobFormat = BlobFormat.STL,
        blob_kind: BlobKind = BlobKind.MESH,
    ) -> File:
        digest = blake3.blake3(content).hexdigest()
        storage_path = f"{model.slug}/{revision.dir_name}/{rel_path}"
        backend.write(storage_path, [content])

        blob = await db_session.get(Blob, digest)
        if blob is None:
            blob = Blob(hash=digest, size=len(content), kind=blob_kind, format=blob_format)
            db_session.add(blob)
            await db_session.flush()

        file = File(
            revision_id=revision.id,
            blob_hash=digest,
            rel_path=rel_path,
            storage_path=storage_path,
            verified_at=datetime.now(UTC),
        )
        db_session.add(file)
        await db_session.commit()
        await db_session.refresh(file)
        return file

    return _seed


# ---------------------------------------------------------------------------
# Processing-pipeline fixtures (M2 Task 1): a real on-disk copy of every
# ``tests.corpus`` builder, written once for the whole session.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> CorpusPaths:
    """Write every ``tests.corpus`` fixture to disk once per session (all
    builders are deterministic and pure, so sharing one copy across every
    test that needs it is safe)."""
    root = tmp_path_factory.mktemp("corpus")

    box_stl = root / "box.stl"
    box_stl.write_bytes(corpus_module.box_stl())
    box_obj = root / "box.obj"
    box_obj.write_bytes(corpus_module.box_obj())
    box_3mf_generic = root / "box_generic.3mf"
    box_3mf_generic.write_bytes(corpus_module.box_3mf_generic())
    box_3mf_meter = root / "box_meter.3mf"
    box_3mf_meter.write_bytes(corpus_module.box_3mf_meter())
    box_3mf_bambu = root / "box_bambu.3mf"
    box_3mf_bambu.write_bytes(corpus_module.box_3mf_bambu())
    box_3mf_bambu_with_thumb = root / "box_bambu_with_thumb.3mf"
    box_3mf_bambu_with_thumb.write_bytes(corpus_module.box_3mf_bambu_with_thumb())
    sliced_gcode_3mf = root / "sliced.gcode.3mf"
    sliced_gcode_3mf.write_bytes(corpus_module.sliced_gcode_3mf())
    sliced_gcode_3mf_missing_index = root / "sliced_missing_index.gcode.3mf"
    sliced_gcode_3mf_missing_index.write_bytes(corpus_module.sliced_gcode_3mf_missing_index())
    bambu_gcode = root / "plate_1.gcode"
    bambu_gcode.write_bytes(corpus_module.bambu_gcode())
    box_step = root / "box.step"
    corpus_module.box_step(box_step)
    box_iges = root / "box.iges"
    corpus_module.box_iges(box_iges)
    red_png = root / "red.png"
    red_png.write_bytes(corpus_module.red_png())
    red_webp = root / "red.webp"
    red_webp.write_bytes(corpus_module.red_webp())

    return CorpusPaths(
        box_stl=box_stl,
        box_obj=box_obj,
        box_3mf_generic=box_3mf_generic,
        box_3mf_meter=box_3mf_meter,
        box_3mf_bambu=box_3mf_bambu,
        box_3mf_bambu_with_thumb=box_3mf_bambu_with_thumb,
        sliced_gcode_3mf=sliced_gcode_3mf,
        sliced_gcode_3mf_missing_index=sliced_gcode_3mf_missing_index,
        bambu_gcode=bambu_gcode,
        box_step=box_step,
        box_iges=box_iges,
        red_png=red_png,
        red_webp=red_webp,
    )


@pytest.fixture(autouse=True)
def _reset_tz_cache() -> Iterator[None]:
    """``tz.default_name`` caches the app time zone for 30 s per process."""
    from app.services import tz

    tz.reset_cache()
    yield
    tz.reset_cache()
