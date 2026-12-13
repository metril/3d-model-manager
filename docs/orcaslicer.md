# OrcaSlicer sidecar

The real OrcaSlicer (v2.4.2) GUI, streamed to the browser (Selkies over WebSocket, labwc + Xwayland) from a `orcaslicer` container, so models can be edited in the full app. The api reverse-proxies `/slicer/` behind our login. Opt-in: nothing runs unless the `orcaslicer` profile is on.
The sidecar's service, profile, volume, `/api/orcaslicer/*` routes and `TDMM_ORCASLICER_*` / `ORCASLICER_*` env vars all use the `orcaslicer` name; its browser URL is `/slicer/`.

## Upgrading from the "studio" names

The sidecar's internal identifiers were renamed from `studio` to `orcaslicer` with no aliases, so update your deployment when you pull this release:

- **`.env` variables** (old -> new): `STUDIO_IMAGE` -> `ORCASLICER_IMAGE`, `STUDIO_EXCHANGE_HOST_DIR` -> `ORCASLICER_EXCHANGE_HOST_DIR`, `STUDIO_EXCHANGE_DIR` -> `ORCASLICER_EXCHANGE_DIR`, `STUDIO_MEM_LIMIT` -> `ORCASLICER_MEM_LIMIT`, `STUDIO_FRAME_ANCESTORS` -> `ORCASLICER_FRAME_ANCESTORS`, `STUDIO_ALLOWED_ORIGINS` -> `ORCASLICER_ALLOWED_ORIGINS`, `STUDIO_DRINODE` -> `ORCASLICER_DRINODE`, `TDMM_STUDIO_ENABLED` / `_URL` / `_LAUNCHER_URL` / `_LAUNCHER_TOKEN` -> `TDMM_ORCASLICER_*`.
- **Profile**: `COMPOSE_PROFILES=studio` -> `COMPOSE_PROFILES=orcaslicer`.
- **Compose files**: `-f compose.studio.dri.yaml` / `compose.studio.gpu.yaml` -> `-f compose.orcaslicer.dri.yaml` / `compose.orcaslicer.gpu.yaml`. `scripts/studio-gpu-check.sh` is now `scripts/orcaslicer-gpu-check.sh`.
- **Exchange folder**: the default host dir `./studio-exchange` is now `./orcaslicer-exchange`; move it (`mv studio-exchange orcaslicer-exchange`) or set `ORCASLICER_EXCHANGE_HOST_DIR=./studio-exchange` to keep using it.
- **Container and image**: the `studio` service is now `orcaslicer` (default URLs `http://orcaslicer:3000` / `:3010`) and the published image is `ghcr.io/metril/3d-model-manager-orcaslicer`. Run `docker compose up -d --remove-orphans` to drop the old `studio` container.
- **Config volume**: `studio_config` is **not migrated**; the new `orcaslicer_config` starts fresh and OrcaSlicer shows its first-run setup wizard once. Remove the old volume if you want the space back (`docker volume rm <project>_studio_config`).
- **Server settings** stored in the database (Settings -> Server) are migrated automatically by the `c7d1e3a5b9f2` Alembic migration, and saved model-detail dock layouts keep working (the old `studio` panel id is remapped). Any open OrcaSlicer session is dropped.

> **Headless slicer.** The headless slicer sidecar (`slicer/`) migrated too: `BAMBU_CLI`/`BAMBU_DIR`/`BAMBU_VERSION` still work as aliases of `SLICER_CLI`/`SLICER_DIR`/`SLICER_VERSION`, and `/health` keeps a deprecated `bambu_version` next to `slicer_name`/`slicer_version`.

> **Caveats.** OrcaSlicer's CLI renders no plate thumbnails (the app renders its own). Developer Mode on the printer is not needed for any of this. OrcaSlicer never talks to your real printers: see "Printers in OrcaSlicer" below.

## Printers in OrcaSlicer
Every enabled Bambu printer you registered shows up in OrcaSlicer's Device tab **by its own name**, as a *proxy printer* served by the `orcaslicer-printer` service (`python -m app.virtual_printer --internal`, profile `orcaslicer`). The proxy:

- **mirrors the real printer's filaments** (AMS / AMS Lite / AMS 2 Pro / AMS HT units, the external spool and the nozzle size, read from `printer:{id}:state`), so OrcaSlicer's **Sync** and the Print dialog show what is really loaded. It re-reports only when the trays or nozzle change (it wakes on the `printer.status` / `printer.delta` events; nothing polls) and keeps the last known trays while the printer is offline. After a filament change, press the sync button next to **Filament** to apply it to the open project: **Overwriting** makes the project's list match the loaded slots exactly, while **Mapping** (OrcaSlicer's default) keeps the existing filaments, maps each to the closest loaded one and adds the rest;
- **turns Print into a review entry**: OrcaSlicer's FTPS upload + `project_file` command become a library file and an entry in the review inbox, assigned to that printer, marked "From OrcaSlicer" with the slots it uses, attributed to the user whose OrcaSlicer session is open. **Nothing prints until a reviewer approves it.** The print is stored on the model and revision of the open OrcaSlicer session (by file name when there is none), named after the objects on the printed plate when OrcaSlicer only used its default name (`part.gcode.3mf`, `a + b.gcode.3mf` or `a + 2 more.gcode.3mf`; a name you typed is kept), and stays in the library when the review is rejected. Printing the same plate twice gives two entries; identical bytes reuse the stored file. The print is saved next to the parts on its plate (the folder they share, else the top folder; a print named after an opened project goes next to that project), repeat prints are named `x (2)` and grouped with `x` in the file list, and the file's details list the parts it contains (parts that match a library file link to it, and that file's details list the prints it is in). Links follow moves, new revisions and replaced parts. The AMS mapping OrcaSlicer chose is kept (slots match the real printer), but any slot that does not exist on the printer drops the mapping and the dispatcher plans one instead;
- always reports **idle**, so sending to review is never blocked, and answers the plugin's `verify_job` probe without storing it.

OrcaSlicer holds only the **proxy's own access code** (generated per printer), never the real printer's code, so the real printer gets no extra connection and printerd keeps its one. Each printer has two identities (primary/secondary serial, same code): OrcaSlicer's plugin always connects to the lowest serial it was given, so the printer chosen when you open a file is seeded as primary, and the others as secondary; the Device tab lists all of them once by name and you can switch between them. A printer added while OrcaSlicer is open appears the next time OrcaSlicer is launched from the app.

**How it is wired.** Orca's network plugin (Bambu's closed-source `libbambu_networking`) verifies printers' certificates and always dials `:8883` / `:990`. The api writes `/exchange/.provision/provision.json` (printers, ports, the proxy CA, the plugin location) on startup, on printer and setting changes and before every open; the launcher (root) reads it on each open, installs the plugin, appends our CA to OrcaSlicer's `printer.cer`, seeds `OrcaSlicer.conf` and starts forwarders from per-printer loopback addresses (`127.0.1.N:8883/990` and the passive ports) to `orcaslicer-printer` on `orcaslicer_net`. The proxy signs one certificate per identity with its own CA (`data/virtual-printer/certs`). If the file is missing, invalid or says disabled, or the plugin is not installed, OrcaSlicer starts exactly as before (the filament preload still works) and any seeded printers are removed. A failure here never stops OrcaSlicer opening.

**Network plugin.** Bambu's plugin is downloaded by the **api** (not baked into any image, not in git) from Bambu's CDN, in the background, on first use: pinned to version `02.03.00.62`, https only, host must be under `bblmw.com` (no off-host redirects), size-capped, unpacked flat with strict names, and the expected files must be present. A failure leaves everything else working and is shown in Settings -> Server -> OrcaSlicer printers with a **Reinstall** button (`POST /api/orcaslicer/plugin/reinstall`); it retries by itself at most every 10 minutes. The OrcaSlicer container has no outside network access in production, which is intended.

**Settings.** `orcaslicer_share_printers` (Settings -> Server, default on, effective only while OrcaSlicer is enabled) turns all of this off. `GET /api/orcaslicer/connection` reports `{enabled, proxy_running, error, plugin: {state, version, error}}`; `GET /api/orcaslicer/printers` adds `connected` per printer. Changes fire `orcaslicer.printers_changed`; the page does not poll.

**Security.** The OrcaSlicer container is semi-trusted. It can reach nothing but the proxy's ports on `orcaslicer_net` (the proxy also sits on `default` for db/redis, which OrcaSlicer cannot reach); the proxy is not published; every connection needs the proxy's access code; failed logins are throttled and capped, MQTT sessions per printer are capped, packets are size-limited and uploads are bounded. Prints still need approval in the review inbox.

**Not included:** controlling the printer, or editing AMS slots, from OrcaSlicer's Device tab.

## Security
The Selkies desktop includes a terminal with passwordless sudo. Only our login protects it. **Never publish ports 3000/3001/3010** (`compose.orcaslicer.yaml` uses `expose` only). `TDMM_ORCASLICER_LAUNCHER_TOKEN` adds a shared secret on the launcher API (`X-Launcher-Token`). The slicer sits on its own `orcaslicer_net` network shared only with `api`, so the desktop cannot reach db/redis. The Selkies file manager is disabled (`SELKIES_FILE_TRANSFERS=`); `ORCASLICER_ALLOWED_ORIGINS` restricts WebSocket origins to your public URL. OrcaSlicer is never given a real printer's credentials (access code, serial, cloud login): it only gets the proxy printers' generated codes, and the A1 tolerates only 1-2 MQTT clients, which `printerd` already uses. Do not give it cloud/network access either: the proxy design needs none.

## Enable
```
# .env
COMPOSE_PROFILES=orcaslicer          # comma-join with other profiles (printer,beat,...)
PUID=1000                        # same PUID/PGID for api, worker-io and orcaslicer
PGID=1000
```
Dev host (Intel/AMD GPU, `/dev/dri`):
```
docker compose -f compose.yaml -f compose.orcaslicer.dri.yaml up -d orcaslicer
```
NVIDIA host:
```
docker compose -f compose.yaml -f compose.orcaslicer.gpu.yaml up -d orcaslicer
```
Production (published image `ghcr.io/metril/3d-model-manager-orcaslicer`):
```
docker compose -f compose.yaml -f compose.prod.yaml -f compose.orcaslicer.gpu.yaml up -d
```
Without a GPU override OrcaSlicer renders in software (works, slow).

## NVIDIA host prerequisites
- Driver >= 580 and nvidia-container-toolkit (`runtime: nvidia`).
- Kernel params `nvidia-drm.modeset=1 nvidia_drm.fbdev=1` (reboot), or run `nvidia-modprobe --modeset`.
- A display is not required, but a headless host needs a dummy plug or the modeset step above so `/dev/dri/renderD128` and `/dev/nvidia-modeset` exist.
- The container toolkit only mounts libraries the host has. A compute-only driver install is not enough: the compositor needs NVIDIA's GBM backend and EGL. On Debian (headless, no desktop needed):
  `apt install --no-install-recommends libnvidia-allocator1 libegl-nvidia0 libnvidia-eglcore libgles-nvidia2 nvidia-egl-icd libnvidia-egl-wayland1 libglx-nvidia0 libnvidia-glcore`
  (GBM + EGL for the compositor and encoder; GLX for OrcaSlicer itself, which runs under Xwayland. Without GLX the stream is GPU-encoded but the model view is llvmpipe.)
- Docker >= 28 routes `--gpus` / `runtime: nvidia` through the toolkit's CDI spec (`/var/run/cdi/nvidia.yaml`), which is regenerated at boot but not after library-only installs. After adding NVIDIA packages run `systemctl restart nvidia-cdi-refresh.service` (or `nvidia-ctk cdi generate --output=/var/run/cdi/nvidia.yaml`), and do not keep a second copy under `/etc/cdi`.
- Verify with `scripts/orcaslicer-gpu-check.sh [render-node] [hold-seconds]`; it prints PASS/FAIL for EGL device, NVENC encoder, host libs, CDI spec freshness and no software (Pixman) fallback, with in-container GBM/EGL probes on failure.
- Symptoms map: `CREATE_DUMB ... Permission denied` + Pixman = GBM backend missing (allocator); `Failed to create EGL display` = libEGL_nvidia not mounted (host package or stale CDI spec); checks pass but the model view lags = GLX missing (`glxinfo -B` on `DISPLAY=:0` inside the container shows llvmpipe; want the NVIDIA renderer).

## HTTPS
The stream uses WebCodecs, which needs a secure context: serve the app over HTTPS (or use `localhost`).

## Behaviour
- **First run**: a fresh `/config` (`orcaslicer_config` volume) may show OrcaSlicer's setup wizard in the stream. Complete it once (pick a printer and filaments); it persists.
- **Relaunch semantics**: opening a file kills the running OrcaSlicer and starts a new one on that file (~5 s to first window). **Unsaved work in the open session is lost.**
- **Multi-file sessions**: one session holds several files of the **same model** (multi-select in the file explorer, `POST /api/models/{slug}/orcaslicer {"file_ids":[...]}`, max 50, all from the current revision). Same-named files get a ` (2)` suffix. All are passed to OrcaSlicer as argv and copied to `<session>/in/`. Only the files whose bytes changed (compared per file) are ingested back.
- **Add to session** (`POST /api/models/{slug}/files/{file_id}/orcaslicer/add`): copies another file of the same model into the running session's `in/` and records it, without relaunching (no unsaved work lost). Mode is `handoff` (see below) or, as fallback, `import`: in OrcaSlicer use File -> Import (Ctrl+I); the dialog opens in `in/`. Errors (409): `no_session`, `session_other_model`, `already_in_session`.
- **Native handoff**: on each open the launcher sets `"single_instance": true` in the `app` section of `OrcaSlicer.conf` (written while OrcaSlicer is stopped, since it rewrites the conf on exit). Add then calls the launcher's `POST /add {"path"}`, which runs `AppRun <path>` as OrcaSlicer's user; the second instance forwards the file to the running one and exits at once (rc 255, treated like 0), and OrcaSlicer loads it. The path must be in the running session's dir; 409 `not running` otherwise; a non-0/255 rc or a 20 s timeout is 502. If the launcher is old (404), busy (409), fails (5xx) or is unreachable, the add still succeeds and falls back to `import` mode.
- **Loaded filaments preload**: on open the api sends the chosen printer's loaded filaments (`"filaments": {"printer_model", "nozzle_mm", "slots": [{"slot", "tray_info_idx", "material", "color"}]}`, from printerd's Redis state) to `POST /open`. While OrcaSlicer is stopped the launcher validates it, selects that printer's machine preset (model + nozzle) and writes that machine's `orca_presets` entry (`filament`, `filament_01`.., `filament_colors`, `filament_multi_colors`, `filament_color_types`); purge volumes are dropped when the filament count changes so Orca recomputes them. Presets are matched by `filament_id` (via `inherits`) and `compatible_printers` from `resources/profiles/BBL` and the user presets, falling back to `Generic <material>`; uninstalled ones are added to the `filaments` list. Empty slots are skipped; the external spool is used only when nothing else is loaded. If anything can't be resolved the conf is left alone, and a preload failure never stops OrcaSlicer opening. Old launchers ignore the field; a new launcher works without it. With several enabled printers the split-button menu and file row menus show a **Printer** choice (name + loaded colours, remembered in the browser; `POST .../orcaslicer` takes `printer_id`, `GET /api/orcaslicer/printers` lists the choices); with one it is used silently. The session keeps its printer when files are added. Limit: a 3MF with its own saved settings still opens with those filaments.
- **Folder defaults**: the launcher sets OrcaSlicer's open/import folder to `<session>/in` and the save/export folder to `<session>`.
- **Launcher API** (`:3010`, internal): `GET /health`, `POST /open {"paths": ["/exchange/<token>/in/..."]}` (legacy `{"path"}` still works; 1-50 files in one dir; 202; 400 if outside `/exchange` or missing; 409 while relaunching), `POST /add {"path"}` (native handoff into the running instance; 202 `{"mode":"handoff"}`), `POST /chown {"path"}` (Import-fallback: chown one added file to OrcaSlicer's user), `POST /stop`.
- **Exchange folder**: `ORCASLICER_EXCHANGE_HOST_DIR` (default `./orcaslicer-exchange`) is mounted at `/exchange` in api, worker-io and orcaslicer. OrcaSlicer runs as `PUID:PGID` and writes there as that user; run all three with the same PUID/PGID so each can read, delete and chmod what the others wrote. On each open the launcher chowns the session folder `/exchange/<token>` to OrcaSlicer's user and points OrcaSlicer's save/export dialogs at it (`/exchange` is the fallback default).
- Memory cap `ORCASLICER_MEM_LIMIT` (default 4g); the image is ~6 GB on disk.

## Launch behaviour with proxy printers

For about a minute after each launch (and after a container boot) the launcher opens OrcaSlicer's Device tab once, checks that it really became the selected tab (retrying a few times if not), waits until the proxy printer's connection is up, then returns to the tab that was selected, unless you have switched tabs yourself by then. It waits while any dialog of OrcaSlicer is on top, for example "load these files as one object?" after opening several files (a click on the main window would be swallowed anyway), and it only clicks when your pointer has been still for a moment; the click is a single instant action and the pointer is put back afterwards. It also closes the Bambu plugin's "certificate has expired" dialog, which the plugin raises when it has no internet access and nothing can prevent: only a window titled exactly "Orca Slicer info" whose newest plugin line in OrcaSlicer's log is `cert_expired`, by asking the window to close (no pointer), or by one click on OK if that fails. Any other dialog is left to you. Nothing else is clicked or typed, and nothing happens later in the session. The launcher's log line `autoconnect: ...` says what happened and why not if it could not connect. OrcaSlicer's own update check is disabled (its version-check URL is pointed at an unusable address), so no "new version" dialog appears. If the plugin or the proxy is unavailable, OrcaSlicer opens as it always did.

## Troubleshooting
- **Blank/black stream, "insecure context"**: WebCodecs needs HTTPS (`localhost` is fine). See HTTPS above.
- **OrcaSlicer shows down in Settings -> Services**: `docker compose logs orcaslicer`. The healthcheck is the launcher's `:3010/health` (`start_period` 40s); the first start also pulls a ~6 GB image.
- **"Open in OrcaSlicer" returns 409**: from the launcher it means a relaunch is in progress, so retry in a few seconds. A `orcaslicer_disabled` 409 from the api means the `orcaslicer` profile is not enabled.
- **400 on open**: the launcher rejects paths outside `/exchange`; the api returns 400 for file types OrcaSlicer cannot open.
- **Saved/exported files do not appear under the model**: PUID/PGID differ between api, worker-io and orcaslicer. Compare with `ls -ln orcaslicer-exchange/`.
- **Setup wizard on first run**: complete it once in the stream; it persists in `orcaslicer_config`.
- **Slow rendering**: no GPU override in use. Add `compose.orcaslicer.dri.yaml` (Intel/AMD) or `compose.orcaslicer.gpu.yaml` (NVIDIA; verify with `scripts/orcaslicer-gpu-check.sh`).
- **arm64 host**: unsupported. The image is x86-64 only (`platform: linux/amd64`).
- **Printers do not appear in OrcaSlicer's Device tab**: check Settings -> Server -> OrcaSlicer printers: sharing must be on, the plugin installed (Reinstall if it shows an error; the api needs outbound https to `api.bambulab.com` and `*.bblmw.com`), and `orcaslicer-printer` running (`docker compose logs orcaslicer-printer`; a port conflict in `21000-30999` shows as the error). Printers whose model OrcaSlicer cannot be told about (set the printer's model, e.g. "A1 mini") are skipped. Open a file from the app again afterwards: printers are seeded at launch.
- **"Certificate has expired" or an update dialog in OrcaSlicer**: the plugin raises the certificate one when it has NO network access (it cannot fetch its certificate from Bambu; with a route out the dialog does not appear), and the launcher closes it for you. The update dialog is disabled by the provision. If the certificate dialog stays, `docker compose logs orcaslicer` shows the launcher's `autoconnect:` line saying why it did not close it.
- **Print in OrcaSlicer seems to hang on "Downloading 0%"**: the proxy must report idle after ingesting; if it does not, `docker compose logs orcaslicer-printer` shows the ingest error (e.g. an unsliced file, which is stored in the library only).
- **No review entry after Print**: only sliced 3MFs are queued; unsliced uploads are stored in the library only. The printer name in the review card is the real printer, not the proxy.
- **401/403 on `/slicer/`**: log in as an admin; the proxy and sessions API are admin-only.
