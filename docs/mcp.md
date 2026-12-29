# Use your library from AI tools (MCP)

Connect an AI tool to your model library, then ask it to find, organize and add models. If you allow it, it can also change print settings, edit your spools, slice and tidy your files.

The app has an [MCP](https://modelcontextprotocol.io) server built in. There is nothing extra to install or switch on.

## Get started

Connect by signing in. Your AI tool opens the app in your browser, and you choose what it may do. There is no key to copy.

Sign-in has been built to the MCP specification, but of the tools on this page only Claude Code has been tried with it, on the same computer as the app and through an HTTPS proxy. If yours does not work, [use an API key](#use-an-api-key).

### 1. Check that sign-in is available

It needs one of these:

- A **Public URL** under **Settings > Server** that starts with `https://` and has no path, for example `https://models.example.com`.
- No Public URL, and a tool on the same computer as the app, using `http://localhost:8080`.

An admin can see the state, and switch sign-in off, under **Settings > API**, **Sign-in for AI tools**. It is on by default.

### 2. Add the server

The address is your app's URL followed by `/mcp`, with no slash at the end. Give your tool the address and no key. For Claude Code:

```sh
claude mcp add --transport http --scope user 3d-models https://models.example.com/mcp
claude mcp login 3d-models
```

See [Set up your client](#set-up-your-client) for other tools.

### 3. Allow it

Your browser opens the app. Sign in if asked. The page shows:

- The address of the tool that is asking. The name it gives itself can be anything, so go by the address.
- Where it sends you back to, and which account you are using.
- A tick box for each thing the tool asks to do, all on at the start. **Models** is always on; the rest are [areas](#what-you-can-allow).

Choose **Allow** or **Deny**. If the page warns that the tool is a program on this computer, allow it only if you just started connecting it yourself.

### 4. Try it

Ask your AI tool:

> List the ten models I changed most recently.

## Connected tools

**Settings > API**, **Connected tools** lists each tool you allowed, what it may do and when it was last used. **Remove** stops it at once. Admins see and can remove everyone's.

A connection also ends when:

- You change your password, or an admin resets it.
- Your account is deactivated or deleted.
- It is not used for 90 days.
- The tool signs out, or an old sign-in token of its is used again, which can mean it was copied.

It stops working while sign-in is switched off, or while the Public URL differs from the one you connected with. It stays in the list and works again if you change back, so remove it if you don't want that.

A connection never gains anything on its own. To allow more, connect the tool again.

## Use an API key

Use a key for tools that cannot sign in, such as Gemini CLI, and for scripts.

Open **Settings > API** and create a key. Tick **Models** (`library`). You can also tick [areas](#what-you-can-allow). A key may hold the printer scopes too, such as **Printer control** or **Queue**: they work on the [REST API](api.md) only. The **Printer control**, **Queue** and **Uploads** permissions never work over `/mcp`. A key made in the app without **Printer status**, **Printer control** or **Queue** has no printer limit; one set through the API still applies to slicing and recipes here. An existing key never gains an area: to allow more, make a new key.

Copy the key right away. It is shown only once. Then put it in an environment variable:

```sh
export MODELS_MCP_KEY='tdmm_your_key_here'
claude mcp add --transport http --scope user 3d-models https://models.example.com/mcp \
  --header "Authorization: Bearer $MODELS_MCP_KEY"
```

Send the key as `Authorization: Bearer <key>` or `X-API-Key: <key>`.

On your home network without HTTPS, use something like `http://192.0.2.10:8080/mcp`. The key then travels unencrypted.

If you set a **Public URL**, you have to use that hostname. See [Errors](#errors).

## Set up your client

Any client works if it speaks streamable HTTP, and either signs in or lets you send a header.

Claude Code is tested with this app: with a key, and with sign-in on the same computer and through an HTTPS proxy. All other setups follow each vendor's documentation and are untested.

### Claude Code

Sign in with the two commands under [Add the server](#2-add-the-server), or run `/mcp` inside Claude Code and follow the steps.

On a computer with no browser, run `claude mcp login --no-browser 3d-models`.

With a key, the command under [Use an API key](#use-an-api-key) expands the variable right away, so the key itself is saved in `~/.claude.json`. To keep the key out of the file, put this in a `.mcp.json` file in your project:

```json
{
  "mcpServers": {
    "3d-models": {
      "type": "http",
      "url": "https://models.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MODELS_MCP_KEY}" }
    }
  }
}
```

[Claude Code MCP docs](https://code.claude.com/docs/en/mcp)

### claude.ai and Claude Desktop connectors

Go to **Customize > Connectors > Add custom connector** and enter your `/mcp` address. Then sign in when asked.

Your server has to be reachable from the public internet with HTTPS on port 443.

[Custom connector docs](https://claude.com/docs/connectors/custom/remote-mcp)

### ChatGPT

Add a custom app (connector) with your `/mcp` address and choose OAuth. Your server has to be reachable from the public internet with HTTPS. ChatGPT does not accept API keys.

[ChatGPT sign-in docs](https://developers.openai.com/plugins/build/auth)

### Claude Desktop with a server on your network

This way uses a key. Claude Desktop reaches a local server through [mcp-remote](https://github.com/punkpeye/mcp-remote), which needs Node.js. Add this to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "3d-models": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote", "https://models.example.com/mcp",
        "--header", "Authorization:${AUTH_HEADER}"
      ],
      "env": { "AUTH_HEADER": "Bearer YOUR_KEY" }
    }
  }
}
```

Keep the colon in `Authorization:${AUTH_HEADER}` without a space after it.

If your address starts with `http://` and is not `localhost`, add `"--allow-http"` to `args`. Only do that on a network you trust.

### Cursor

`~/.cursor/mcp.json`. To sign in, leave out `headers`.

With a key:

```json
{
  "mcpServers": {
    "3d-models": {
      "url": "https://models.example.com/mcp",
      "headers": { "Authorization": "Bearer ${env:MODELS_MCP_KEY}" }
    }
  }
}
```

### VS Code

`.vscode/mcp.json`. To sign in, leave out `inputs` and `headers`.

With a key, VS Code asks you for it:

```json
{
  "inputs": [
    { "type": "promptString", "id": "models-key", "description": "3D models API key", "password": true }
  ],
  "servers": {
    "3d-models": {
      "type": "http",
      "url": "https://models.example.com/mcp",
      "headers": { "Authorization": "Bearer ${input:models-key}" }
    }
  }
}
```

### Codex

To sign in:

```sh
codex mcp add 3d-models --url https://models.example.com/mcp
codex mcp login 3d-models
```

With a key, in `~/.codex/config.toml`:

```toml
[mcp_servers.3d-models]
url = "https://models.example.com/mcp"
bearer_token_env_var = "MODELS_MCP_KEY"
```

### Gemini CLI

Use a key. In `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "3d-models": {
      "httpUrl": "https://models.example.com/mcp",
      "headers": { "Authorization": "Bearer ${MODELS_MCP_KEY}" }
    }
  }
}
```

## What you can allow

**Models** lets a tool search and download every model, create models and edit your own. Each area below adds to it. You choose areas when you allow a tool, or when you make a key.

An area is only available if your account may do the same in the app. **Slicing** needs the right to print, although a tool never prints.

### Print settings

Read slicer profiles and print recipes, compare them, change or copy them, and undo changes.

- "Which of my filament profiles differ from the vendor PETG preset?"
- "Make a copy of my 0.2 mm process profile with 4 walls."
- "Lower the nozzle temperature of my PLA profile by 5 degrees."

A recipe can name one printer: one your account may print on (an API key limited to some printers, only those). Naming it sends nothing to it.

### Spools and hardware

List spools, add your own, update the ones you added, and add materials to the shared list.

- "How much black PLA do I have left?"
- "Add a new 1 kg spool of red PETG."
- "I used 120 g from my white spool. Update it."

A tool can't load a spool into a printer, or change the tray and slicer preset fields or nozzle temperatures. It can't change the material type of a loaded spool. If Spoolman owns a spool's used weight, change it there.

### Slicing

Slice a file of your own model, watch the job, see the time, filament and a picture of the plate, and compare results.

- "Slice `bracket.stl` with my PETG recipe and tell me the print time."
- "Slice it again with 40% infill and compare the two."

A tool with only **Slicing** can list your print recipes to choose one, but cannot change them.

### File changes

Rename, move and copy files in your own models, pick a cover from a model's images, and add categories.

- "Move all the STL files in my Lamp model into a `parts` folder."
- "Use `front.jpg` as the cover of the Storage box model."

A move or copy is refused if the path is taken, the extension changes, or the file isn't stored yet. A file that a queued print uses is not moved, and `create_version` cannot leave it out of the new version. That includes a queued whole model or an open batch that would print it. Sliced files and G-code are not copied.

## Limits

**Your own things only.** A tool slices and moves files only in your models, and changes only spools you added. Being an admin makes no difference. It can read other people's profiles and recipes, but a change to one becomes your copy.

**Copies instead of changes.** A tool saves a copy, with "AI" in the name, rather than change:

- a system preset, or another person's profile or recipe;
- anything a waiting print, unfinished slice, saved pipeline or open batch uses. Failed and skipped prints count until you remove them from the queue, because you can still retry or resume them;
- a profile that another person's profile or recipe builds on.

The original stays as it was. A copy never carries post-processing scripts or printer connection settings. It can carry other G-code and values from the source. The tool is told which of those differ from the vendor preset and are G-code, beyond the limits below or without a limit, or that there is no preset to compare with.

**Temperatures, speeds and G-code.**

- Nozzle temperature stays within the range of the vendor preset the profile comes from. Bed and chamber stay within 10 °C of that preset. Volumetric flow stays at or below 120% of it. Without such a preset, these can't be changed.
- Speeds and accelerations stay within the printer profile's machine limits.
- G-code can only gain lines: messages, short waits, fan and, for filaments, temperature commands. This works for filament start and end and layer change G-code. Existing lines are never changed.
- Machine start and end G-code, machine limits, bed size, clearances and scripts can't be changed at all.
- Reset and undo follow the same limits. They can also return to the vendor preset's own value, or to "use the printer's value".
- At most 40 settings at a time. If one is refused, nothing is saved.

**Rates.** These count per person, across all your keys and connections:

| What | Limit |
|---|---|
| Slices running or waiting | 2 |
| Slices started | 20 an hour |
| File copies | 50 an hour |
| New materials, new categories | 30 an hour each |

## History and Undo

Profiles and recipes keep a history, and one a tool changed is marked **Changed by AI**. Open **History** under **Inventory > Profiles & recipes**, or in the profile editor, to see each change and undo it. The app keeps the last 50 versions, and always what you had before the first AI change. An entry whose following versions were removed says so and names nobody.

A tool can also undo, but only on your own profile or recipe that nothing is using, and only to values it could set itself.

## Sliced by AI

A file a tool sliced is marked **Sliced by AI**. A sliced file uploaded with a library key, by a script too, or by a connected tool is marked **Uploaded by a tool**. The app never picks either to print by itself, for example when you print a whole model, a project or a batch. To print one, choose it in the model's file list. Slicing in the app is not affected.

## Things to ask

- "Do I already have a cable clip? Show me the files."
- "Which of my models have no category? Suggest one for each and wait for my OK."
- "Tag everything that is for the workshop with `workshop`."
- "Create a model called Wall hook and upload `hook.stl` from this folder."
- "I changed `lid.stl`. Upload it as a new version of the Storage box model."
- "Build an assembly for my Lamp model with an exploded view, then show me the picture."
- "Write an assembly guide with a parts list for my Lamp model."
- "Mark `bracket.stl` as made in OpenSCAD, with these parameters."

Uploading a file from your computer needs a tool that can read local files and send HTTP requests, such as a coding agent.

## Tools

A tool only sees the tools of what you allowed. These come with **Models**.

Read:

| Tool | What it does |
|---|---|
| `search_models` | Find models by text, tag or category, newest change first |
| `get_model` | One model, its current version and whether you can edit it |
| `list_versions` | The versions of a model |
| `get_version` | The files in a version and their conversion state |
| `list_categories` | Categories |
| `list_tags` | Tags |
| `get_parts` | The parts inside a multi-part file |
| `get_assembly` | A version's assembly and saved exploded views |
| `get_assembly_image` | A picture of the assembly, whole or exploded |
| `get_design_source` | The CAD details recorded for a file |
| `get_assembly_guide` | A version's assembly guide: whole when short, else its outline, chosen steps or warnings in pages |
| `get_guide_step_image` | A picture of one action of a guide: what it adds or moves, with arrows |
| `find_hardware` | Search the shared hardware catalogue, also by thread, head, length and what you have in stock, or only the parts with no CAD file |
| `get_hardware` | What it takes to design with a part: dimensions, holes to model, and its CAD as STEP or STL |
| `get_download_url` | How to download a file |

Write:

| Tool | What it does |
|---|---|
| `create_model` | Create an empty model |
| `create_version` | Start a new version before changing files |
| `update_model` | Change name, description, category, tags or metadata |
| `get_upload_instructions` | How to upload one new file |
| `set_assembly` | Replace the assembly of the current version |
| `set_part_colors` | Colour parts of that assembly, leaving the rest as it is |
| `update_assembly_guide` | Change the assembly guide of the current version, one step or list at a time; also writes a new one |
| `set_design_source` | Record or remove the CAD details of a file |

See [your library](library.md) for what versions, assemblies and design sources are.

Areas add these:

| Area | Tools |
|---|---|
| Print settings | `find_profiles`, `get_profile`, `compare_profiles`, `save_profile`, `list_recipes`, `save_recipe`, `restore_version` |
| Spools and hardware | `list_spools`, `save_spool`, `list_materials`, `create_material`, `add_hardware` (also needs the right to change your models), `list_hardware_packs`, `preview_hardware_import`, `get_hardware_import_upload`, `get_hardware_import`, `apply_hardware_import` |
| Slicing | `start_slice`, `get_slice`, `cancel_slice`, `compare_slices`, `list_recipes` |
| File changes | `move_files`, `copy_file`, `set_cover`, `create_category` |

## Designing with standard parts

Working on a design in OpenSCAD, build123d, FreeCAD or another CAD tool? Connect the app and ask for what you need, for example "design a box with a lid held by four M3 screws and heat-set inserts". The AI looks the parts up with `find_hardware` and `get_hardware`, without adding anything to the catalogue, and downloads their STEP or STL files. Looking parts up changes nothing: it needs no right to change models or to add hardware.

Every number says whether it comes from a standard, from the entry or its maker, or is an estimate. The CAD is simplified (no threads), in mm, with z = 0 at the seat and +z out of the hole. What has no source is left out, and the answer says so (inch parts have no counterbore or countersink size). A size that names several parts, such as `insert m3`, lists them all with the common one first; those the catalogue holds carry their `id`. A download link given to an app connected by sign-in works for 10 minutes.

## What the AI can't do

Whatever you allow, a tool can't:

- print, or add anything to the queue;
- control a printer;
- delete or replace files, models, profiles or recipes. A changed file goes into a new version, and the old one stays;
- change scripts.

It can rename models, change their details, replace a model's tags, colour assembly parts, replace an assembly or design source record, and change or delete parts of an assembly guide. Ask it to show you the change first if that matters to you. If you lose the right to do something in the app, your tools lose it too.

Writes are recorded in the audit log. You can revoke a key or remove a connected tool under **Settings > API** at any time, and it stops working at once. Changing your password removes all your keys and connections.

## Answers

Every tool answers once, as compact JSON text. Empty fields are left out of models, versions, assemblies, design sources, spools, materials and slices.

A long answer stays under 50,000 characters and ends with `next_cursor`. The AI calls the same tool again with it as `cursor`. A long list of files, versions, spools, materials, categories or tags then comes in id order, and changes in between neither repeat nor skip an entry. A model search, the parts of a file, an assembly and a design source have to start over if they changed in between. A tool that writes never pages: when its answer is cut, it names the tool that reads it all.

The AI gets the ids it needs from the answers: your recipe list also names the printers you can see (name and model, and whether you may print on them) and the recent changes of your own recipes, and your spool list also names the storage places.

## How uploads and downloads work

File contents do not pass through MCP. The AI asks for instructions, gets back an HTTP request, and sends the file itself. The request includes a header that works for that one request and expires after 10 minutes, with a key as with sign-in, so the AI never needs your key. The header stops working at once when the key is revoked, rotated or expires, or the sign-in is removed.

The request is a `PUT` with the file as the raw body. It adds one new path to the model's current version. If the path already exists, the AI has to create a new version first and name the path in `replace_paths`.

If another model already holds the same file, the upload is refused as a duplicate. If you meant to do that, the AI can add `&allow_duplicate=true` to the address.

The upload size limit is 4 GiB unless you changed **Max upload (MB)** under **Settings > Server**.

## Errors

| Error | Cause | Fix |
|---|---|---|
| 401 | Missing, wrong, expired or revoked key or sign-in, or a disabled user | With a key, check the header and the environment variable. Otherwise connect the tool again |
| 403 `missing_scope` | The key or connection does not have the area for that tool | Connect the tool again, or make a new key |
| 404 on a `/.well-known/` address | Sign-in is off or not available | See [Check that sign-in is available](#1-check-that-sign-in-is-available) |
| 403 `no_permission` | The key's user may no longer edit the library | Ask an admin to check the user's role |
| 403 `not_owner` | The model or spool belongs to someone else | Only its creator can change it this way |
| 409 or 422 on a change | The change is not allowed, and the message says why | See [troubleshooting](troubleshooting.md#api-and-ai-tools) |
| 403 `Origin not allowed` | The request has an `Origin` header that does not match the **Public URL** | Use a client that sends no `Origin`, or set **Public URL** to that origin |
| 405 | There is a slash after `/mcp` | Remove it |
| 404 | Wrong address, or no such model, version or file | Check the address and the ID |
| 421 `unexpected Host` | A **Public URL** is set and you used another hostname or a LAN IP | Connect with the **Public URL** hostname. Behind a reverse proxy, pass the `Host` header through |
| 429 | Over the rate limit: 120 requests a minute for a connected tool, the key's own limit, or one of the [limits](#limits) | Wait for the time in `Retry-After`. For a key, you can set a higher limit |

Without a **Public URL**, any hostname works, but every request with an `Origin` header is refused.

A 401 or 421 usually shows up in your client as a failed connection. You can see the real answer with curl:

```sh
curl -i -H "Authorization: Bearer $MODELS_MCP_KEY" https://models.example.com/mcp
```

Here, an answer of 405 means the address, hostname and key are fine, because the address only accepts `POST`.
