# Getting Started

This tutorial walks through installing `advocu`, saving your Personal API token,
reading activities with the CLI and Python library, and previewing a validated
activity draft without sending it.

## 1. Install `advocu`

Install the CLI and MCP server extras together (Python 3.11+):

```bash
uv tool install "advocu[cli,mcp]"
```

Or with `pip`:

```bash
pip install "advocu[cli,mcp]"
```

## 2. Save Your Personal API Token

Generate a Personal API token in Advocu (**Settings → Integrations → Personal
API**), then store it in `~/.config/advocu/config.ini` (written atomically with
`0600` permissions):

```bash
advocu auth login
advocu auth status
```

You can also pass `ADVOCU_TOKEN` as an environment variable (the library never
reads `ADVOCU_TOKEN` implicitly—pass `token=...` explicitly in Python).

## 3. Inspect Activities from the CLI

```bash
# List submitted activities (default table output)
advocu activities list --type content-creation --from 2026-01-01

# Summarize counts and reach metrics
advocu activities stats

# Preview a validated draft payload without posting to Advocu
advocu drafts create content-creation \
  --title "Building a typed Python client" \
  --content-type Articles \
  --activity-date 2026-05-01 \
  --dry-run
```

## 4. Query Activities from Python (Sync)

`AdvocuClient` returns typed Pydantic models for every GDE activity type:

```python
from advocu import AdvocuClient

with AdvocuClient(token="your-token") as client:
    activities = client.activities(activity_type="content-creation")
    assert len(activities) == 1
    assert activities[0].title == "Typed Advocu Client"
    assert activities[0].primary_metric == ("readers", 1200)
```

## 5. Summarize Activity Stats in Python

```python
from advocu import AdvocuClient
from advocu import summarize_activities

with AdvocuClient(token="your-token") as client:
    activities = client.activities()
    summary = summarize_activities(activities)
    assert summary.total == 1
    assert summary.metrics["readers"] == 1200
```

## 6. Validate a Draft Locally Before Posting

Use `prepare_draft()` to check field constraints, enums, and GDE draft tags
without making any network request. Drafts created with `create_draft()` are
saved as unsubmitted drafts in Advocu—you still review and submit them in the
Advocu web portal.

```python
from advocu import AdvocuClient
from advocu import ContentCreationWrite
from advocu import ReadersMetricsWrite

client = AdvocuClient(token="your-token")
prepared = client.prepare_draft(
    "content-creation",
    ContentCreationWrite(
        title="Shipping Python packages with uv",
        content_type="Articles",
        activity_date="2026-05-01",
        tags=["Cloud - BigQuery"],
        metrics=ReadersMetricsWrite(readers=500),
    ),
)
assert prepared.payload["contentType"] == "Articles"
assert prepared.payload["tags"] == ["Cloud - BigQuery "]
```

## 7. Async Usage

`AsyncAdvocuClient` exposes the same operations as `async def` methods (while
`prepare_draft()` stays synchronous and cleanup uses `aclose()` / `async with`):

```python
import asyncio

from advocu import AsyncAdvocuClient


async def main() -> int:
    async with AsyncAdvocuClient(token="your-token") as client:
        page = await client.activities_page(size=10)
        return len(page.content)


assert asyncio.run(main()) == 1
```

## Next Steps

- Connect an AI assistant with the [MCP Setup Guides](../how-to/mcp/index.md).
- Read [PATCH Safety](../explanation/patch-safety.md) before updating existing
  activities.
- Browse the full [Python API Reference](../reference/python-api.md) and
  [CLI Reference](../reference/cli.md).
