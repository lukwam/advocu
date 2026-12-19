# advocu

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
[![Test](https://github.com/lukwam/advocu/actions/workflows/test.yml/badge.svg)](https://github.com/lukwam/advocu/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/lukwam/advocu/blob/main/LICENSE)

An unofficial Python client, command-line tool (`advocu`), and MCP server
(`advocu-mcp`) for the [Advocu](https://advocu.com) Personal API (default
community: Google Developer Experts / `gde`).

> **Disclaimer:** This is an unofficial, independent project and is not
> affiliated with, endorsed by, or supported by Advocu.

Built in the same style as [nytimes-games](https://github.com/lukwam/nytimes-games)
and [atlantic-games](https://github.com/lukwam/atlantic-games): sync and
async clients sharing one generator-based operation layer, typed
[Pydantic](https://docs.pydantic.dev/) models for all 9 read types and 7
writable types, automatic sliding-window rate limiting (30 req/min/IP) and
retry/backoff on HTTP 429, optional `advocu` CLI with `gcloud`-style output
formats, and an optional `advocu-mcp` stdio MCP server for AI agents.

## Installation

Install directly from GitHub:

```bash
pip install "advocu @ git+https://github.com/lukwam/advocu.git"              # core library (sync + async)
pip install "advocu[cli] @ git+https://github.com/lukwam/advocu.git"         # adds the `advocu` CLI
pip install "advocu[mcp] @ git+https://github.com/lukwam/advocu.git"         # adds the `advocu-mcp` MCP server
pip install "advocu[cli,mcp] @ git+https://github.com/lukwam/advocu.git"     # both
```

Or install the CLI and MCP server as isolated tools with `uv`:

```bash
uv tool install "advocu[cli,mcp] @ git+https://github.com/lukwam/advocu.git"
```

Python 3.10 or newer is required.

## Authentication

Generate a Personal API token in Advocu under **Settings → Integrations → Personal API**.

- **Library:** pass `token="..."` to `AdvocuClient` / `AsyncAdvocuClient`
- **CLI & MCP:** run `advocu auth login` (saved with `0600` permissions in `~/.config/advocu/config.ini`) or set `ADVOCU_TOKEN`
- **Community slug:** defaults to `gde`; override via `community=...`, `--community` / `-c`, `ADVOCU_COMMUNITY`, or `advocu config set community <slug>`

## Library quick start

```python
from advocu import AdvocuClient, ContentCreationWrite

with AdvocuClient(token="...") as client:
    # Auto-paginated list of submitted activities
    activities = client.activities(from_date="2026-01-01")

    # Create a draft (appears in Advocu's web UI for review & submission)
    draft = client.create_draft(
        ContentCreationWrite(
            content_type="Articles",
            title="Typed Firestore models with firedantic",
            description="How to model Firestore documents safely in Python.",
            tags=["Firebase - Firestore", "Open Source"],
            metrics={"readers": 250},
            activity_date="2026-12-01",
            activity_url="https://medium.com/@example/post",
            private=False,
        )
    )
    print(draft.id)

    # Partially update an existing activity
    updated = client.update_activity(
        activities[0].activityId,
        ContentCreationWrite(metrics={"readers": 400}),
    )
```

The async client has the exact same methods, awaited:

```python
from advocu import AsyncAdvocuClient

async with AsyncAdvocuClient(token="...") as client:
    activities = await client.activities(activity_type="public-speaking")
```

### Supported endpoints & models

See [docs/openapi.yaml](docs/openapi.yaml) for an unofficial OpenAPI 3.1 specification of the supported endpoints and schemas.

| Operation | Endpoint | Client method |
|---|---|---|
| List one page | `GET /activities` | `activities_page(from_date, to_date, updated_after, page, size)` |
| List all pages | `GET /activities` | `activities(..., activity_type, tag, include_archived)` |
| Find by ID | `GET /activities` (scan) | `activity(activity_id)` |
| Partial update | `PATCH /activities/{activityId}` | `update_activity(activity_id, data, activity_type=None)` |
| Create draft | `POST /activity-drafts/{type}` | `create_draft(draft_or_type, data)` + 7 `create_*_draft()` helpers |
| Verify token | `GET /activities?size=1` | `verify_token()` |

- **9 read types:** `content-creation`, `github-repository` (read-only), `interaction-with-googlers`, `mentoring`, `product-feedback-given`, `public-speaking`, `stories`, `workshop`, `youtube-video` (read-only).
- **7 writable types (drafts & PATCH):** `content-creation`, `interaction-with-googlers`, `mentoring`, `product-feedback-given`, `public-speaking`, `stories`, `workshop`.
- **PATCH semantics:** `update_activity` modifies submitted records. Treat `tags` and `metrics` as replacing rather than merging (not yet verified against the live API; to add a tag safely, fetch the current tags first and send the full list). Sending a rich-text field (`description`, `additionalInfo`, `whyIsSignificant`, `productDescription`, `additionalLinks`) replaces the stored HTML; replacing HTML markup with plain text is refused unless `allow_html_downgrade=True` / `--allow-html-downgrade` is passed.
- **Tag vocabularies:** `TAGS_DRAFT` (86 values for drafts, including the two API strings with trailing spaces: `"Cloud - BigQuery "` and `"Cloud - Conversational Data Analytics "`, auto-normalized when you pass the trimmed form) and `TAGS_ALL` (331 values for reads/PATCH). Unknown tags warn by default and can be rejected with `strict_tags=True`.

## CLI (`advocu`)

```bash
# Authenticate and verify
advocu auth login
advocu auth status

# List, inspect, summarize and update activities
advocu activities list --from 2026-01-01
advocu activities list --type public-speaking -f json
advocu activities list -f "value(id,date,title)"
advocu activities get <activity-id>
advocu activities stats --from 2026-01-01
advocu activities update <activity-id> --type content-creation --readers 500 --dry-run

# Inspect schemas, search valid tags, and create drafts
advocu drafts schema public-speaking
advocu tags list --scope draft --search bigquery
advocu drafts create content-creation \
  --content-type Articles \
  --title "Typed Firestore models" \
  --date 2026-12-01 \
  --url "https://example.com/post" \
  --readers 250 \
  --tag "Firebase - Firestore" \
  --dry-run
```

Every command supports `--format` / `-f` with `table`, `json`, `yaml`, `csv`, or `value(FIELD,...)`, plus named profiles (`advocu config profiles`).

## MCP server (`advocu-mcp`)

Install with `pip install "advocu[mcp] @ git+https://github.com/lukwam/advocu.git"` and register in your MCP client:

```bash
claude mcp add advocu -- advocu-mcp
```

`advocu-mcp` runs locally over `stdio` and reads your token from `ADVOCU_TOKEN` or your active `advocu` CLI profile. Exposed tools:

| Tool | Read-only | Purpose |
|---|---|---|
| `account_status` | yes | Check token configuration, community slug, and verify auth |
| `list_activities` | yes | List/filter submitted activities |
| `get_activity` | yes | Fetch full details for one activity by ID |
| `activity_stats` | yes | Aggregate counts by type/year/tag and metric totals |
| `list_tags` | yes | Search valid `draft` (86) or `all` (331) tags |
| `activity_schema` | yes | Inspect allowed fields, enums, and conditional rules for a writable type |
| `create_activity_draft` | no | Validate (optional `dry_run=true`) and create a draft in Advocu (returns unknown-tag `warnings`) |
| `update_activity` | no (destructive) | Validate (optional `dry_run=true`) and PATCH an existing activity (guards against accidental HTML downgrade; assume `tags`/`metrics` replace rather than merge) |

## License

MIT
