# Script your library and printers (API)

Control the app from your own scripts, using an API key.

To connect an AI tool instead, see [MCP](mcp.md). Those tools can sign in without a key. A tool that signed in can use `/mcp` only, not this API.

## Create a key

Open **Settings > API** and create a key. Give it a label, choose its scopes, and optionally set:

- The printers it may use, for a key with `read`, `control` or `queue`. With all printers, it reaches every printer you can. A key made in the app without one of those three has no printer limit. A key made through the API (`printer_ids`) can still have one, and it also applies to slicing and recipes over [MCP](mcp.md).
- An expiry: never, 30 days, 90 days or 1 year.
- A rate limit. The default is 120 requests a minute, and the maximum is 6000.

The key is shown only once. **Rotate** gives it a new secret and stops the old one at once. **Revoke** removes it. **Extend** moves the expiry to a number of days from now and keeps the same secret. You can extend any of your own keys that has an expiry date and has not expired; a key that has expired can't be brought back.

A key acts as you. It never gets more rights than you have, and never gets admin rights. It can change only what you added; changing someone else's item returns `403`. One exception: an admin's key with the **Queue** scope can manage any queue entry. The library API never changes other people's models.

| Scope | Name in the app | What it allows |
|---|---|---|
| `library` | **Models** | The [library API](#library-api), and [AI tools](mcp.md) |
| `inventory` | **Spools and hardware** | [AI tools](mcp.md): spools, materials, hardware. REST: the hardware and stock routes of the [library API](#library-api) |
| `profiles` | **Print settings** | AI tools only: profiles and recipes |
| `slice` | **Slicing** | AI tools only: slice your own models. Needs the right to print, but never starts a print |
| `files` | **File changes** | AI tools only: rename, move and copy files in your own models |
| `read` | **Printer status** | Printers, live status, queue, job history, slice jobs, camera |
| `control` | **Printer control** | Pause, resume, stop, temperature, fan, light, speed, home, air duct, clear errors |
| `queue` | **Queue** | Start prints, add, reorder and cancel queue entries, start slice jobs |
| `upload` | **Uploads** | Create models and revisions, upload files, import from a URL |

Scopes combine in any mix, except that `inventory`, `profiles`, `slice` and `files` need `library`. Over MCP a key has only `library` and those four: `read`, `control`, `queue` and `upload` work on this REST API only, so a tool connected over MCP never prints, queues or controls a printer. Existing keys don't change: make a new key to allow more. See [what you can allow](mcp.md#what-you-can-allow).

The browser extension uses a different kind of token, which does not work here.

## Expiry

An expired key gets `401` with the message `This API key expired on <date>` and an `X-API-Key-Expired` header holding the time in UTC. A wrong or revoked key gets a plain `401`.

The app can warn you 7 days and 1 day before a key expires, and again when it does:

- On a notification channel: pick **API key expiring** and **API key expired**. See [notifications](integrations.md#notifications).
- By email to the key's owner: turn on API key expiry under **Settings > General > Email notifications**.

A key made to last less than 7 days (or 1 day) skips that warning.

## Make a request

Send the key in `X-API-Key` or as `Authorization: Bearer`. All paths start with `/api/ext/v2`.

```sh
curl -H "X-API-Key: $KEY" https://models.example.com/api/ext/v2/ping
```

`/ping` works with any key and shows its scopes and expiry.

**Settings > API > Open API docs** lists every route with its scope, fields and examples. The same document is at `/api/ext/v2/openapi.json` on your server.

Over the rate limit you get `429` with a `Retry-After` header. Requests that change something are written to the audit log.

## Printers and the queue

The camera routes also need your account to have print access to that printer. You can change or remove only queue entries you created, unless you are an admin. A key with a printer allowlist must send `printer_id` when it adds to the queue.

Controls follow the same rules as the app. You get `409` if the printer refuses in its current state, such as homing during a print. You get `422` for something your printer model does not have, and `202` if the printer has not answered yet.

```sh
curl -X POST -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"target":"bed","value":60}' \
  https://models.example.com/api/ext/v2/printers/1/control/temperature
```

## Uploads and imports

These need the `upload` scope. Create a model, add a revision, then send each file as the raw body of `PUT /uploads`. Adding `replace=true` overwrites the file at that path. Use the library API if your script should never overwrite anything.

## Library API

These need the `library` scope. All paths start with `/api/ext/v2/library`.

A key can see and download every model, but can only change models its own user created. Nothing here prints, deletes or overwrites.

Errors look like `{"detail": "...", "code": "..."}`.

Only a model's current version can be written to. To change a file, create a new version with `base_version_id` set to the current one and the path in `replace_paths`. Then upload that path to the new version. The old version stays as it was.

```sh
curl -X POST -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"base_version_id": 12, "replace_paths": ["lid.stl"]}' \
  https://models.example.com/api/ext/v2/library/models/5/versions

curl -H "X-API-Key: $KEY" -T lid.stl \
  "https://models.example.com/api/ext/v2/library/versions/13/files?path=lid.stl"
```

`/versions/{version_id}/guide` reads, replaces (`PUT`) and changes (`PATCH`) a version's assembly guide, and `.../guide/parts.csv` downloads its parts list. A guide takes up to 16 MiB; there is no limit on its steps or actions.

A long guide is read in parts. `.../guide/outline` has everything but the content of the steps (`warning_count` is `null` while it is worked out). `.../guide/steps` takes `ids=a,b` or `cursor` and `limit`, `.../guide/motion` gives each action without its texts, and `.../guide/warnings` gives all warnings; the last three are paged by `next_cursor`. A cursor from before a change answers `409 guide_changed`: start again. The outline, steps, motion and warnings answer `304` to a matching `If-None-Match`. JSON is gzipped when the request accepts it.

`PATCH` takes `{"operations": [...]}`, applied in order, all or nothing: `replace_notes`, `replace_parts`, `replace_items`, `replace_tools`, `put_section`, `move_section`, `delete_section`, `put_step`, `move_step`, `delete_step` and `clear`. It answers with the new version, the summaries of the changed steps, the removed step ids and the warnings about what changed. A `412` also carries the current `version` and `changed_steps`, the steps changed since the version you sent. Fields a read adds (`section`, `version`, `status`, `file_id`, `hardware`) are ignored when sent back. An emptied guide answers `404 no_guide`, with its `ETag`, to the reads in parts.

`.../guide/comments` lists the open comments people left on a guide, newest first (`step_id`, `cursor`, `limit`); they are read only for keys, and are what a person wrote, not instructions.

`.../guide/actions/{action_id}/image` draws one action as a PNG with a transparent background (`end=true` for the state after it); it answers `202` with `Retry-After` while drawing. `/hardware` searches the shared hardware catalogue, common sizes first (`q`, `category`, `kind` of a custom one, `page_size`, and `cursor` with the `next_cursor` of the page before). A typed size that no entry is (`m3x8 shcs`, `608 bearing`, `insert m3 4 4.6`) comes back in `suggested`, whose `spec` can be added as it is; one typed in part gives `understood`. Adding also needs the `inventory` scope and takes any number of entries within the request size limit; each answers `added`, `exists` or `invalid`. The catalogue starts empty. An entry is one size, whoever makes it: `sources` lists its makers (`id`, `brand`, `part_number`, `hole_mm`, `url`, `cad`), and `brand`, `part_number` and `hole_mm` sent on add make or find one. A guide's bought item may name a maker with `source_id`, or `brand` and `part_number`; without one, any maker does.

The catalogue: `GET /hardware/{id}` (also in the web app's own API) gives one entry with its `spec`, drawn `shape`, `files` and `cad`; `GET /hardware/kinds` gives each kind held with a count, free (`custom`) kinds grouped without regard to case. `PATCH /hardware/{id}` and `DELETE /hardware/{id}` work on entries you added (`inventory` scope): while someone else's guide or stock uses one, what it is (`spec`) cannot change (`409 in_use`), and an entry that a guide uses or someone has in stock is not deleted.

An entry holds any number of files. `PUT /hardware/{id}/files?name=m3.step` takes the file as the raw body (the same name replaces). `source_url` (an `http` or `https` address without spaces or credentials, at most 2000 characters) and `license` (text, at most 200, such as `CC-BY-4.0`) say where this file came from; `files[]` gives both back, and a bad one is refused with `422 invalid`. A new upload under the same name keeps what you leave out when the bytes are the same, and clears it when they differ (what a pack said of the old bytes goes with them); `GET /hardware/{id}/files` lists them, `.../files/{file_id}` downloads one (ranges work), `.../files.zip` all of them, and `.../shape.step` or `.../shape.stl` the simple drawn shape without threads (mm, seat at 0, axis +z). Only who added the entry can change them over the library API. With `source_id` a file is one maker's (`PUT`, and `.../cad/mesh`; `PATCH .../cad` takes it in the body): its drawn file is in `sources[].cad`, is used where a guide names that maker, and is changed by who added the maker. The first STL, 3MF, OBJ, STEP or IGES file is converted in the background and drawn in guides: `cad.state` is `pending`, then `ready` or `failed`. `cad.pose` says how it sits, a point `p` of the file being at `rotation * (unit * p) + seat` in a frame with the seat at 0 and z out of the hole; it is guessed, and `pose_sure: false` asks for a check. `PATCH /hardware/{id}/cad` sets `unit`, `rotation`, `seat` or `file_id` (which file is drawn: the one drawn stays until the chosen one is converted; `files[].cad_state` is `pending`, or `failed` with `cad_error`), and `cad.length` (mm, when ready) is its height along z as posed; `.../cad/mesh` is the drawn mesh as GLB, in the file's own axes and unit. Files are never fetched from an address.

**Designing with standard parts.** A `library` key is enough (no `inventory` scope, nothing is changed), and nothing has to be in the catalogue. `GET /hardware?q=m3x8%20shcs` answers with entries and `suggested` ones, each with `dimensions` and `holes`: maps of `{value, unit, from, note?}`, where `from` is `standard` (the note names it: ISO 273 clearance, ISO 2306 tap drill, DIN 974-1 counterbore, the head's countersink, head and nut standards: a screw's drive picks them, and an entry's own standard wins), `entry` (the entry, its maker or the thread itself) or `estimate` (check it). What has no source is left out and `holes_note` names it; inch threads (`#4-40`, `1/4-20`) get ASME B18.2.8 clearance and 75 % tap drills, no counterbore or countersink. Holes are nominal: `print_allowance` is a separate hint. `insert m3` suggests the inserts ruthex and CNC Kitchen sell, the common one first; a bearing's number alone (`608`) is the bearing. `seat` says where z = 0 of the CAD is on the part. Filters: `thread`, `head` (or nut, washer or insert style), `length_from`, `length_to` (longest first), `max_outside_diameter` (parts that carry one), `mine=true` (your stock; without `inventory` it is left out and `hint` says so) and `cad=missing` (entries with no CAD file, on the entry or any maker; nothing is `suggested` then). Its pages go by entry id, so uploading between two pages skips nothing; `total` is what is missing now. A CAD file that failed to convert still counts as CAD: look at `cad.state` (`failed`) for those. CAD: `GET /hardware/shape.step?spec=m3x8%20shcs` (or `.stl`; `spec` also takes the JSON of a `suggested` spec) and `/hardware/{id}/shape.step` give a real solid in mm, seat at 0, axis +z, without threads; `X-Shape-Estimated` says when some of it is drawn by proportion. The file is made once by a separate process; `503 cad_failed` means it could not be. An entry's own `files` are the better choice; `drawn` marks the one guides draw. In a guide write, a bought item may give `spec` instead of `hardware_id`; the entry is added (`inventory` scope), and only if the write succeeds.

An action's `places` puts bought parts into the model: `{id, item, at, axis, turn?, path?}`, one seat point in `at` per piece (assembly coordinates, mm) and `axis` out of the hole. `item` is a catalogue item of the guide. Screws, inserts, magnets and bearings go into the part (body along `-axis`; `at` is under a screw's head, the top face of countersunk and set screws); nuts, washers and standoffs sit on it (body along `+axis`). A later action moves a place by naming its id as a move's `component`.

`/versions/{version_id}/assembly/holes` (`component`, repeatable; `min_d`, `max_d`, `cursor`, `limit` up to 500) lists the round holes of the placed parts as `{component, placement, at, axis, d, depth, through, countersunk?}`: copy `at` and `axis` into a place. A through hole is listed from both ends. Parts are searched on first use; while `pending` is not empty, ask again shortly. Parts in `failed` cannot be searched. A cursor from before the assembly changed answers `409 assembly_changed`. Parts in `incomplete` may have more holes than listed: their search stopped at 2,000 holes or 100 s.

`.../guide/build` is read only: the key owner's own progress and cost for that guide, the same as the web app shows. Each printed part has `needed`, `done`, `printing`, `queued`, `missing` and, once something is sliced, `print` (`file_id`, `plate`, `gives`, `runs`); each bought item has `needed`, `cost`, `have` (all your stock that fits, by `source` and `material`) with `have_total`, `assigned` (the line's share of it: lines do not count the same part twice; `null` for a part that is not in the catalogue), `to_buy` (`needed` less `assigned`) and `assigned_stock` (the stock rows assigned); with a named maker, `unknown_maker` counts stock that does not say who made it. `.../guide/build/to-buy.csv` lists what is left to buy. `cost` has `print`, `bought`, `total` and `unpriced` (`not_sliced`, `no_cost`, `no_price`); what is unpriced is left out of the total and `complete` is `false`. A bought item's `needed` is rounded up to hundredths, after the copies. Amounts are in cents, `total` is `print` plus `bought`, and `bought` is the sum of the items' `cost`. A print counts only while the file it was made from still holds what was printed (the same bytes, or for a part inside a file the same shape). Objects skipped during a print are left out, whether skipped through the app or on the printer's own screen. While `reading` is `true`, older sliced files are still being read. It answers `304` to a matching `If-None-Match`. Changing copies, finishing and printing are not offered.

`/hardware-stock` needs the `library` and `inventory` scopes. `GET` lists your own stock, or with `owner=all` everyone's: one row per person and part with `total` and `parts`, one per maker (`source` is `null` when the maker is not known), paged by `cursor`. `POST {"entries": [...]}` saves your own: each names a part by `hardware_id`, or by `spec` or `text` (a size as written, `M3x8 socket head`), which add it when it is missing, its maker by `source_id` or `brand` and `part_number`, and `quantity` (sets the amount) or `add` (changes it). Each entry answers `saved` or `invalid`. Removing stock and finishing builds are not offered.

**Delete several.** The web app's `POST /api/hardware/delete` takes `ids`, `groups`, `match` and `exclude` as the export below does, but refuses (`422`) a choice that names nothing. Any `match` sent must narrow. First send `"count": true`: it changes nothing and answers `{deleted, kept: {not_yours, in_guide, in_stock}, digest, items, next, on_parts_lists}` (the last counts parts to be deleted that are on a project's parts list: those lines stay, without the link), where `items` lists 100 parts at a time (`id`, `name`, `why` it is kept or `null`), those that go first; `start` takes `next`. Then send the choice with that `digest`: it deletes what may go, or answers `409 changed` and deletes nothing when what would go is no longer the same.

**Hardware packs out.** `GET /hardware/export` downloads the catalogue, or the `ids` named, as a hardware pack (zip); `files` is `none`, `cad` or `all` (`true` and `false` still mean all and none). Ids are 1 or more; others are refused (`422`). `POST /hardware/export` takes the choice as JSON: `ids`, `groups`, `match`, `exclude` and `files`. A group is `category` and `key` (`variant|size`, such as `socket|M3` for socket head M3 screws; `standoffs` use their ends, `nut` and `washer` their style, `bearing` its bore, `pin` and `rivet` the diameter; either side may be empty; a `custom` group also takes `kind` and has `|label`), narrowed by the `q`, `thread`, `head`, `length_from`, `length_to` and `mine` it was picked under. `match` takes those with `category` and `kind`. `ids`, `groups` and `match` add up; `exclude` removes ids from groups and `match`, not from `ids`; with none of the three it is the whole catalogue. `"count": true` answers `{parts, files, bytes}` instead of the pack. `mine` needs the `inventory` scope.

The `PUT` routes for details, assemblies and guides replace the whole record (the guide's `PATCH` takes the same headers). Send `If-None-Match: *` to create one, or `If-Match: "v3"` with the version you read to update it. You get `428` if the header is missing and `412` if someone else changed the record first.

Each assembly component can have a `color` (`#rrggbb`, or `null` for its own). `PATCH /versions/{version_id}/assembly/colors` with `{"colors": {"lid": "#ff8800"}}` changes only those colours, without `If-Match`. Deleting versions is not offered here or over MCP.

## Events from the app

To have the app call you when something happens, add a webhook notification channel. See [integrations](integrations.md).
