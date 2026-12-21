# Advocu MCP Server Guide (`advocu-mcp`)

`advocu-mcp` runs locally over `stdio` and exposes the Advocu Personal API to AI
assistants (Antigravity app and `agy` CLI, Claude Code, Claude Desktop, OpenAI
Codex CLI, Cursor, VS Code, and other MCP clients).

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

### Quick Comparison Matrix

| Client | `--client` | Config File / CLI | Local `stdio` Format |
| --- | --- | --- | --- |
| **Antigravity (app & `agy` CLI)** | `antigravity` | `~/.gemini/config/mcp_config.json` / `agy mcp add` | `mcpServers.advocu.command` |
| **Claude Code** | `claude-code` | `claude mcp add` | `claude mcp add advocu -- advocu-mcp` |
| **Claude Desktop** | `claude-desktop` | `claude_desktop_config.json` | `mcpServers.advocu.command` |
| **OpenAI Codex CLI** | `codex` | `~/.codex/config.toml` / `.codex/config.toml` / `codex mcp add` | `[mcp_servers.advocu]` `command` |
| **Cursor** | `cursor` | `~/.cursor/mcp.json` / `.cursor/mcp.json` | `mcpServers.advocu.command` |
| **VS Code** | `vscode` | `.vscode/mcp.json` | `servers.advocu` (`type: "stdio"`) |
| **Remote (Cloud Run)** | *(hosted)* | [docs/deploy-gcp.md](deploy-gcp.md) | `https://<service-url>/mcp` (claude.ai, Claude mobile, Claude Code) |

### Antigravity (app and `agy` CLI)

Both the Antigravity app and the `agy` CLI share `~/.gemini/config/mcp_config.json`.

Register via `agy` CLI:

```bash
agy mcp add advocu /full/path/to/advocu-mcp
```

Or open **Additional Options (`...`) → MCP Servers → Manage MCP Servers → View raw config**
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

### OpenAI Codex CLI

Register via CLI:

```bash
codex mcp add advocu -- /full/path/to/advocu-mcp
```

Or add to `~/.codex/config.toml` (or trusted project `.codex/config.toml`):

```toml
[mcp_servers.advocu]
command = "/full/path/to/advocu-mcp"
```

### Claude Code

```bash
claude mcp add advocu -- advocu-mcp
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

## 3. Running over Streamable HTTP (Single-Owner Google Sign-In)

By default `advocu-mcp` runs locally over `stdio`. It also supports stateless
**Streamable HTTP** (`POST /mcp`) protected by **Google sign-in** (OAuth 2.1
with PKCE S256 and a single-owner email allowlist), plus an unauthenticated
`GET /health` endpoint. Install the `server` extra to enable Google sign-in:

```bash
pip install "advocu[server] @ git+https://github.com/lukwam/advocu.git"
```

Each deployment is **single-owner**: the server calls Advocu using only its own
`ADVOCU_TOKEN` / `ADVOCU_COMMUNITY` environment variables (never reading
`~/.config/advocu/config.ini` and never accepting an Advocu token from a client
request) and admits only Google accounts listed in `ADVOCU_MCP_ALLOWED_EMAILS`.

```bash
# Single-owner remote HTTP server with Google sign-in (default --auth google)
ADVOCU_TOKEN="..." \
ADVOCU_MCP_BASE_URL="https://advocu-mcp.example.com" \
ADVOCU_MCP_GOOGLE_CLIENT_ID="..." \
ADVOCU_MCP_GOOGLE_CLIENT_SECRET="..." \
ADVOCU_MCP_SIGNING_KEY="$(openssl rand -hex 32)" \
ADVOCU_MCP_ALLOWED_EMAILS="you@example.com" \
advocu-mcp --transport streamable-http --host 0.0.0.0 --port 8080

# Local-only unauthenticated testing (refused unless --host is loopback)
ADVOCU_TOKEN="..." advocu-mcp --transport streamable-http --host 127.0.0.1 --port 8080 --auth none

# Verify health check
curl http://127.0.0.1:8080/health
```

### Configuration

- **Transport & bind:**
  - `--transport stdio|streamable-http` (`ADVOCU_MCP_TRANSPORT`, default `stdio`)
  - `--host` (`ADVOCU_MCP_HOST`, default `127.0.0.1`)
  - `--port` (`PORT` or `ADVOCU_MCP_PORT`, default `8080`)
  - `--auth google|none` (`ADVOCU_MCP_AUTH`, default `google`; `none` is refused off loopback)
- **Required for `--auth google`** (startup fails fast if any is missing or empty):
  - `ADVOCU_TOKEN` (Advocu Personal API token; optional `ADVOCU_COMMUNITY`, default `gde`)
  - `ADVOCU_MCP_BASE_URL` — public HTTPS URL (sets OAuth issuer, resource URL `/mcp`, Google callback `/oauth/google/callback`, and allowed `Host` for DNS-rebinding protection)
  - `ADVOCU_MCP_GOOGLE_CLIENT_ID` & `ADVOCU_MCP_GOOGLE_CLIENT_SECRET`
  - `ADVOCU_MCP_SIGNING_KEY` — HS256 signing key (at least 32 bytes)
  - `ADVOCU_MCP_ALLOWED_EMAILS` — comma-separated allowlist of verified Google emails (checked at sign-in, on every access token, and on every token refresh)
- **Optional:**
  - `ADVOCU_MCP_ALLOWED_SUBS` — comma-separated Google account IDs (ID token `sub` claims) pinned in addition to `ADVOCU_MCP_ALLOWED_EMAILS`. When unset, the server logs `google_sub=<id>` on approved sign-in so you can copy your account ID into this variable; once set, both email and `sub` must match on sign-in, access tokens, and refreshes (and `google_sub` is no longer logged).
  - `ADVOCU_MCP_MAX_SESSION_DAYS` — positive integer capping total stateless session lifetime across refreshes (default `90` days), after which the client must sign in with Google again.
  - `ADVOCU_MCP_ALLOWED_REDIRECT_URIS` — comma-separated exact HTTPS redirect URIs allowed during dynamic client registration (use this for shared relay hosts like the Gemini app's per-user `oauth-redirect.googleusercontent.com/r/...` callback; never allow the relay host as a prefix).
  - `ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES` — comma-separated extra HTTPS redirect prefixes (matched on path boundaries) allowed during dynamic client registration, in addition to the built-in callbacks (`claude.ai`, `claude.com`, `chatgpt.com/connector_platform_oauth_redirect`, `chatgpt.com/connector/oauth/*`, `antigravity.google/oauth-callback`, `antigravity.google.com/oauth/callback`, and loopback `http://localhost:*` / `http://127.0.0.1:*`).
    - **Why Claude, ChatGPT, and Antigravity callbacks are built in while Gemini's relay is not:** Claude's and ChatGPT's callbacks belong directly to the client and deliver the authorization code only to the connector of the user who initiated the flow, and Antigravity's callback displays the code only to the user who signed in (the per-client consent screen + Google sign-in allowlist is what stops anyone else from getting a code). By contrast, `oauth-redirect.googleusercontent.com` is a general Google OAuth relay that forwards to whichever project or connector the URL path names, so only the owner's exact per-user URL should ever be allowed.
  - Use `advocu mcp register-client --url <service-url> --redirect-uri <callback>` as a fallback if a client requires pasted OAuth `client_id` / `client_secret` credentials.

### Stateless Trade-Offs & Security

- **Per-client consent screen:** before redirecting to Google, `/authorize`
  renders a server-hosted consent page (`/oauth/consent`) showing the
  requesting client's name and callback host, protected by an `HttpOnly`
  `SameSite=Lax` CSRF cookie (`__Host-advocu_consent` on HTTPS) and
  anti-clickjacking headers (`Content-Security-Policy: frame-ancestors 'none'`,
  `X-Frame-Options: DENY`). This mitigates OAuth confused-deputy attacks when
  combining dynamic client registration with a single static Google OAuth
  client. Approving also sets a short-lived `HttpOnly` sign-in cookie
  (`__Host-advocu_signin` on HTTPS) whose hash is bound into the Google OAuth
  state, so an approved Google sign-in link only completes in the browser that
  approved it and cannot be forwarded to the owner to skip the consent screen.
- **Stateless JWTs:** client IDs, consent/OAuth state, authorization codes
  (5 min), access tokens (1 hour), and refresh tokens (30 days) are signed with
  `ADVOCU_MCP_SIGNING_KEY`. Refresh tokens carry the original sign-in timestamp
  (`auth_time`) so sessions cannot renew indefinitely beyond
  `ADVOCU_MCP_MAX_SESSION_DAYS` (default 90 days). Tokens cannot be individually
  revoked, but every access token and refresh re-checks
  `ADVOCU_MCP_ALLOWED_EMAILS` (and `ADVOCU_MCP_ALLOWED_SUBS` when set), so
  removing an account takes effect immediately; rotating
  `ADVOCU_MCP_SIGNING_KEY` immediately signs out every client and invalidates
  all dynamic client registrations. Auth logs record a 12-character keyed HMAC
  (`email_hash=`) rather than full email addresses; run
  `ADVOCU_MCP_SIGNING_KEY=... advocu mcp email-id you@example.com` locally to
  compute your own hash when checking Cloud Run logs.
- **In-process rate limiting:** the 30 req/min Advocu limiter runs in-process
  and is only accurate with a single instance (`--max-instances 1` in Cloud Run).
  See [docs/deploy-gcp.md](deploy-gcp.md) for the full Google Cloud Run
  deployment guide (Cloud Shell guided script, `Dockerfile`, Secret Manager
  setup, and Terraform example).

## 4. Capabilities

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

## 5. Companion Agent Skill (`skills/advocu/SKILL.md`)

`advocu-mcp` already sends concise always-on safety rules via MCP server
`instructions` and exposes `advocu://guide`. For richer progressive-disclosure
playbooks—activity classification, duplicate/dry-run logging, safe HTML PATCHes,
impact/renewal reporting, API quirks, and sanitized GitHub issue reporting on
`lukwam/advocu`—install the companion Agent Skill at
[skills/advocu/SKILL.md](../skills/advocu/SKILL.md).

Because skills load on demand (only their short name and description sit in
context until activated), the detailed SOPs stay out of unrelated conversations.

### Install or Link the Skill

From a local checkout of `lukwam/advocu` (replace `/path/to/advocu` with your
clone path, or copy the `skills/advocu` folder directly):

```bash
# Unified cross-agent path (Antigravity, Codex CLI, Cursor)
mkdir -p ~/.agents/skills
ln -s /path/to/advocu/skills/advocu ~/.agents/skills/advocu
```

Client-specific paths (user-global or project-local):

| Client | Global Skill Path | Project Skill Path |
| --- | --- | --- |
| **Antigravity (app & `agy` CLI)** | `~/.agents/skills/advocu` or `~/.gemini/config/skills/advocu` | `.agents/skills/advocu` |
| **Claude Code** | `~/.claude/skills/advocu` | `.claude/skills/advocu` |
| **OpenAI Codex CLI** | `~/.agents/skills/advocu` or `~/.codex/skills/advocu` | `.agents/skills/advocu` |
| **Cursor** | `~/.cursor/skills/advocu` or `~/.agents/skills/advocu` | `.cursor/skills/advocu` |

For Claude Code specifically (which reads `~/.claude/skills/`):

```bash
mkdir -p ~/.claude/skills
ln -s /path/to/advocu/skills/advocu ~/.claude/skills/advocu
```

> **Optional plugin bundle:** If you distribute customizations to a team or
> across machines, you can package `skills/advocu/SKILL.md` together with the
> `advocu-mcp` server definition inside a single Antigravity or Claude Code
> plugin so both the MCP tools and the playbooks enable as one unit.

## 6. Troubleshooting

- **Server fails to start / command not found:** GUI clients (Claude Desktop, Cursor) frequently launch with a minimal `PATH`. Use the full path printed by `advocu mcp config`.
- **Invalid or missing token:** Run `advocu auth status` in your terminal or ask the agent to call `account_status`.
- **Rate limit (HTTP 429):** Advocu enforces 30 requests/minute per IP. `advocu-mcp` shares a process-wide sliding-window limiter across tool calls and retries transient 429s; if exhausted, wait before sending more calls.
- **HTML downgrade error on PATCH:** Inspect `rich_text_fields` and raw HTML via `get_activity`, preserve HTML tags in your edit, or pass `allow_html_downgrade=true` intentionally.
