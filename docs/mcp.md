# Advocu MCP Server Guide (`advocu-mcp`)

`advocu-mcp` runs locally over `stdio` and exposes the Advocu Personal API to AI
assistants (Antigravity, Gemini CLI, Claude Code, Claude Desktop, OpenAI Codex
CLI, Cursor, VS Code, and other MCP clients).

## 1. Install & Authenticate

### Option A: Persistent tool install (recommended)

```bash
uv tool install "advocu[cli,mcp] @ git+https://github.com/lukwam/advocu.git"
advocu auth login
```

Or with `pip`:

```bash
pip install "advocu[cli,mcp] @ git+https://github.com/lukwam/advocu.git"
advocu auth login
```

Running `advocu auth login` saves your Personal API token to
`~/.config/advocu/config.ini` with `0600` permissions so you do not need to put
a plaintext token in your MCP client config files.

### Option B: Zero-install with `uvx`

Try `advocu-mcp` without installing it globally:

```bash
uvx --from "advocu[mcp] @ git+https://github.com/lukwam/advocu.git" advocu-mcp
```

Generate a `uvx`-based config snippet for any supported client with:

```bash
advocu mcp config --client <name> --uvx
```

If you prefer environment variables instead of `advocu auth login`, set
`ADVOCU_TOKEN` (and optionally `ADVOCU_COMMUNITY`, `ADVOCU_PROFILE`, or
`ADVOCU_BASE_URL`).

## 2. Client Configuration

Run `advocu mcp config --client <name>` to print a ready-to-paste snippet with
your detected `advocu-mcp` path:

- Add `--include-env` to include an `ADVOCU_TOKEN` placeholder (never prints your saved token).
- Add `--uvx` to emit a zero-install `uvx` stdio command.
- Add `--url https://.../mcp` to emit a remote **Streamable HTTP** client config (remote HTTP server hosting & Cloud Run deployment are tracked in [#3](https://github.com/lukwam/advocu/issues/3) and [#5](https://github.com/lukwam/advocu/issues/5)).

### Quick Comparison Matrix

| Client | `--client` | Config File / CLI | Local `stdio` | Remote Streamable HTTP (`--url`) |
|---|---|---|---|---|
| **Antigravity (`agy`)** | `antigravity` | `~/.gemini/config/mcp_config.json` | `mcpServers.advocu.command` | `mcpServers.advocu.url` *(legacy SSE unsupported)* |
| **Gemini CLI** | `gemini` | `~/.gemini/settings.json` / `.gemini/settings.json` / `gemini mcp add` | `mcpServers.advocu.command` | `mcpServers.advocu.httpUrl` + `headers` |
| **Claude Code** | `claude-code` | `claude mcp add` | `claude mcp add advocu -- advocu-mcp` | `claude mcp add --transport http advocu <url>` |
| **Claude Desktop** | `claude-desktop` | `claude_desktop_config.json` | `mcpServers.advocu.command` | `mcp-remote` bridge or Settings → Connectors |
| **OpenAI Codex CLI** | `codex` | `~/.codex/config.toml` / `.codex/config.toml` / `codex mcp add` | `[mcp_servers.advocu]` `command` | `url` + `bearer_token_env_var = "ADVOCU_TOKEN"` |
| **Cursor** | `cursor` | `~/.cursor/mcp.json` / `.cursor/mcp.json` | `mcpServers.advocu.command` | `mcpServers.advocu.url` + `headers` |
| **VS Code** | `vscode` | `.vscode/mcp.json` | `servers.advocu` (`type: "stdio"`) | `servers.advocu` (`type: "http"`, `url`) |

### Antigravity (`agy`)
Open **Additional Options (`...`) → MCP Servers → Manage MCP Servers → View raw config**
(`~/.gemini/config/mcp_config.json`) and add:

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

For a remote Streamable HTTP endpoint (Antigravity does not support legacy HTTP+SSE; point `url` at `/mcp`):

```json
{
  "mcpServers": {
    "advocu": {
      "url": "https://your-service.run.app/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_ADVOCU_TOKEN"
      }
    }
  }
}
```

### Gemini CLI
Register via CLI:

```bash
# Local stdio
gemini mcp add advocu /full/path/to/advocu-mcp

# Remote Streamable HTTP
gemini mcp add --transport http advocu https://your-service.run.app/mcp -H 'Authorization: Bearer YOUR_ADVOCU_TOKEN'
```

Or add to `~/.gemini/settings.json` (or project `.gemini/settings.json`):

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

For remote Streamable HTTP in `settings.json`, Gemini CLI uses `httpUrl` (not `url`):

```json
{
  "mcpServers": {
    "advocu": {
      "httpUrl": "https://your-service.run.app/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_ADVOCU_TOKEN"
      }
    }
  }
}
```

### OpenAI Codex CLI
Register via CLI:

```bash
# Local stdio
codex mcp add advocu -- /full/path/to/advocu-mcp

# Remote Streamable HTTP (reads token from ADVOCU_TOKEN env var at runtime)
codex mcp add advocu --url https://your-service.run.app/mcp --bearer-token-env-var ADVOCU_TOKEN
```

Or add to `~/.codex/config.toml` (or trusted project `.codex/config.toml`):

```toml
[mcp_servers.advocu]
command = "/full/path/to/advocu-mcp"
```

For remote Streamable HTTP in `config.toml`:

```toml
[mcp_servers.advocu]
url = "https://your-service.run.app/mcp"
bearer_token_env_var = "ADVOCU_TOKEN"
```

### Claude Code
```bash
# Local stdio
claude mcp add advocu -- advocu-mcp

# Remote Streamable HTTP
claude mcp add --transport http advocu https://your-service.run.app/mcp -H 'Authorization: Bearer YOUR_ADVOCU_TOKEN'
```

### Claude Desktop
Edit your `claude_desktop_config.json`, then fully quit and reopen Claude Desktop:
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Linux:** `~/.config/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

### Cursor
Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

For remote Streamable HTTP, use `"url": "https://your-service.run.app/mcp"` with optional `"headers"`.

### VS Code
Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "advocu": {
      "type": "stdio",
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

For remote Streamable HTTP, set `"type": "http"` and `"url": "https://your-service.run.app/mcp"` with optional `"headers"`.

## 3. Capabilities

### Tools
- `account_status(verify=True)` — verifies token/community configuration without ever returning the token.
- `list_activities(...)` — returns `{activities, count, pages_fetched, truncated, next_page}` (plus `error` if a later page failed after fetching earlier pages, allowing resumption via `page=next_page`); supports `query` keyword search and custom activity types for non-GDE communities.
- `find_duplicate_activities(title=None, activity_url=None, activity_date=None, ...)` — checks already-submitted activities for matching normalized URLs, similar titles, or same date + type before creating a draft (unsubmitted drafts cannot be read via the API).
- `get_activity(activity_id, ...)` — returns full details including raw HTML rich-text fields, `*_plain_text` twins, and `rich_text_fields`.
- `activity_stats(...)` — counts by type/year/tag and summed reach metrics.
- `list_tags(scope="draft"|"all", query=None)` — searches the 86 GDE draft tags or 331 read/patch tags.
- `activity_schema(activity_type)` — full JSON schema, enums, and conditional rules for any of the 7 writable types.
- `create_activity_draft(activity_type, data, strict_tags=False, dry_run=False)` — drops blank strings automatically, normalizes trailing-space GDE draft tags, validates locally (or passes raw dicts through with an `"unvalidated"` warning for non-GDE communities), returns `warnings`, and creates a draft (never submits).
- `update_activity(activity_id, data, activity_type=None, strict_tags=False, allow_html_downgrade=False, dry_run=False)` — marked `destructive_hint=True`; validates type match, refuses read-only types (`github-repository`, `youtube-video`), guards against overwriting stored HTML with plain text, and returns `warnings`.

### Resources
- `advocu://guide` — workflow, field reference, and safety rules
- `advocu://enums` — all GDE activity types and field enumerations built from local models (no API calls; explicitly GDE-specific)
- `advocu://tags/draft` — exact 86 GDE draft tags (JSON)
- `advocu://tags/all` — all 331 GDE read/patch tags (JSON)
- `advocu://schemas/{activity_type}` — JSON schema for a writable activity type
- `advocu://activities/recent` — newest submitted activities (up to 20, newest first) from a rate-limit-safe bounded scan (last 90 days, max 3 pages; if empty, widens `from` to 1 year, 3 years, then all-time within a 4-request cap)
- `advocu://activities/{activity_id}` — full detail for one submitted activity by ID (raw HTML + `*_plain_text` + `rich_text_fields`)

### Prompts
- `log_activity(activity_type="", notes="")` — guided no-fabrication draft creation flow (checks duplicates, dry-runs, requires explicit confirmation)
- `batch_draft_activities(notes="")` — extract multiple activities from notes, check for duplicates, dry-run every candidate, and create only after explicit user confirmation
- `update_activity_guided(query="", changes="")` — locate an activity, verify writability and HTML/tag safety, show a current-vs-proposed diff and dry-run, and apply only after explicit user confirmation
- `quarterly_summary(from_date="", to_date="")` — executive GDE activity recap

## 4. Troubleshooting

- **Server fails to start / command not found:** GUI clients (Claude Desktop, Cursor) frequently launch with a minimal `PATH`. Use the full path printed by `advocu mcp config`.
- **Invalid or missing token:** Run `advocu auth status` in your terminal or ask the agent to call `account_status`.
- **Rate limit (HTTP 429):** Advocu enforces 30 requests/minute per IP. `advocu-mcp` shares a process-wide sliding-window limiter across tool calls and retries transient 429s; if exhausted, wait before sending more calls.
- **HTML downgrade error on PATCH:** Inspect `rich_text_fields` and raw HTML via `get_activity`, preserve HTML tags in your edit, or pass `allow_html_downgrade=true` intentionally.
