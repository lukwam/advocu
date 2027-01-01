# advocu

[![Test](https://github.com/lukwam/advocu/actions/workflows/test.yml/badge.svg)](https://github.com/lukwam/advocu/actions/workflows/test.yml)
[![Docs](https://github.com/lukwam/advocu/actions/workflows/docs.yml/badge.svg)](https://lukwam.github.io/advocu/)
[![PyPI](https://img.shields.io/pypi/v/advocu)](https://pypi.org/project/advocu/)
[![Python](https://img.shields.io/pypi/pyversions/advocu)](https://pypi.org/project/advocu/)
[![Typed](https://img.shields.io/badge/typing-typed-brightgreen)](https://typing.python.org/en/latest/spec/distributing.html)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/lukwam/advocu/blob/main/LICENSE)

An unofficial Python client, command-line tool (`advocu`), and MCP server
(`advocu-mcp`) with interactive MCP Apps for the [Advocu](https://advocu.com)
Personal API (default community: Google Developer Experts / `gde`).

Documentation: <https://lukwam.github.io/advocu/>

> **Disclaimer:** This is an unofficial, independent project and is not
> affiliated with, endorsed by, or supported by Advocu.

<!-- mcp-name: io.github.lukwam/advocu -->

Community contributions are easy to do and easy to forget to log. `advocu`
wraps the Advocu Personal API in a typed sync/async Python library, a scriptable
CLI, and a local `stdio` or hosted Streamable HTTP MCP server so you can inspect
your submitted activities, summarize your impact, and draft new activities from
your notes, links, or AI assistant—then review and submit them in the Advocu
portal.

Features: sync and async clients sharing one generator-based operation layer, typed
[Pydantic](https://docs.pydantic.dev/) models for all 9 read types and 7
writable types, automatic sliding-window rate limiting (30 req/min/IP) and
retry/backoff on HTTP 429, optional `advocu` CLI with `gcloud`-style output
formats, an optional `advocu-mcp` server (`stdio` and OAuth 2.1 Streamable HTTP
via [`altissimo-mcp-auth`](https://github.com/altissimo-hq/mcp-auth-python)),
and three interactive [MCP Apps](https://lukwam.github.io/advocu/how-to/mcp/#3-interactive-ui-mcp-apps)
views that degrade cleanly to structured text/JSON in terminal and non-UI clients.

## Installation

Install from PyPI:

```bash
pip install advocu                  # core library (sync + async)
pip install "advocu[cli]"           # adds the `advocu` CLI
pip install "advocu[mcp]"           # adds the `advocu-mcp` MCP server (stdio)
pip install "advocu[server]"        # adds Streamable HTTP + Google sign-in
pip install "advocu[cli,mcp]"       # CLI + stdio MCP server
```

Or install the CLI and MCP server as isolated tools with `uv` (or run zero-install with `uvx`):

```bash
uv tool install "advocu[cli,mcp]"
# Or run the MCP server zero-install:
uvx --from "advocu[mcp]" advocu-mcp
```

To install the unreleased `main` branch from GitHub instead, run `pip install "advocu @ git+https://github.com/lukwam/advocu.git"`.

Python 3.11 or newer is required. See [compatibility and versioning](https://lukwam.github.io/advocu/explanation/compatibility/) for the Python support policy and public API scope.

## Authentication & Security

Generate a Personal API token in Advocu under **Settings → Integrations → Personal API**.

- **Library:** pass `token="..."` to `AdvocuClient` / `AsyncAdvocuClient`
- **CLI & MCP:** run `advocu auth login` (saved atomically with `0600` permissions in `~/.config/advocu/config.ini`) or set `ADVOCU_TOKEN`
- **Community slug:** defaults to `gde`; override via `community=...`, `--community` / `-c`, `ADVOCU_COMMUNITY`, or `advocu config set community <slug>`
- **Base URL override:** optional `base_url=...` or `ADVOCU_BASE_URL` / `ADVOCU_API_URL` for proxies or mock servers

**Security & privacy:** Tokens are never logged or returned by `account_status`, are scrubbed from error messages, and are only sent in the `Authorization: Bearer` header to your configured Advocu API base URL (`https://api.advocu.com/personal-api/v1/{community}` by default). For local CLI/MCP usage your token stays on your machine; for hosted Cloud Run deployments it lives in your own Google Cloud Secret Manager and never reaches browser MCP Apps views.

## Library quick start

```python
from advocu import AdvocuClient, ContentCreationWrite

with AdvocuClient(token="...") as client:
    # Auto-paginated list of submitted content-creation activities
    articles = client.activities(activity_type="content-creation", from_date="2026-01-01")

    # Validate a draft locally before sending, then create an unsubmitted draft
    draft_input = ContentCreationWrite(
        content_type="Articles",
        title="Typed Firestore models with firedantic",
        description="How to model Firestore documents safely in Python.",
        tags=["Firebase - Firestore", "Open Source"],
        metrics={"readers": 250},
        activity_date="2026-12-01",
        activity_url="https://medium.com/@example/post",
        private=False,
    )
    prepared = client.prepare_draft(draft_input)
    print(prepared.payload)
    # draft = client.create_draft(draft_input)

    # Preview a partial update on a known content-creation activity before applying
    if articles:
        patch = client.prepare_update(
            articles[0].activityId,
            ContentCreationWrite(metrics={"readers": 400}),
        )
        print(patch.payload)
        # updated = client.update_activity(articles[0].activityId, ContentCreationWrite(metrics={"readers": 400}))
```

The async client mirrors the same API (with `async` I/O methods, synchronous `prepare_draft()`, and `aclose()` / `async with`):

```python
from advocu import AsyncAdvocuClient

async with AsyncAdvocuClient(token="...") as client:
    activities = await client.activities(activity_type="public-speaking")
```

### Supported endpoints & models

See the [API reference](https://lukwam.github.io/advocu/reference/openapi/) for an unofficial OpenAPI 3.1 specification of the supported endpoints and schemas ([`docs/openapi.yaml`](https://github.com/lukwam/advocu/blob/main/docs/openapi.yaml)).

| Operation | Endpoint | Client method |
| --- | --- | --- |
| List one page | `GET /activities` | `activities_page(from_date, to_date, updated_after, page, size)` |
| List all pages | `GET /activities` | `activities(..., activity_type, tag, query, include_archived)` |
| Find by ID | `GET /activities` (scan) | `activity(activity_id)` |
| Duplicate check | local (over submitted) | `find_possible_duplicates(activities, title=..., activity_url=..., activity_date=...)` |
| Validate draft | local | `prepare_draft(draft_or_type, data)` |
| Validate PATCH | `GET /activities` (when needed) | `prepare_update(activity_id, data, activity_type=None)` |
| Partial update | `PATCH /activities/{activityId}` | `update_activity(activity_id, data, activity_type=None)` |
| Create draft | `POST /activity-drafts/{type}` | `create_draft(draft_or_type, data)` + 7 `create_*_draft()` helpers |
| Verify token | `GET /activities?size=1` | `verify_token()` |

- **9 read types:** `content-creation`, `github-repository` (read-only), `interaction-with-googlers`, `mentoring`, `product-feedback-given`, `public-speaking`, `stories`, `workshop`, `youtube-video` (read-only).
- **7 writable types (drafts & PATCH):** `content-creation`, `interaction-with-googlers`, `mentoring`, `product-feedback-given`, `public-speaking`, `stories`, `workshop`.
- **PATCH semantics:** `update_activity` modifies submitted records. Treat `tags` and `metrics` as replacing rather than merging (not yet verified against the live API; to add a tag safely, fetch the current tags first and send the full list). Sending a rich-text field (`description`, `additionalInfo`, `whyIsSignificant`, `productDescription`, `additionalLinks`) replaces the stored HTML; replacing HTML markup with plain text is refused unless `allow_html_downgrade=True` / `--allow-html-downgrade` is passed.
- **Tag vocabularies (GDE) & non-GDE communities:** `TAGS_DRAFT` (86 values for drafts, including the two API strings with trailing spaces: `"Cloud - BigQuery "` and `"Cloud - Conversational Data Analytics "`, auto-normalized when you pass the trimmed form) and `TAGS_ALL` (331 values for reads/PATCH). Unknown tags warn by default and can be rejected with `strict_tags=True`. When `community != "gde"` (e.g., Docker Captains), custom activity type slugs (such as `resources` or `amplification`) are passed through as raw dicts with an `"unvalidated"` warning instead of being rejected by GDE-only schemas.

## CLI (`advocu`)

```bash
# Authenticate and verify
advocu auth login
advocu auth status

# List, inspect, summarize and update activities
advocu activities list --from 2026-01-01
advocu activities list --type public-speaking --search "Cloud Run" -f json
advocu activities list -f "value(id,date,title)"
advocu activities get <activity-id>
advocu activities stats --from 2026-01-01
advocu activities update <activity-id> --type content-creation --readers 500 --dry-run

# Inspect schemas, enums, search valid tags, and create drafts
advocu drafts schema public-speaking
advocu enums list
advocu tags list --scope draft --search bigquery
advocu drafts create content-creation \
  --content-type Articles \
  --title "Typed Firestore models" \
  --date 2026-12-01 \
  --url "https://example.com/post" \
  --readers 250 \
  --tag "Firebase - Firestore" \
  --check-duplicates \
  --dry-run

# Print ready-to-paste MCP config snippets for your AI client
advocu mcp config --client codex
advocu mcp config --client antigravity --uvx
```

Data and inspection commands support `--format` / `-f` with `table`, `json`, `yaml`, `csv`, or `value(FIELD,...)`, plus named profiles (`advocu config profiles`).

## MCP server (`advocu-mcp`)

`advocu` is listed in the official MCP Registry as `io.github.lukwam/advocu`.

Install with `uv tool install "advocu[cli,mcp]"` (or `pip install "advocu[cli,mcp]"`) and register in your MCP client. Run `advocu auth login` once so you don't need to store a plaintext token in MCP JSON config files (if you install only `advocu[mcp]`, set `ADVOCU_TOKEN` in the server's `env`).

Generate ready-to-paste configs with `advocu mcp config --client <client>` (`claude-desktop`, `claude-code`, `codex`, `cursor`, `vscode`, `antigravity`; add `--uvx` for zero-install), or configure directly:

```bash
# Claude Code
claude mcp add advocu -- advocu-mcp

# OpenAI Codex CLI
codex mcp add advocu -- advocu-mcp

# Antigravity CLI (`agy`)
agy mcp add advocu advocu-mcp
```

```json
{
  "mcpServers": {
    "advocu": {
      "command": "advocu-mcp"
    }
  }
}
```

See the [MCP setup guides](https://lukwam.github.io/advocu/how-to/mcp/) for per-client instructions (Antigravity app and `agy` CLI, OpenAI Codex CLI, Claude Code, Claude Desktop, Cursor, VS Code, and Google Gemini), [Streamable HTTP configuration](https://lukwam.github.io/advocu/how-to/streamable-http/) with single-owner Google sign-in (`advocu[server]`, `--transport streamable-http`, `GET /health`), and the [MCP server reference](https://lukwam.github.io/advocu/reference/mcp/). To host your own remote instance on Google Cloud Run, see the [Google Cloud Run deployment guide](https://lukwam.github.io/advocu/how-to/deploy-gcp/).

### Interactive UI (MCP Apps)

Hosts that support [MCP Apps](https://github.com/modelcontextprotocol/ext-apps)
(`ui://` resources with MIME type `text/html;profile=mcp-app`)—such as
**Antigravity**, **Claude (`claude.ai` / Desktop)**, and **ChatGPT**—render
three self-contained views automatically while keeping `ADVOCU_TOKEN` strictly
server-side:

- **Draft & Update Review Card (`ui://advocu/draft-editor.html`):** Attached to
  `create_activity_draft` and `update_activity` for schema-driven field editing,
  GDE tag autocomplete, duplicate checks, PATCH field diffs, and explicit
  confirmation via app-only submit tools.
- **Activity Stats & History Explorer (`ui://advocu/dashboard.html`):** Attached
  to `activity_stats` (plus Antigravity `aux_pane` and left-sidebar `global`
  entrypoints) with date-range filtering, clickable type/year/tag breakdowns,
  summed reach metrics, sortable activity history, and conversation context
  attachment (`updateModelContext`).
- **Batch Draft Triage Queue (`ui://advocu/batch-triage.html`):** Attached to
  `prepare_batch_drafts` to review up to 25 candidate drafts at once with
  duplicate badges, inline editing/re-validation, and rate-limit-aware
  sequential submission progress.

CLI and non-UI hosts (such as `agy`, Claude Code, Codex CLI, and Gemini)
receive the full structured JSON and text results unchanged.

### MCP tools, resources & prompts

| Tool | Read-only | Purpose |
| --- | --- | --- |
| `account_status` | yes | Check token configuration, community slug, and verify auth |
| `list_activities` | yes | List/filter/keyword-search activities with pagination metadata (`truncated`, `next_page`, partial-failure recovery) |
| `find_duplicate_activities` | yes | Check submitted activities for matching URL/title/date before drafting (cannot read unsubmitted drafts) |
| `get_activity` | yes | Fetch full details (raw HTML + `*_plain_text` + `rich_text_fields`) |
| `activity_stats` | yes | Aggregate counts by type/year/tag and metric totals (opens the Activity Explorer UI) |
| `list_tags` | yes | Search valid `draft` (86) or `all` (331) GDE tags |
| `activity_schema` | yes | Inspect allowed fields, enums, and conditional rules for a writable type |
| `prepare_batch_drafts` | yes | Validate up to 25 candidate drafts and check duplicates in one pass (opens the Batch Draft Triage Queue UI) |
| `create_activity_draft` | no | Validate (optional `dry_run=true`) and create a draft in Advocu (returns `warnings`) |
| `update_activity` | no (destructive) | Validate (optional `dry_run=true`) and PATCH an existing activity (HTML-downgrade guard + `warnings`) |

- **Resources:** `advocu://guide`, `advocu://enums`, `advocu://tags/draft`, `advocu://tags/all`, `advocu://schemas/{activity_type}`, `advocu://activities/recent`, `advocu://activities/{activity_id}`, plus MCP Apps UI resources `ui://advocu/draft-editor.html`, `ui://advocu/dashboard.html`, and `ui://advocu/batch-triage.html`
- **Prompts:** `log_activity`, `batch_draft_activities`, `update_activity_guided`, `quarterly_summary`
- **Companion Agent Skill:** [skills/advocu/SKILL.md](https://github.com/lukwam/advocu/blob/main/skills/advocu/SKILL.md) provides progressive-disclosure playbooks for logging, impact summaries, API quirks, and sanitized issue reporting across Antigravity, Claude Code, Codex CLI, and Cursor (see the [MCP setup guide](https://lukwam.github.io/advocu/how-to/mcp/#4-companion-agent-skill-skillsadvocuskillmd)).

### Example prompts

- *"Summarize my 2026 Advocu activities by type and total reach."*
- *"I gave a 45-minute DevFest talk in Stockholm yesterday to 120 people on Cloud Run. Preview a public-speaking draft with `dry_run=true` first—don't guess any fields I didn't mention."*
- *"Turn these conference notes into a batch of Advocu candidate drafts with `prepare_batch_drafts` so I can triage and submit them."*
- *"Find my article about Firestore and update its reader count to 850 (dry run first)."*

## Troubleshooting

- **`advocu-mcp` not found in Claude Desktop / Cursor:** GUI apps often don't inherit your shell `PATH`. Pass the full binary path (e.g. from `which advocu-mcp` or `advocu mcp config`).
- **`401 Unauthorized`:** Run `advocu auth status` (or call `account_status`) and re-run `advocu auth login` if you regenerated your token in Advocu.
- **`429 Rate Limit`:** Advocu limits Personal API calls to 30 requests/minute per IP. `advocu` throttles requests automatically and backs off on 429; wait a minute before retrying if exhausted.
- **Refused HTML downgrade on `update_activity`:** Call `get_activity` to inspect the stored HTML in `rich_text_fields`, preserve the HTML markup, or pass `allow_html_downgrade=true` / `--allow-html-downgrade` if replacing with plain text is intentional.

## Related projects and thanks

`advocu` isn't the first tool for the Advocu Personal API. Community members
built these first, and several of their ideas shaped this one. Thank you for
sharing your work openly.

- [jochenkirstaetter/advocu-csharp](https://github.com/jochenkirstaetter/advocu-csharp)
  by Jochen Kirstätter: a .NET client, CLI and MCP server. Its keyword search,
  duplicate checks, enum discovery and guided prompts influenced `advocu`'s.
- [ahirtonlopes/advocu-gde](https://github.com/ahirtonlopes/advocu-gde)
  by Ahirton Lopes: a Python CLI for GDEs. Its documented API quirks and its
  technique of probing the draft schema without creating a draft inspired
  `scripts/check_api_drift.py`.
- [Spikeysanju/advocu-mcp](https://github.com/Spikeysanju/advocu-mcp)
  by Sanju Sivalingam: a remote MCP server on Cloudflare Workers. Its safety
  conventions, such as never taking tokens as tool arguments and never letting
  a model invent metrics, are reflected in `advocu-mcp`.
- MCP servers for Docker Captains by Gerardo Lopez
  ([falconcr/advocu-mcp-server](https://github.com/falconcr/advocu-mcp-server)),
  Sarthak Shrivastava
  ([sarthaksavvy/advocu-docker-mcp](https://github.com/sarthaksavvy/advocu-docker-mcp)),
  Oleg Šelajev
  ([shelajev/mcp-advocu](https://github.com/shelajev/mcp-advocu)) and
  [InspectorGadget/advocugo-mcp](https://github.com/InspectorGadget/advocugo-mcp)
  showed how other communities use the API, which led to `advocu`'s support for
  communities other than GDE.

Other community tools worth a look:
[carlosazaustre/advocu-mcp-server](https://github.com/carlosazaustre/advocu-mcp-server),
an MCP server by Carlos Azaustre;
[ahmadawais/gde-contributions](https://github.com/ahmadawais/gde-contributions),
a TypeScript CLI for logging GDE contributions by Ahmad Awais; and
[julissarparco/chrome-extension-download-advocu-data](https://github.com/julissarparco/chrome-extension-download-advocu-data),
a Chrome extension for exporting your Advocu activity data by Julissa R. Parco.

## License

MIT
