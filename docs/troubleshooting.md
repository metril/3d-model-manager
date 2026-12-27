# Troubleshooting

Find your symptom below and try the fix.

Two places to look first:

- **Settings > Server** shows the health of every service.
- `docker compose logs <service>` shows what a service is doing, for example `docker compose logs api`.

## Starting and signing in

**You don't know the admin password.** If you did not set `ADMIN_PASSWORD`, the app made one up and printed it in the log once. See [sign in the first time](install.md#sign-in-the-first-time).

**Changing `ADMIN_PASSWORD` in `.env` does nothing.** It only applies on the first start. Change your password under **Settings > General**.

**Port 8080 is already taken.** Set `TDMM_API_HOST_PORT` in `.env` to another port.

**Other services stay waiting.** They start after `api` is healthy, and `api` is healthy only after it has updated the database. Check `docker compose logs api`.

**An upgrade shows the old version.** `curl -s localhost:8080/api/health` reports the running version. Pull and recreate the containers. See [upgrade](install.md#upgrade).

**Signing in does nothing behind a reverse proxy.** The **Public URL** decides whether the session cookie needs HTTPS. If it starts with `https://`, open the app at that address. See [reverse proxy and HTTPS](configuration.md#reverse-proxy-and-https).

**Single sign-on fails on the callback address.** Set **Public URL** under **Settings > Server** to the address you use. See [single sign-on](configuration.md#single-sign-on-oidc).

## Files and storage

**Files in `./library` belong to the wrong user.** Set `PUID` and `PGID` in `.env` to the output of `id -u` and `id -g`, then recreate the containers.

**"Storage not connected".** The folder is missing or empty. See [storage not connected](configuration.md#storage-not-connected).

**Files you copied onto the storage don't show up.** Run a scan. See [files changed outside the app](library.md#files-changed-outside-the-app).

**An SMB share can't be reached by name.** The containers can't resolve `.local` or NetBIOS names. Use the IP address or a real DNS name. See [storage](configuration.md#storage).

**Saved passwords and printer access codes stopped working after a restore.** The restored database needs the same `printer.key` it was made with. See [the encryption key](backup.md#the-encryption-key).

## Printers

**The printer pages are missing.** Turn printer support on under **Settings > Printer**.

**Test connection fails.** On the printer, turn on LAN-only Mode and Developer Mode, and check the host, serial number and access code. If the access code shows zeros, turn LAN-only Mode off and on again.

**Uploads fail with "Insert SD card".** Put a working microSD card in the printer.

**A file can't be sent to the printer.** Only sliced `.gcode.3mf` files can be printed. A print also won't start while the printer is busy or offline.

**It stopped working after a firmware update.** Check that Developer Mode is still on, then run **Test connection** again. See [before you connect a printer](printing.md#before-you-connect-a-printer).

## Slicing

**Slicing fails with "One of the plate is empty or has no object fully inside it".** The model doesn't fit the bed, or the recipe has **Arrange** turned off. Set **Arrange** to **Automatic** in the recipe, or open the model in the plate editor, click **Auto-arrange**, then **Save & Slice**. See [arrange a plate](printing.md#arrange-a-plate).

## OrcaSlicer

See [OrcaSlicer troubleshooting](orcaslicer.md#troubleshooting).

## API and AI tools

For 401, 403, 404, 405, 421 and 429 errors, see the [MCP error table](mcp.md#errors). Key scopes are explained in [API](api.md#create-a-key).

**The tool asks for a key instead of signing in.** Look at **Settings > API**, **Sign-in for AI tools**: it says what is missing. If it says **Ready**, check that your proxy [lets the sign-in paths through](configuration.md#what-the-proxy-must-let-through). Some tools, such as Gemini CLI, can't use this sign-in. [Use a key](mcp.md#use-an-api-key).

**The sign-in page says "Couldn't check this tool".** The app could not read the tool's description from its website. Check that the app's container has outgoing HTTPS and DNS.

**The sign-in page says the request has expired.** A request lasts 15 minutes. Start connecting again from the tool.

**The tool stopped working.** Look under **Settings > API**, **Connected tools**. If it is gone, connect it again. See [when a connection ends](mcp.md#connected-tools).

**The AI saved a copy instead of changing my profile or recipe.** The message ends with "so the original is unchanged" and says why: a system preset, someone else's, or something a waiting print, pipeline or batch uses. Use the copy, or change the original yourself. See [limits](mcp.md#limits).

**The AI's change was refused.** "Nothing was saved" lists each setting and why, such as a value outside the allowed range, or a setting an AI can never change. Ask for a value in range, or change it yourself.

**"2 of your slices are still running" or "at most 20 slices an hour".** Wait for one to finish, or ask the tool to cancel one. You can always slice in the app.

**"An unfinished print, batch or slice uses it", "prints are waiting on this recipe" or "a queued print uses this file".** The app won't let a tool change what is waiting to print. Let the print finish or take it off the queue (failed and skipped prints count too), or have the tool work on a copy.

**"The only sliced files were made by a tool".** The app does not print those by itself. Choose the file in the model's file list, or slice it yourself.
