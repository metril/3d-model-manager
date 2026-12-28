# 3D Model Manager

[![CI](https://github.com/metril/3d-model-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/metril/3d-model-manager/actions/workflows/ci.yml)
[![Release](https://github.com/metril/3d-model-manager/actions/workflows/release.yml/badge.svg)](https://github.com/metril/3d-model-manager/actions/workflows/release.yml)

3D Model Manager is a web app you run at home to keep your 3D models in one place. You can browse and view them, slice them, send them to a Bambu Lab printer and see what each print used. It's for people who own a 3D printer and are comfortable running Docker. It is tested with the A1 mini.

![The model library with thumbnails and filters](docs/images/library.png)

*Your library, with search, filters and previews.*

![A model page with the 3D viewer and file list](docs/images/model.png)

*View a model in 3D next to its files and revisions.*

![An assembly shown as an exploded view](docs/images/exploded.png)

*Pull an assembly apart to see how it fits together.*

![The print queue with four jobs waiting for a printer](docs/images/printing.png)

*Line up prints for each printer.*

![The plate editor with a set of gears on the print bed](docs/images/slicer.png)

*Arrange parts on the plate, then slice them.*

## What you can do

- Store STL, 3MF, STEP, OBJ, IGES, G-code and related files locally, on an SMB share or in S3.
- View models in the browser, keep revisions, group parts into projects and clean up duplicates.
- Build along with interactive 3D assembly guides, and keep parts lists and a stock of screws and other hardware.
- Import from Printables, Thingiverse and MakerWorld, or use the browser extension while you browse.
- Print to Bambu Lab printers over your network, with a queue, camera, AMS and print history.
- Slice on the server with your own profiles, or open OrcaSlicer in the browser.
- Track spools, filament use and print costs.
- Add accounts for your household, with roles, two-factor and single sign-on.
- Connect Home Assistant, Spoolman, MQTT, smart plugs, your own scripts and AI tools.

## Quick start

You need an x86-64 Linux machine, Git, and Docker with Compose 2.24 or newer. [Install](docs/install.md) has the details.

1. Get the current release.

   <!-- x-release-please-start-version -->

   ```sh
   git clone --branch v0.50.0 https://github.com/metril/3d-model-manager.git
   cd 3d-model-manager
   cp .env.example .env
   ```

   <!-- x-release-please-end -->

2. Add these lines to `.env`. Use what `id -u` and `id -g` print for `PUID` and `PGID`.

   <!-- x-release-please-start-version -->

   ```sh
   COMPOSE_FILE=compose.yaml:compose.prod.yaml
   IMAGE_TAG=0.50.0
   PUID=1000
   PGID=1000
   POSTGRES_PASSWORD=choose-a-password
   ```

   <!-- x-release-please-end -->

3. Put the same password in the `DATABASE_URL` line that is already in `.env`. Use letters and numbers only.

4. Start it.

   ```sh
   docker compose pull
   docker compose up -d
   ```

5. Find the admin password. It is printed only once, so save it.

   ```sh
   docker compose logs api | grep -A2 "random admin password"
   ```

6. Open `http://<your-server>:8080` and sign in as `admin`.

Then [set up a backup](docs/backup.md).

## Connect an AI tool

The app has an MCP server built in, so tools like Claude Code can search and organize your library. Set an `https://` **Public URL** under **Settings > Server**, then add the server and sign in. If you allow it, a tool can also change print settings, edit your spools, slice your models and tidy your files, but it can't print:

```sh
claude mcp add --transport http --scope user 3d-models https://models.example.com/mcp
claude mcp login 3d-models
```

[Use your library from AI tools](docs/mcp.md) covers API keys for tools that can't sign in, other clients, and what an AI can and cannot do.

## Documentation

Get it running:

- [Install and upgrade](docs/install.md): requirements, ports, image tags
- [Configuration](docs/configuration.md): users, sign-in, email, storage, reverse proxy
- [Backup and restore](docs/backup.md): what to save and how to get it back
- [Troubleshooting](docs/troubleshooting.md): common problems and fixes

Use it:

- [Library](docs/library.md): import, organize, view, assemblies, assembly guides, hardware
- [Printing](docs/printing.md): printers, slicing, queue, spools, costs
- [OrcaSlicer in your browser](docs/orcaslicer.md): the optional slicer window
- [Browser extension](extension/README.md): save models from gallery sites

Connect and build:

- [Integrations](docs/integrations.md): Home Assistant, Spoolman, notifications, smart plugs
- [API](docs/api.md): keys, scopes and errors for scripts
- [AI tools (MCP)](docs/mcp.md): connect an assistant
- [Hardware packs](docs/hardware-packs.md): the format for sharing lists of parts
- [Development](docs/development.md): build, test and release
- [ARM64 status](docs/arm64-status.md): why there are no arm64 images

## Status

In active development: versions before 1.0 can change behavior, so [back up](docs/backup.md) before you upgrade.
