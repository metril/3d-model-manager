# Configuration

Find each setting, and set up users, sign-in, email, storage and a reverse proxy.

## Two places for settings

You change almost everything in the app, under **Settings**. You don't need to restart anything. The `.env` file only holds what the containers need in order to start.

| Settings tab | What's there | Who sees it |
|---|---|---|
| **General** | Your password and two-factor, background intervals, categories, print costs | everyone |
| **Storage** | Storage backends, backups, trash and cleanup | people who can change settings |
| **Schedules** | When maintenance jobs run | admins |
| **Printer** | Printers, Home Assistant, virtual printer, queue, AMS drying | people who can change settings |
| **Notifications** | Notification channels | people who can change settings |
| **Accounts** | Gallery and cloud accounts, browser extension | everyone |
| **API** | API keys | everyone |
| **Access** | Sign-in rules, users, groups, single sign-on | admins |
| **Server** | Public URL, limits, slicer, failure detection, email, MQTT relay, logs | admins |

**Tags** has its own tab too. Some cards are hidden if you don't have permission to use them.

Tags and categories are shared by everyone, so only admins can rename, recolor, merge or delete them. Anyone who can edit the library can still create them and add them to their own items.

## The .env file

Run `docker compose up -d` after you edit it.

| Variable | Default | What it does |
|---|---|---|
| `COMPOSE_FILE` | `compose.yaml` | Set to `compose.yaml:compose.prod.yaml` to use published images. |
| `IMAGE_TAG` | `latest` | Which release to run. |
| `COMPOSE_PROFILES` | empty | Set to `orcaslicer` to add [OrcaSlicer](orcaslicer.md). |
| `PUID`, `PGID` | `1000` | User and group that own your files. `0` runs as root. |
| `ADMIN_USERNAME` | `admin` | First admin account. |
| `ADMIN_PASSWORD` | random | Used on the first start only. |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `tdmm` | Database login. Set it before the first start. |
| `DATABASE_URL` | matches the above | Must use the same user, password and database name. |
| `PRINTER_KEY` | generated file | Your own [encryption key](backup.md#the-encryption-key). |
| `TDMM_API_HOST_PORT` | `8080` | Web port on the host. |
| `TDMM_DB_HOST_PORT` | `15432` | Local-only database port. |
| `TDMM_REDIS_HOST_PORT` | `16379` | Local-only Redis port. |
| `WATCH_HOST_DIR` | `./slicer-watch` | Folder the app imports sliced files from. See [library](library.md). |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxy addresses to trust. |
| `TDMM_FRAME_ANCESTORS` | empty | Other sites allowed to show the app in a frame, separated by spaces. |

[.env.example](../.env.example) lists more. Variables marked there as first-boot only are copied into **Settings** once and ignored after that.

## Resource limits

These are upper limits, not what the app uses when idle. Lower them on a small machine.

| Variable | Default | Applies to |
|---|---|---|
| `API_MEM_LIMIT` | `3g` | `api` |
| `WORKER_CPU_MEM_LIMIT` | `16g` | `worker-cpu` |
| `WORKER_CPU_CONCURRENCY` | `8` | Models processed at once. Allow about 2 GB each. |
| `SLICER_MEM_LIMIT` | `4g` | `slicer` |
| `SLICER_MAX_JOBS` | `1` | Slices run at once. |
| `SLICER_JOB_TIMEOUT_S` | `600` | Longest a slice may take, in seconds. To allow more, also raise **Slice timeout (seconds)** under **Settings > Server**. |
| `OBICO_MEM_LIMIT` | `4g` | `obico-ml` |
| `ORCASLICER_MEM_LIMIT` | `8g` | `orcaslicer` |

## Reverse proxy and HTTPS

1. Point your proxy at port 8080. Turn on WebSocket support, which OrcaSlicer needs.
2. Raise the proxy's upload size limit, or large models will fail to upload.
3. Open the app through the proxy. Under **Settings > Server**, set **Public URL** to that address, for example `https://models.example.com`.

If your proxy handles HTTPS, set **Public URL** to the `https://` address. An `https://` public URL makes the sign-in cookie HTTPS-only. After that, you can't sign in over plain `http://`.

You can also set `FORWARDED_ALLOW_IPS` in `.env` to tell the app which proxy address to trust. The app may see Docker's gateway address instead of your proxy's. Use `*` only if nothing but the proxy can reach port 8080.

If `FORWARDED_ALLOW_IPS` is unset, the app sees your proxy's address for every visitor, so limits counted per address are shared by everyone. For AI tool sign-in:

- At most 60 new sign-ins a minute can be started. A flood from one visitor delays everyone's.
- Failed token requests are limited to 300 a minute. Valid ones still get through.
- Each connected tool also has its own limit, which others can't use up.

### What the proxy must let through

Pass every path to the app, and keep the `Host` header. If a login wall (such as forward auth) sits in front of the app, AI tools can't get past it. Exempt these paths, which the app protects itself:

| Path | Used for |
|---|---|
| `/mcp` | AI tools |
| `/.well-known/oauth-*` | Finding the sign-in |
| `/oauth/token`, `/oauth/revoke` | Sign-in tokens |
| `/api/ext/v2/library` | File uploads and downloads |

`/oauth/authorize` and `/oauth/consent` open in your browser, so they can stay behind the wall.

## Users and groups

Add people under **Settings > Access**. Each one has a role.

| Role | Can do |
|---|---|
| Admin | Everything. |
| Member | Add models, spools and other items, change their own, and print on printers their group allows. |
| Viewer | Look only. |

### Who can change what

People can change only what they added: models, spools, projects, collections, queue entries, profiles, recipes, pipelines and print history. Admins can change everything. Everyone can still see and use other people's spools, profiles, recipes and pipelines.

- Suppliers, storage locations, materials, colors and stock settings are shared. Members can add them; only admins change or delete them. Synced system profiles work the same way.
- In the queue, members can reorder their own entries but can't move ahead of other people's. Admins and queue reviewers can move anything.
- A print started outside the app has no owner. Anyone allowed to print on that printer can rate it and add notes.

### Hand items over

Under **Settings > Access**, choose **Hand over items…** next to a person. Pick who the items are **From** and **To**, check the counts, and confirm. Deleting a person offers the same choice; anything you don't hand over is left without an owner, so only admins can change it.

If one person entered everyone's spools, open **Spools**, select one person's rolls and choose **Change owner** (under **…** on a narrow screen). Repeat for each person.

Members can't print until you put them in a group that has access to a printer. In the group, choose which printers its members can print to or control, and whether their jobs need review first. Groups can also give extra permissions on top of the role.

New passwords set on your own account need at least 8 characters. After 10 wrong passwords, that username is blocked for 15 minutes.

The account named by `ADMIN_USERNAME` is made an active admin again every time `api` starts.

## Two-factor sign-in

Each person turns it on under **Settings > General**. There are two methods:

- An authenticator app.
- A code sent by email. This needs [email set up](#email) and an email address on the account.

The authenticator app also gives you backup codes. Keep them somewhere safe. Email codes have no backup codes.

To make it mandatory, go to **Settings > Access** and turn on **Require two-factor for all users**. If someone loses their phone, an admin can use **Reset 2FA** on their account.

There is no field for an email address in the app yet. Accounts created by single sign-on get it from the provider, if the provider says it is verified.

## Single sign-on (OIDC)

Password sign-in keeps working alongside it. This example uses Authentik.

1. In Authentik, create a confidential OAuth2/OpenID provider with the scopes `openid profile email groups`.
2. In the app, go to **Settings > Access**, then under **SSO providers** click **Add provider**.
3. Fill in these fields:

   | Field | Value |
   |---|---|
   | **Name** | `Authentik` |
   | **Slug** | `authentik` |
   | **Discovery URL** | `https://auth.example.com/application/o/<app>/.well-known/openid-configuration` |
   | **Client ID**, **Client secret** | from Authentik |
   | **Groups claim** | `groups` |

4. Save, then click **Edit** on the provider. Copy the **Callback URL** and add it to Authentik as the redirect URI. It looks like `https://models.example.com/api/auth/oidc/authentik/callback`.

The discovery URL must start with `https://`. Set your public URL first, so the callback URL is right.

The other options:

- **Auto-create users** makes a member account the first time someone signs in. Without it, unknown people are turned away.
- **Link by email** connects a sign-in to an existing account with the same verified email. It never takes over an admin or an account that has a password.
- **Admin group** makes members of that group admins. Admins who aren't in it become members at their next sign-in, unless they are the last admin.
- **Group mapping** adds people to your groups based on their provider groups. It asks for a group ID. To find the IDs, open `https://models.example.com/api/admin/groups` while signed in as an admin.
- **Trust identity provider MFA** skips the app's own two-factor step for this provider.

For Keycloak, the groups claim is often `realm_access.roles`.

## Sign-in for AI tools

AI tools can connect to the built-in [MCP server](mcp.md) by signing in with your account. It is on by default. The switch is under **Settings > API**, **Sign-in for AI tools**, for admins. Switching it off pauses connected tools without removing them.

It needs a **Public URL** that starts with `https://` and has no path. Without a Public URL it works only from the app's own computer.

The app downloads a short description of each tool from the tool's website, so it needs outgoing HTTPS and DNS. An outgoing HTTP proxy is not used for this.

## Email

Email is used for two-factor codes and print notifications. Go to **Settings > Server**, **Outgoing email (SMTP)**. Enter your mail server, save, then click **Send test email**. You can't clear these settings while someone's only second factor is email codes.

Once it works, each person can choose which print emails they get under **Settings > General**.

## Storage

Your files live in `./library` by default. To use a network share or S3 instead, go to **Settings > Storage** and click **Add backend**. You can pick SMB or S3-compatible storage. Click **Test** before you rely on it.

- **Set default** sends new files to that backend.
- **Move all here** also moves your existing files there. It copies and checks each one, then removes the original. Two backends can't share a folder, and one can't sit inside the other. Watch it on the background jobs page.

[Back up](backup.md) before you move a library.

For SMB, use an IP address or a DNS name. Names like `nas.local` don't work inside containers. For a name that only your network knows, create `compose.override.yaml` in the app's folder:

```yaml
x-hosts: &hosts
  extra_hosts: ["nas.lan:192.0.2.50"]

services:
  api: *hosts
  worker-io: *hosts
  worker-cpu: *hosts
  virtual-printer: *hosts
  orcaslicer-printer: *hosts  # leave out if you don't use OrcaSlicer
```

Add the file to the end of `COMPOSE_FILE` in `.env`, then run `docker compose up -d`:

```sh
COMPOSE_FILE=compose.yaml:compose.prod.yaml:compose.override.yaml
```

Give each storage backend its own folder. If two of them share one, the app shows a warning and won't replace a file that another entry uses.

### Moving your files

The easy way is to add a backend and use **Move all here**. If you move the files yourself instead:

1. Stop the app, then move everything inside the old folder to the new one.
2. Tell the app where they are, in one of two ways. `docker compose up -d` starts the app again.
   - For the default `./library`, change the left side of `./library:/library` on every line of `compose.yaml` that has it.
   - For any other backend, start the app first, click **Edit** and change its address. Don't add a second backend for the same files.

   A new local folder must be mounted into every container that has `/library`.
3. Run **Scan library**.

When you save a new address, the app looks for some of your files there and asks before saving if it finds none.

### Storage not connected

A local folder that is missing, or empty although the app has files recorded in it, is treated as a drive that isn't mounted. Nothing is written to it and the app keeps its records, so nothing lands on the server's own disk by mistake. Mount the drive on the host, then restart the containers (`docker compose restart`): a running container doesn't see a drive mounted afterwards. Or fix the folder in the Docker mount.

Uploads, imports, the watch folder and slice results are still accepted. They wait on the data volume, show as **waiting for storage** (also on the Jobs page), and are stored once the drive is back. A full drive or quota counts too: files wait until there is room. While files are waiting, or kept after a failure, new ones are refused once that volume has less than 1 GiB free (or 5% of it, if that is smaller). An unreachable SMB or S3 backend works the same way. Making a new version copies files, so it needs the drive. Storing never replaces a file the app didn't put there, unless you chose to replace it: if the place is taken, a new model gets another folder (`boat-2`) and otherwise the file gets another name (`part (2).stl`).

If the folder is meant to be empty (for example you restored the database and the files are gone), create any folder inside it.

## Schedules and background jobs

Under **Settings > General**, **Automation & scheduling**, you set how often the app scans the library, syncs followed collections and checks the watched folder. These are in seconds, and `0` turns a job off. A newly enabled job first runs after one full interval. To run a scan or sync now, use its button.

Under **Settings > Schedules**, you control maintenance jobs such as backups and trash cleanup, and pick the time zone they use.

## Upload limits and logs

**Settings > Server** has the largest upload and download sizes and the log level, under **Limits and logging**. The same tab shows recent logs from the app's services.
