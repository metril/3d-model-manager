# Development

How to build, test and change 3D Model Manager. To only run the app, see [install](install.md).

## Repo layout

| Path | What is in it |
|---|---|
| `backend/app/` | FastAPI app, Celery tasks and the printer service |
| `backend/alembic/` | Database migrations |
| `backend/tests/`, `backend/tests_e2e/` | Test suite and end-to-end tests |
| `web/` | React, TypeScript and Vite frontend |
| `extension/` | Browser extension ([its own page](../extension/README.md)) |
| `slicer/` | Headless slicer service around the OrcaSlicer CLI |
| `docker/` | Image build files and the container entrypoint |
| `compose*.yaml` | The Docker Compose stack |
| `scripts/` | Helper scripts for CI and testing |
| `docs/` | These pages |

## Run the backend

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

Start Postgres and Redis from the repo root. Copy the example settings first if you don't have a `.env` yet:

```sh
cp -n .env.example .env
docker compose up -d db redis
```

Then start the API. The backend does not read `.env`, so set the two addresses in your shell. These ports are the ones Compose publishes on your machine.

```sh
cd backend
export DATABASE_URL=postgresql+asyncpg://tdmm:tdmm@127.0.0.1:15432/tdmm
export REDIS_URL=redis://127.0.0.1:16379/0
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8080
```

The admin password is printed in the API log on the first start. Set `ADMIN_PASSWORD` before that start if you want to choose it.

Uploads are processed by a worker. Run it in a second terminal, in `backend/`, with the same two variables:

```sh
uv run celery -A app.tasks.celery_app worker -Q io,cpu
```

Run these only when you work on scheduled jobs or printers:

```sh
uv run celery -A app.tasks.celery_app beat
uv run python -m app.printerd
```

Files go to `backend/data/` and `backend/library/` by default.

## Run the frontend

You need Node 26, which is what CI uses.

```sh
cd web
npm install
npm run dev
```

The dev server forwards `/api` and `/mcp` to `http://localhost:8080`. Run the backend as above, or run the whole stack with `docker compose up -d --build`.

## Check your changes

### Backend

Tests need Docker, because they start their own Postgres, Redis and MinIO containers. Some also need these:

- gltfpack. Run `scripts/fetch-gltfpack.sh` once from the repo root. It needs npm.
- OSMesa for rendering on a machine without a GPU (`libosmesa6-dev` and `libgl1` on Debian or Ubuntu).
- ffmpeg. The camera test that needs it is skipped without it.

```sh
cd backend
uv run pytest -n auto
uv run ruff check .
uv run ruff format --check .
```

`-n auto` uses all your CPU cores. Each test worker gets its own containers, so keep new tests free of shared state.

The default run leaves out the end-to-end tests and the tests that call real websites.

### Frontend

```sh
cd web
npm run lint
npm run build
npm run test
```

`npm run build` is the real type check. Don't rely on `npx tsc --noEmit`: it checks nothing in this project and always passes.

`npm run test` also fails if a text key used in the code is missing from `web/src/i18n/locales/en.json`. The app ships in English only.

CI allows a fixed number of lint warnings (`OXLINT_BASELINE` in `.github/workflows/ci.yml`). Don't add new ones.

### Extension, slicer and docs

From the repo root:

```sh
node --test extension/test/*.test.js
(cd slicer && uv sync --extra dev && uv run pytest -q)
python3 scripts/check_md_links.py
```

The last command checks the relative links and heading anchors in the Markdown pages.

### End to end

```sh
scripts/e2e.sh
```

This builds the image, starts the core services and runs `backend/tests_e2e/` against them.

**Warning:** when it finishes, the script runs `docker compose down --volumes`, which deletes the stack's database. Don't run it where you keep a real install. `scripts/e2e.sh --keep-volumes` keeps the volumes.

The script also writes `ADMIN_PASSWORD` into `.env` if none is set.

In GitHub, this runs nightly, on demand, and on pull requests with the `run-e2e` label.

## Add a feature

A feature that stores something new usually touches these, in order:

1. A model in `backend/app/models/`.
2. A migration in `backend/alembic/versions/`. With the database running, `uv run alembic revision --autogenerate -m "add widgets"` writes a first draft. Read it before you keep it.
3. Request and response shapes in `backend/app/schemas/`.
4. An endpoint in `backend/app/api/`. Register a new router in `backend/app/api/__init__.py`.
5. Logic in `backend/app/services/`. Slow work goes in a task in `backend/app/tasks/`.
6. The API call in `web/src/api/`, then the page or component. Pages are listed in `web/src/routes.tsx`.
7. Screen text in `web/src/i18n/locales/en.json`.
8. Tests, and the page in `docs/` that covers the feature.

## Releases

[release-please](https://github.com/googleapis/release-please) makes the releases. It reads [Conventional Commits](https://www.conventionalcommits.org/) on `main`:

- `feat:` raises the minor version.
- `fix:` raises the patch version.
- `feat!:` or a `BREAKING CHANGE:` footer also raises the minor version while the project is below 1.0.
- `chore:`, `docs:`, `refactor:` and `test:` do not start a release on their own.

release-please keeps a release pull request open with the next version and changelog entry. Merging it publishes the release. That creates the `vX.Y.Z` tag, pushes the images and attaches the extension zips to the GitHub release. Don't edit `CHANGELOG.md` by hand.

### Images

Each push to `main` publishes `edge` and `sha-<short>` images. A release also publishes `latest`, `X.Y.Z`, `X.Y` and `X`. Image tags have no leading `v`. [Install](install.md) explains which tag to run.

The same tags go to all of these:

- `ghcr.io/metril/3d-model-manager`
- `ghcr.io/metril/3d-model-manager-slicer`
- `ghcr.io/metril/3d-model-manager-orcaslicer`
- `ghcr.io/metril/3d-model-manager-obico-ml`

Images are built for amd64 only. [ARM64 status](arm64-status.md) explains why.

`GET /api/health` reports the build you are running: a version number, `edge-<short sha>`, or `dev` for a local build.
