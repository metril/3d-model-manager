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

> **Caveats.** OrcaSlicer's own cloud/LAN "send to printer" for Bambu printers depends on Bambu's network plugin and is unreliable for the A1 mini (upstream issue #13025). That does not affect 3DMM, which prints through its own MQTT/FTPS path: use the sidecar for editing and export only. OrcaSlicer's CLI renders no plate thumbnails (the app renders its own). Developer Mode on the printer is not needed for any of this.

## Security
The Selkies desktop includes a terminal with passwordless sudo. Only our login protects it. **Never publish ports 3000/3001/3010** (`compose.orcaslicer.yaml` uses `expose` only). `TDMM_ORCASLICER_LAUNCHER_TOKEN` adds a shared secret on the launcher API (`X-Launcher-Token`). The slicer sits on its own `orcaslicer_net` network shared only with `api`, so the desktop cannot reach db/redis. The Selkies file manager is disabled (`SELKIES_FILE_TRANSFERS=`); `ORCASLICER_ALLOWED_ORIGINS` restricts WebSocket origins to your public URL. Never give OrcaSlicer printer credentials (access code, serial, cloud login): it is export-only by design, and the A1 tolerates only 1-2 MQTT clients, which `printerd` already uses.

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

## Troubleshooting
- **Blank/black stream, "insecure context"**: WebCodecs needs HTTPS (`localhost` is fine). See HTTPS above.
- **OrcaSlicer shows down in Settings -> Services**: `docker compose logs orcaslicer`. The healthcheck is the launcher's `:3010/health` (`start_period` 40s); the first start also pulls a ~6 GB image.
- **"Open in OrcaSlicer" returns 409**: from the launcher it means a relaunch is in progress, so retry in a few seconds. A `orcaslicer_disabled` 409 from the api means the `orcaslicer` profile is not enabled.
- **400 on open**: the launcher rejects paths outside `/exchange`; the api returns 400 for file types OrcaSlicer cannot open.
- **Saved/exported files do not appear under the model**: PUID/PGID differ between api, worker-io and orcaslicer. Compare with `ls -ln orcaslicer-exchange/`.
- **Setup wizard on first run**: complete it once in the stream; it persists in `orcaslicer_config`.
- **Slow rendering**: no GPU override in use. Add `compose.orcaslicer.dri.yaml` (Intel/AMD) or `compose.orcaslicer.gpu.yaml` (NVIDIA; verify with `scripts/orcaslicer-gpu-check.sh`).
- **arm64 host**: unsupported. The image is x86-64 only (`platform: linux/amd64`).
- **401/403 on `/slicer/`**: log in as an admin; the proxy and sessions API are admin-only.
