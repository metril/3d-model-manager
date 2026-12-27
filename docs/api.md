# Script your library and printers (API)

Control the app from your own scripts, using an API key.

To connect an AI tool instead, see [MCP](mcp.md). Those tools can sign in without a key. A tool that signed in can use `/mcp` only, not this API.

## Create a key

Open **Settings > API** and create a key. Give it a label, choose its scopes, and optionally set:

- A printer allowlist. If you leave it empty, the key reaches every printer you can.
- An expiry: never, 30 days, 90 days or 1 year.
- A rate limit. The default is 120 requests a minute, and the maximum is 6000.

The key is shown only once. **Rotate** gives it a new secret and stops the old one at once. **Revoke** removes it.

A key acts as you. It never gets more rights than you have, and never gets admin rights. It can change only what you added; changing someone else's item returns `403`. One exception: an admin's key with the **Manage queue** scope can manage any queue entry. A `library` key can never change other people's models.

| Scope | Label in the app | What it allows |
|---|---|---|
| `read` | **Read status** | Printers, live status, queue, job history, slice jobs, camera |
| `control` | **Control printers** | Pause, resume, stop, temperature, fan, light, speed, home, air duct, clear errors |
| `queue` | **Manage queue** | Add, reorder and cancel queue entries, start prints, start slice jobs |
| `upload` | **Upload / import** | Create models and revisions, upload files, import from a URL |
| `library` | **Manage your models** | The [library API](#library-api), and [AI tools](mcp.md) |
| `profiles` | **Change print settings** | AI tools only: profiles and recipes |
| `inventory` | **Edit your spools** | AI tools only: spools and materials |
| `slice` | **Slice your models** | AI tools only: slice your own models. Needs the right to print, but the key can't print |
| `files` | **Rename, move and copy your files** | AI tools only: files in your own models |

`profiles`, `inventory`, `slice` and `files` need `library`, and work only on `/mcp`. `library` can't be combined with `control`, `queue` or `upload`. Existing keys don't gain them: make a new key. See [what you can allow](mcp.md#what-you-can-allow).

The browser extension uses a different kind of token, which does not work here.

## Make a request

Send the key in `X-API-Key` or as `Authorization: Bearer`. All paths start with `/api/ext/v2`.

```sh
curl -H "X-API-Key: $KEY" https://models.example.com/api/ext/v2/ping
```

`/ping` works with any key and shows its scopes and expiry.

The full request and response fields are in `/openapi.json` on your server. **Settings > API** also has curl examples under **API reference**.

Over the rate limit you get `429` with a `Retry-After` header. Requests that change something are written to the audit log.

## Printer and queue routes

| Method and path | Scope | What it does |
|---|---|---|
| `GET /printers` | `read` | List printers |
| `GET /printers/{id}/status` | `read` | Live status |
| `GET /printers/{id}/camera/snapshot` | `read` | One camera picture |
| `GET /printers/{id}/camera/stream` | `read` | Camera stream |
| `POST /printers/{id}/camera/token` | `read` | Short-lived camera links for an image tag |
| `GET /printers/{id}/thumbnail` | `read` | Plate picture of the current job |
| `GET /print-jobs` | `read` | Print history |
| `GET /queue` | `read` | The print queue |
| `GET /models/{id}/printables` | `read` | Sliced files of a model that can be queued |
| `GET /slice-jobs/{id}` | `read` | Progress of a slice job |
| `POST /printers/{id}/pause`, `/resume`, `/stop` | `control` | Control the running print |
| `POST /printers/{id}/control/{name}` | `control` | See below |
| `POST /printers/{id}/print` | `queue` | Start a print |
| `POST /queue` | `queue` | Add to the queue |
| `PATCH /queue/{id}` | `queue` | Move or reschedule an entry |
| `DELETE /queue/{id}` | `queue` | Remove an entry |
| `POST /files/{id}/slice` | `queue` | Start a slice job on your own model (admins: any model) |

The camera routes also need your account to have print access to that printer. You can change or remove only queue entries you created, unless you are an admin.

Control names and bodies:

| Name | Body |
|---|---|
| `temperature` | `{"target": "nozzle" \| "bed" \| "chamber", "value": 60}` |
| `fan` | `{"fan": "part" \| "aux" \| "chamber", "pct": 50}` |
| `light` | `{"on": true}` |
| `speed` | `{"level": 2}` (1 to 4) |
| `airduct` | `{"mode": "cooling" \| "heating"}` |
| `home`, `clear-hms` | none |

Controls follow the same rules as the app. You get `409` if the printer refuses in its current state, such as homing during a print. You get `422` for something your printer model does not have, and `202` if the printer has not answered yet.

```sh
curl -X POST -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"target":"bed","value":60}' \
  https://models.example.com/api/ext/v2/printers/1/control/temperature
```

## Upload and import routes

These need the `upload` scope.

| Method and path | What it does |
|---|---|
| `POST /models` | Create a model, for example `{"name": "Benchy"}` |
| `POST /models/{id}/revisions` | Add a revision |
| `PUT /uploads?model_id=&revision_id=&rel_path=` | Upload a file as the raw body |
| `POST /imports` | Import from a gallery URL, for example `{"url": "..."}` |

Adding `replace=true` to an upload overwrites the file at that path. Use the library API if your script should never overwrite anything.

## Library API

These need the `library` scope. All paths start with `/api/ext/v2/library`.

A key can see and download every model, but can only change models its own user created. Nothing here prints, deletes or overwrites.

| Method and path | What it does |
|---|---|
| `GET /models` | Search: `q`, `tag`, `category_id`, `mine`, `page`, `page_size` (up to 100) |
| `POST /models` | Create a model |
| `GET`, `PATCH /models/{id}` | Read or change name, description, category, tags, metadata |
| `GET`, `POST /models/{id}/versions` | List versions, or create one |
| `GET /versions/{id}` | Files and conversion state |
| `PUT /versions/{id}/files?path=` | Upload a new file as the raw body |
| `GET /files/{id}/content` | Download |
| `GET /files/{id}/parts` | Parts inside a multi-part file |
| `GET`, `PUT /files/{id}/design-source` | CAD details of a file |
| `GET`, `PUT /versions/{id}/assembly` | Assembly and exploded views |
| `GET /versions/{id}/assembly/image?view=` | PNG picture. `202` means try again after `Retry-After` |
| `GET /categories`, `GET /tags` | Lists |

Errors look like `{"detail": "...", "code": "..."}`.

Only a model's current version can be written to. To change a file, create a new version with `base_version_id` set to the current one and the path in `replace_paths`. Then upload that path to the new version. The old version stays as it was.

```sh
curl -X POST -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"base_version_id": 12, "replace_paths": ["lid.stl"]}' \
  https://models.example.com/api/ext/v2/library/models/5/versions

curl -H "X-API-Key: $KEY" -T lid.stl \
  "https://models.example.com/api/ext/v2/library/versions/13/files?path=lid.stl"
```

The two `PUT` routes for details replace the whole record. Send `If-None-Match: *` to create one, or `If-Match: "v3"` with the version you read to update it. You get `428` if the header is missing and `412` if someone else changed the record first.

## Events from the app

To have the app call you when something happens, add a webhook notification channel. See [integrations](integrations.md).
