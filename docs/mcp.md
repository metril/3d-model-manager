# Use your library from AI tools (MCP)

Connect an AI tool to your model library, then ask it to find, organize and add models.

The app has an [MCP](https://modelcontextprotocol.io) server built in. There is nothing extra to install or switch on.

## Get started

### 1. Create a key

Open **Settings > API** and create a key. Tick the **Manage my models** scope (`library`). You can add **Read status** (`read`), but no other scope.

Copy the key right away. It is shown only once. Then put it in an environment variable:

```sh
export MODELS_MCP_KEY='tdmm_your_key_here'
```

### 2. Connect

The address is your app's URL followed by `/mcp`, with no slash at the end. For Claude Code:

```sh
claude mcp add --transport http --scope user 3d-models https://models.example.com/mcp \
  --header "Authorization: Bearer $MODELS_MCP_KEY"
```

On your home network without HTTPS, use something like `http://192.0.2.10:8080/mcp`. The key then travels unencrypted.

If you set a **Public URL** under **Settings > Server**, you have to use that hostname. See [Errors](#errors).

### 3. Try it

Ask your AI tool:

> List the ten models I changed most recently.

## Set up your client

Any client works if it speaks streamable HTTP and lets you send a header. Send the key as `Authorization: Bearer <key>` or `X-API-Key: <key>`. There is no OAuth sign-in.

Claude Code is tested with this app. The other setups follow each vendor's documentation and are untested.

### Claude Code

The command in [Connect](#2-connect) expands the variable right away, so the key itself is saved in `~/.claude.json`.

To keep the key out of the file, put this in a `.mcp.json` file in your project:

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

### Claude Desktop with a server on your network

Claude Desktop reaches a local server through [mcp-remote](https://github.com/punkpeye/mcp-remote), which needs Node.js. Add this to `claude_desktop_config.json`:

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

### claude.ai and Claude Desktop connectors

Go to **Customize > Connectors > Add custom connector** and enter your `/mcp` address. Give the API key as a bearer token in the `Authorization` header.

Your server has to be reachable from the public internet on port 443. On Team and Enterprise plans, an owner adds one key that everyone shares, so everyone acts as that key's user.

[Custom connector docs](https://claude.com/docs/connectors/custom/remote-mcp)

### Cursor

`~/.cursor/mcp.json`:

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

`.vscode/mcp.json`. VS Code asks you for the key.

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

`~/.codex/config.toml`:

```toml
[mcp_servers.3d-models]
url = "https://models.example.com/mcp"
bearer_token_env_var = "MODELS_MCP_KEY"
```

### Gemini CLI

`~/.gemini/settings.json`:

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

### ChatGPT

ChatGPT on the web cannot connect, because it does not accept API keys.

## Things to ask

- "Do I already have a cable clip? Show me the files."
- "Which of my models have no category? Suggest one for each and wait for my OK."
- "Tag everything that is for the workshop with `workshop`."
- "Create a model called Wall hook and upload `hook.stl` from this folder."
- "I changed `lid.stl`. Upload it as a new version of the Storage box model."
- "Build an assembly for my Lamp model with an exploded view, then show me the picture."
- "Mark `bracket.stl` as made in OpenSCAD, with these parameters."

Uploading a file from your computer needs a tool that can read local files and send HTTP requests, such as a coding agent.

## Tools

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
| `get_download_url` | How to download a file |

Write:

| Tool | What it does |
|---|---|
| `create_model` | Create an empty model |
| `create_version` | Start a new version before changing files |
| `update_model` | Change name, description, category, tags or metadata |
| `get_upload_instructions` | How to upload one new file |
| `set_assembly` | Replace the assembly of the current version |
| `set_design_source` | Record or remove the CAD details of a file |

See [your library](library.md) for what versions, assemblies and design sources are.

## What the AI can and cannot do

It can:

- See and download every model in the library, including other users' models.
- Create models. They belong to the user who made the key.
- Edit that user's own models. This applies to admins too.

It cannot:

- Print, queue, slice or control a printer.
- Delete anything.
- Overwrite a file. A changed file goes into a new version, and the old version stays.
- Create or change anything if the key's user has lost permission to edit the library.

It can rename models, change their details, replace a model's tags, and replace an assembly or design source record. Ask it to show you the change first if that matters to you.

Writes are recorded in the audit log. You can revoke the key under **Settings > API** at any time, and it stops working at once. Changing your password removes all your keys, so create a new one afterwards.

## How uploads and downloads work

File contents do not pass through MCP. The AI asks for instructions, gets back an HTTP request, and sends the file itself with your key.

The request is a `PUT` with the file as the raw body. It adds one new path to the model's current version. If the path already exists, the AI has to create a new version first and name the path in `replace_paths`.

If another model already holds the same file, the upload is refused as a duplicate. If you meant to do that, the AI can add `&allow_duplicate=true` to the address.

Claude Code may refuse to run a `curl` command that contains `$MODELS_MCP_KEY`. Put the header in a file that only you can read, and tell it to use that file:

```sh
(umask 077; echo "Authorization: Bearer $MODELS_MCP_KEY" > ~/.3d-models-header)
curl -H @"$HOME/.3d-models-header" -T hook.stl "<address from the instructions>"
```

The upload size limit is 4 GiB unless you changed **Max upload (MB)** under **Settings > Server**.

## Errors

| Error | Cause | Fix |
|---|---|---|
| 401 | Missing, wrong, expired or revoked key, or a disabled user | Check the header and the environment variable. Create a new key if needed |
| 403 `missing_scope` | The key lacks the `library` scope | Create a key with **Manage my models** |
| 403 `no_permission` | The key's user may no longer edit the library | Ask an admin to check the user's role |
| 403 `not_owner` | The model belongs to someone else | Only its creator's key can change it |
| 403 `Origin not allowed` | The request has an `Origin` header that does not match the **Public URL** | Use a client that sends no `Origin`, or set **Public URL** to that origin |
| 405 | There is a slash after `/mcp` | Remove it |
| 404 | Wrong address, or no such model, version or file | Check the address and the ID |
| 421 `unexpected Host` | A **Public URL** is set and you used another hostname or a LAN IP | Connect with the **Public URL** hostname. Behind a reverse proxy, pass the `Host` header through |
| 429 | Over the key's rate limit (120 requests a minute by default) | Wait for the time in `Retry-After`, or create a key with a higher limit |

Without a **Public URL**, any hostname works, but every request with an `Origin` header is refused.

A 401 or 421 usually shows up in your client as a failed connection. You can see the real answer with curl:

```sh
curl -i -H "Authorization: Bearer $MODELS_MCP_KEY" https://models.example.com/mcp
```

Here, an answer of 405 means the address, hostname and key are fine, because the address only accepts `POST`.
