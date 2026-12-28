# MCP Server Setup (`advocu-mcp`)

`advocu-mcp` (also invocable as `advocu mcp serve`) exposes the Advocu Personal
API over local `stdio` or hosted Streamable HTTP. `advocu` is listed in the
official MCP Registry as `io.github.lukwam/advocu`.

## 1. Install & Authenticate

### Persistent tool install (recommended)

```bash
uv tool install "advocu[cli,mcp]"
advocu auth login
```

Or with `pip`:

```bash
pip install "advocu[cli,mcp]"
advocu auth login
```

Running `advocu auth login` saves your Personal API token to
`~/.config/advocu/config.ini` with `0600` permissions so you do not need to put
a plaintext token in MCP client config files.

### Zero-install with `uvx`

Try `advocu-mcp` without installing it globally:

```bash
uvx --from "advocu[mcp]" advocu-mcp
```

The official MCP Registry entry (`io.github.lukwam/advocu`) invokes the
equivalent `advocu mcp serve` subcommand via `uvx` with the `cli` and `mcp`
extras.

Generate a ready-to-paste config snippet for any supported local client:

```bash
advocu mcp config --client <name>
advocu mcp config --client <name> --uvx
```

Add `--include-env` to include an `ADVOCU_TOKEN` placeholder (never prints your
saved token). If you prefer environment variables instead of `advocu auth login`,
set `ADVOCU_TOKEN` (and optionally `ADVOCU_COMMUNITY`, `ADVOCU_PROFILE`, or
`ADVOCU_BASE_URL`).

## 2. Client Comparison Matrix

| Client | `--client` | Local `stdio` | Remote HTTP (Cloud Run) | Guide |
| --- | --- | --- | --- | --- |
| **Antigravity (app & `agy` CLI)** | `antigravity` | `mcpServers.advocu.command` / `agy mcp add` | `serverUrl` (code-paste callback built in) | [Antigravity](antigravity.md) |
| **Claude Code** | `claude-code` | `claude mcp add advocu -- advocu-mcp` | `claude mcp add --transport http` | [Claude Code](claude-code.md) |
| **Claude Desktop / claude.ai** | `claude-desktop` | `claude_desktop_config.json` | Custom connector (`claude.ai` + mobile) | [Claude Desktop & claude.ai](claude-desktop.md) |
| **OpenAI Codex CLI / ChatGPT** | `codex` | `codex mcp add` / `config.toml` | Loopback / built-in ChatGPT callbacks | [Codex & ChatGPT](codex.md) |
| **Cursor** | `cursor` | `~/.cursor/mcp.json` | — | [Cursor](cursor.md) |
| **VS Code** | `vscode` | `.vscode/mcp.json` (`type: "stdio"`) | — | [VS Code](vscode.md) |
| **Google Gemini** | — | — | Exact per-user callback (`ADVOCU_MCP_ALLOWED_REDIRECT_URIS`) | [Google Gemini](gemini.md) |

See the [MCP Server Reference](../../reference/mcp.md) for the complete list of
tools, annotations, resources, and prompts.

## 3. Interactive UI (MCP Apps)

Hosts that implement the
[MCP Apps](https://github.com/modelcontextprotocol/ext-apps) extension
(`ui://` resources with MIME type `text/html;profile=mcp-app`) render three
interactive views automatically:

- **Draft & Update Review Card (`ui://advocu/draft-editor.html`):** Attached to
  `create_activity_draft` and `update_activity`. Renders schema-driven fields,
  GDE tag autocomplete, inline validation errors, unknown-tag / HTML-downgrade /
  PATCH-overwrite warnings, a live side-by-side diff for updates, and automatic
  duplicate checks for drafts. Clicking **Create Draft** or **Apply Update**
  calls `app_submit_draft` or `app_apply_update` directly over `stdio` or
  OAuth-protected Streamable HTTP, updates the conversation's model context via
  `updateModelContext` so the agent knows the write already succeeded and does
  not submit a duplicate, and offers an **Open in Advocu** link to review and
  submit the draft in the web portal.
- **Activity Stats & History Explorer (`ui://advocu/dashboard.html`):** Attached
  to `activity_stats` (and backed by `list_activities` and `get_activity`), with
  Antigravity `aux_pane` (**Advocu Explorer** in the side pane `+` menu) and
  `global` (**Advocu** in the left sidebar) entrypoints. Displays headline reach
  metrics and clickable breakdowns by activity type, year, and tag alongside a
  searchable, sortable activity table and detail inspector. On conversation
  surfaces, selecting an activity lets you attach it to your next chat turn via
  `updateModelContext` (to update the activity or reuse it as a draft template).
- **Batch Draft Triage Queue (`ui://advocu/batch-triage.html`):** Attached to
  `prepare_batch_drafts` (paired with the `batch_draft_activities` prompt).
  Validates up to 25 candidate drafts and checks for submitted duplicates in a
  single pass, rendering a checklist with duplicate badges (unchecked by default
  so duplicates require explicit opt-in), inline schema-driven field editing and
  re-validation, and rate-limit-aware sequential submission progress via
  `app_submit_draft` with cancel/retry controls and `updateModelContext` sync.
- **Graceful fallback:** CLI and non-UI hosts receive the same structured JSON
  and text results unchanged.
- **Local UI development:** Rebuild the single-file bundles with
  `npm --prefix ui run build`, or point `ADVOCU_MCP_DRAFT_EDITOR_HTML`,
  `ADVOCU_MCP_DASHBOARD_HTML`, or `ADVOCU_MCP_BATCH_TRIAGE_HTML` at local HTML
  files to iterate without rebuilding the Python package.

## 4. Companion Agent Skill (`skills/advocu/SKILL.md`)

`advocu-mcp` sends concise always-on safety rules via MCP server `instructions`
and exposes `advocu://guide`. For richer progressive-disclosure playbooks—activity
classification, duplicate/dry-run logging, safe HTML `PATCH`es, impact/renewal
reporting, API quirks, and sanitized GitHub issue reporting—install the companion
Agent Skill at
[skills/advocu/SKILL.md](https://github.com/lukwam/advocu/blob/main/skills/advocu/SKILL.md).

From a local checkout of `lukwam/advocu`:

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
| **Cursor** | `~/.cursor/skills/advocu` or `~/.agents/skills/advocu` | `.agents/skills/advocu` |

For Claude Code specifically:

```bash
mkdir -p ~/.claude/skills
ln -s /path/to/advocu/skills/advocu ~/.claude/skills/advocu
```

## 5. Troubleshooting

- **Server fails to start / command not found:** GUI clients (Claude Desktop,
  Cursor) often launch with a minimal `PATH`. Use the full path printed by
  `advocu mcp config --client <name>`.
- **Invalid or missing token:** Run `advocu auth status` in your terminal or ask
  the agent to call `account_status`.
- **Rate limit (HTTP 429):** Advocu enforces 30 requests/minute per IP.
  `advocu-mcp` shares a process-wide sliding-window limiter across tool calls
  and retries transient 429s; if exhausted, wait a minute before sending more
  calls.
- **HTML downgrade error on PATCH:** Inspect `rich_text_fields` and raw HTML via
  `get_activity`, preserve HTML tags in your edit, or pass
  `allow_html_downgrade=true` intentionally. See
  [PATCH Safety](../../explanation/patch-safety.md).
