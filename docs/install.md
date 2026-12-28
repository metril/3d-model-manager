# Install and upgrade

Get 3D Model Manager running with Docker Compose, and upgrade it later.

## What you need

- A Linux machine with an x86-64 (amd64) processor. There are no arm64 images yet, so a Raspberry Pi won't work. [Why](arm64-status.md).
- Docker with the Compose plugin, version 2.24 or newer. Check with `docker compose version`.
- Git.
- Enough memory for several containers. Some are capped high: see [resource limits](configuration.md#resource-limits).

## Install

1. Get the files for the current release.

   <!-- x-release-please-start-version -->

   ```sh
   git clone --branch v0.51.0 https://github.com/metril/3d-model-manager.git
   cd 3d-model-manager
   cp .env.example .env
   ```

   <!-- x-release-please-end -->

2. Add these lines to `.env`.

   <!-- x-release-please-start-version -->

   ```sh
   COMPOSE_FILE=compose.yaml:compose.prod.yaml
   IMAGE_TAG=0.51.0
   PUID=1000
   PGID=1000
   POSTGRES_PASSWORD=choose-a-password
   ```

   <!-- x-release-please-end -->

   `COMPOSE_FILE` tells Compose to download the published images instead of building them. `IMAGE_TAG` keeps you on one release until you change it.

   Set `PUID` and `PGID` to what `id -u` and `id -g` print, so the files in `./library` belong to you.

3. Put the same password in the `DATABASE_URL` line, which is already in `.env`.

   ```sh
   DATABASE_URL=postgresql+asyncpg://tdmm:choose-a-password@db:5432/tdmm
   ```

   Do this before the first start. The database keeps the password it was created with. Stick to letters and numbers, so it needs no escaping in the URL.

4. Start it.

   ```sh
   docker compose pull
   docker compose up -d
   ```

5. Check that it's up.

   <!-- x-release-please-start-version -->

   ```sh
   curl -s localhost:8080/api/health
   # {"status":"ok","version":"0.51.0"}
   ```

   <!-- x-release-please-end -->

## Sign in the first time

The username is `admin`. The password is random, and it is printed in the log once.

```sh
docker compose logs api | grep -A2 "random admin password"
```

Save it now. Then open `http://<your-server>:8080`, sign in, and change the password under **Settings > General**.

If you'd rather pick the password yourself, set `ADMIN_PASSWORD` in `.env` before the first start. Changing it in `.env` later does nothing.

Next, [set up a backup](backup.md).

## What runs

| Container | What it does |
|---|---|
| `api` | The web page and the API, on port 8080. It also updates the database when it starts. |
| `worker-io` | Stores uploads and runs most background jobs. |
| `worker-cpu` | Converts models and makes thumbnails. |
| `beat` | Starts scheduled jobs. |
| `printerd` | Talks to your printers. |
| `virtual-printer` | Acts as a printer that your slicer can send to. |
| `slicer` | Slices models on the server. |
| `obico-ml` | Looks for print failures in camera pictures. |
| `db` | Postgres database. |
| `redis` | Job queue and live updates. |
| `orcaslicer` | Optional. OrcaSlicer in your browser. |
| `orcaslicer-printer` | Optional. Shows your printers inside that OrcaSlicer. |

The two optional containers start only if you add `COMPOSE_PROFILES=orcaslicer` to `.env`. See [OrcaSlicer](orcaslicer.md).

The others always start, even if you don't use the feature. You can stop the two heavy ones with `docker compose stop slicer obico-ml`. The next `docker compose up -d` starts them again.

## Ports

| Port | Open to | Used for |
|---|---|---|
| 8080/tcp | your network | Web page and API. Change it with `TDMM_API_HOST_PORT`. |
| 15432/tcp | this machine only | Database, for `virtual-printer`. Change it with `TDMM_DB_HOST_PORT`. |
| 16379/tcp | this machine only | Redis, for `virtual-printer`. Change it with `TDMM_REDIS_HOST_PORT`. |
| 2021/udp, 8883, 990, 50000-50009 | your network | Virtual printer. Used only once you turn one on. |

`virtual-printer` uses the host's network so slicers can find it. You can change its ports under **Settings > Server**. See [virtual printer](printing.md#virtual-printer) for setup.

## Where your data lives

- `./library` holds your model files.
- The `tdmm_data` volume holds the encryption key, thumbnails, print history files and project attachments.
- The `pgdata` volume holds the database.

`docker compose down` stops everything and keeps your data.

> **Warning:** `docker compose down --volumes` deletes the database, the encryption key and everything else in the volumes. There is no undo.

## Upgrade

Database changes only go one way. [Make a backup first](backup.md). Setting `IMAGE_TAG` back does not undo those changes. To go back to an older version, you have to [restore that backup](backup.md#restore).

If your `.env` has no `COMPOSE_FILE` line, add `COMPOSE_FILE=compose.yaml:compose.prod.yaml` first. Without it, Compose builds the app from source instead of downloading the release.

1. Get the new release's files. Replace `X.Y.Z` with the version you want.

   ```sh
   git fetch --tags
   git checkout vX.Y.Z
   ```

2. Set `IMAGE_TAG=X.Y.Z` in `.env`.
3. Pull and restart.

   ```sh
   docker compose pull
   docker compose up -d
   curl -s localhost:8080/api/health
   ```

The last command shows the version that is running. The database updates itself when `api` starts.

The containers run as `PUID:PGID`. If your files belong to another user, for example after an old release that ran as root, the first start changes their owner. That can take a while on a large library.

## Image tags

The app image is `ghcr.io/metril/3d-model-manager`. The other images use the same tags.

| Tag | What you get |
|---|---|
| `X.Y.Z` | Exactly that release. Use this. |
| `X.Y` | The newest patch of that version. |
| `X` | The newest release with that first number. While that is `0`, expect breaking changes. |
| `latest` | The newest release. This is the default if you don't set `IMAGE_TAG`. |
| `edge` | The newest unreleased code. It can change your database in ways no release matches. |
| `sha-<commit>` | One specific commit. |

To build the images yourself, set `COMPOSE_FILE=compose.yaml` in `.env` and run `docker compose up -d --build`. The first build can take 15 to 25 minutes.
