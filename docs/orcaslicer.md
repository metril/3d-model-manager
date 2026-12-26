# OrcaSlicer in your browser

Run the full OrcaSlicer app inside 3D Model Manager, so you can edit and slice models without installing anything on your computer.

It runs in its own container and is off until you turn it on. Only admins can use it. It needs an x86-64 host, so it does not run on ARM.

## Set it up

1. Add this to your `.env` file:

   ```sh
   COMPOSE_PROFILES=orcaslicer
   PUID=1000
   PGID=1000
   ```

   If you already use other profiles, separate them with commas. Use your own user and group IDs.

2. If you have a GPU, add its file to the end of `COMPOSE_FILE` in `.env`. For Intel or AMD:

   ```sh
   COMPOSE_FILE=compose.yaml:compose.prod.yaml:compose.orcaslicer.dri.yaml
   ```

   For NVIDIA, use `compose.orcaslicer.gpu.yaml` instead and read [NVIDIA](#nvidia) first. If you build from source, leave out `compose.prod.yaml`.

   Then start the containers.

   ```sh
   docker compose up -d
   ```

3. In the app, open **Settings > Server > OrcaSlicer**, turn on **Enable OrcaSlicer** and save. Leave the URLs as they are.

4. Open the app over HTTPS, or from `localhost`. The video stream does not work over plain HTTP. See [reverse proxy and HTTPS](configuration.md#reverse-proxy-and-https).

5. Open a model and press **Open in OrcaSlicer**. The first time, OrcaSlicer may show its setup wizard. You only need to finish it once.

The image is large, about 6 GB, so the first start takes a while. Without a GPU it works but draws slowly.

## Use it

- **Open in OrcaSlicer** works with 3MF, STL, OBJ and STEP files. You can select several files from the same model, up to 50.
- Opening something new restarts OrcaSlicer. Unsaved work in the open session is lost. The app asks before it replaces a session.
- **Add to OrcaSlicer session** adds another file from the same model without restarting. If it can't be placed for you, press Ctrl+I in OrcaSlicer and pick it there.
- Files you save or export come back to the model. **Save project** keeps your settings and is sliced again when printed. **Export plate sliced file** prints exactly that slice.
- With more than one printer, the button's menu lets you choose whose filaments to load. A 3MF with its own saved settings keeps its own filaments.
- **End session** closes the current session.

## Your printers in OrcaSlicer

Your Bambu printers show up in OrcaSlicer's **Device** tab under their own names. These are stand-ins run by the app. OrcaSlicer never gets your printer's access code or talks to it directly.

You can:

- See what is loaded in the AMS and on the external spool. After a filament change, press the sync button next to **Filament**.
- Watch status and use controls such as pause, resume, stop, temperatures, fans, light and movement. Your permissions in the app still apply, and movement and filament changes are blocked during a print.
- Edit an AMS slot, which also updates the real printer and the spool assigned to that slot.

Pressing **Print** does not start the printer. It creates an entry in the **Review inbox** on the print dashboard, and nothing prints until someone approves it. Print one sliced plate at a time. **Send** and **Send all** only save the file to your library.

To turn this off, open **Settings > Server > OrcaSlicer printers** and switch off **Share printers**.

The first time it is needed, the app downloads the open-source [Open Bamboo Networking](https://github.com/ClusterM/open-bamboo-networking) plugin (AGPL-3.0) from GitHub and checks its checksum. The app container needs outbound HTTPS to GitHub for this. Nothing is sent to Bambu.

## Security

The OrcaSlicer desktop includes a terminal with passwordless sudo. The app's login is the only thing protecting it.

- Never publish ports 3000, 3001 or 3010. The supplied compose files don't.
- The container sits on a private network. It can't reach your database, and it does not need internet access.
- To accept the video stream only from your own address, set `ORCASLICER_ALLOWED_ORIGINS` to your public URL.

## Settings in `.env`

| Variable | Default | What it does |
| --- | --- | --- |
| `PUID`, `PGID` | `1000` | User and group that own the files. Must be the same for the app and OrcaSlicer. |
| `ORCASLICER_MEM_LIMIT` | `8g` | Memory limit for the container |
| `ORCASLICER_EXCHANGE_HOST_DIR` | `./orcaslicer-exchange` | Folder used to pass files back and forth |
| `ORCASLICER_DRINODE` | `/dev/dri/renderD128` | GPU to use for Intel or AMD |
| `ORCASLICER_ALLOWED_ORIGINS` | empty (any) | Addresses allowed to open the video stream |
| `ORCASLICER_FRAME_ANCESTORS` | `'self'` | Sites allowed to embed the stream |
| `TDMM_ORCASLICER_LAUNCHER_TOKEN` | generated | Shared secret between the app and OrcaSlicer |

## NVIDIA

You need driver 580 or newer and the NVIDIA Container Toolkit.

- Set the kernel parameters `nvidia-drm.modeset=1 nvidia_drm.fbdev=1` and reboot, or run `nvidia-modprobe --modeset`.
- A compute-only driver install is not enough. On headless Debian, install the graphics libraries:

  ```sh
  apt install --no-install-recommends libnvidia-allocator1 libegl-nvidia0 libnvidia-eglcore libgles-nvidia2 nvidia-egl-icd libnvidia-egl-wayland1 libglx-nvidia0 libnvidia-glcore
  ```

- After adding NVIDIA packages, refresh the device spec:

  ```sh
  systemctl restart nvidia-cdi-refresh.service
  ```

Then check the host from the project folder:

```sh
scripts/orcaslicer-gpu-check.sh
```

It prints PASS or FAIL for each requirement.

## Troubleshooting

Logs are the first place to look: `docker compose logs orcaslicer`, or `docker compose logs orcaslicer-printer` for printer problems.

| What you see | What to do |
| --- | --- |
| Black screen or "insecure context" | Open the app over HTTPS or from `localhost`. |
| "OrcaSlicer is not enabled" | Turn it on in **Settings > Server > OrcaSlicer**. |
| "OrcaSlicer is restarting" | Wait a few seconds and try again. |
| OrcaSlicer shows as down after the first start | It may still be downloading the image. Wait, then check the logs. |
| Saved files don't come back to the model | Give the app and OrcaSlicer the same `PUID` and `PGID`. Check with `ls -ln orcaslicer-exchange/`. |
| Slow or jerky model view | Add the GPU compose file for your hardware. |
| Model view is slow on NVIDIA although the checks pass | The GLX library is missing. Install `libglx-nvidia0`. |
| `CREATE_DUMB ... Permission denied` | Install `libnvidia-allocator1`. |
| `Failed to create EGL display` | Install `libegl-nvidia0` and refresh the device spec. |
| No printers in the **Device** tab | Check **Settings > Server > OrcaSlicer printers**: sharing on, plugin installed (press **Reinstall** if it failed), and the `orcaslicer-printer` container running. Set each printer's model. Then open a file from the app again. |
| **Device** tab says "No printer" | Pick the printer again, or open the file again from the app. |
| A printer is listed but never connects | Open the file again from the app, which refreshes its certificate. |
| No review entry after **Print** | Only sliced files are queued. Unsliced ones are saved to the library. |
| **Send** or **Send all** creates nothing to review | They only save the file. Use **Print**, one plate at a time. |
| Print stays at "Downloading 0%" | Check `docker compose logs orcaslicer-printer` for the error. |
| `401` or `403` on `/slicer/` | Sign in as an admin. |

## Upgrading from the "studio" names

Older releases called this `studio`. The old names no longer work.

- Rename `STUDIO_*` and `TDMM_STUDIO_*` variables to `ORCASLICER_*` and `TDMM_ORCASLICER_*`.
- Change the `studio` profile to `orcaslicer`, and the `compose.studio.*` files to `compose.orcaslicer.*`.
- Rename the `studio-exchange` folder to `orcaslicer-exchange`.
- Run `docker compose up -d --remove-orphans` to remove the old container.

The old `studio_config` volume is not moved over, so OrcaSlicer starts with a fresh setup.

## How it works

The `orcaslicer` container streams the OrcaSlicer desktop to your browser. The app passes it through at `/slicer/`, behind your login, and never forwards your session cookie to it.

When you open a file, the app copies it into a new session folder inside the exchange folder. A small launcher in the container restarts OrcaSlicer on those files. New and changed files in the session folder are imported back into the model.

The `orcaslicer-printer` service pretends to be each of your printers on the private network, with its own access code and certificate. The launcher pins those certificates. To connect, it opens the **Device** tab once shortly after OrcaSlicer starts and then switches back. OrcaSlicer's update prompts are turned off.
