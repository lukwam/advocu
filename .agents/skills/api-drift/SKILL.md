---
name: api-drift
description: Use when checking for Advocu Personal API schema or tag drift with scripts/check_api_drift.py, filing drift reports, or updating the package for API changes.
---

# Checking and handling Advocu API drift

Advocu does not publish an official OpenAPI spec, so `scripts/check_api_drift.py`
checks the package's models, enums, and GDE tag vocabularies against the live
API.

## Modes

### Read-only scan (default)

Needs `ADVOCU_TOKEN` (or `--profile <name>`) and only sends `GET /activities`
requests. Writes nothing.

```bash
.venv/bin/python scripts/check_api_drift.py
```

Reports unknown activity types, unexpected top-level or `data` keys, and tags
returned by Advocu that are missing from `TAGS_ALL`. Use `--max-pages <N>` or
`--json` as needed.

### Draft probe dry run

Inspects the probe payloads locally without making any HTTP requests:

```bash
.venv/bin/python scripts/check_api_drift.py --mode probe-drafts
```

### Live draft probe (`--confirm-live-post`)

Sends real `POST /activity-drafts/*` requests carrying deliberate validation
errors so Advocu replies with HTTP 400 listing every rejected tag or enum value.

**Never run `--confirm-live-post` without the user's explicit approval in the
conversation.** Before asking for approval, state the exact number of live
`POST` requests the command will send:

- Full probe (`--mode probe-drafts --confirm-live-post`): **39 live POSTs**
  (7 activity-type/tag probes + 32 enum probes).
- Tags/types only (`--mode probe-drafts --no-enums --confirm-live-post`):
  **7 live POSTs**.
- Filtered with `--type <slug>` (repeatable) or `--probe-tag <tag>`: count the
  dry-run probes first and report that count before running.

If Advocu ever loosens validation and accepts a probe with HTTP 2xx, the script
stops immediately with exit code `2`; tell the user to check their Advocu
account and delete the stray draft.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | No drift detected (or dry-run completed). |
| `1` | Schema, enum, or tag drift detected. |
| `2` | Unexpected HTTP 2xx during live probing; stopped immediately. |
| `3` | Incomplete run (missing token, HTTP 401/403/429/5xx, or network error). |

## Filing a drift report

When drift is found, file a GitHub issue following
`.github/ISSUE_TEMPLATE/api_drift.yml` with the `api-drift` label:

```bash
gh issue create --label api-drift --title "API drift: <short summary>" --body "<sanitized findings>"
```

Include the endpoint, activity type, exact field/enum/tag string, and sanitized
error or payload shape. Never paste tokens or personal activity content.

## Applying a fix

Depending on what drifted, update:

- `src/advocu/tags.py`: `TAGS_DRAFT` and/or `TAGS_ALL` (preserve exact trailing
  spaces where Advocu requires them).
- `src/advocu/models.py`: read/write model fields, enums, length limits, or
  conditional validators.
- `docs/openapi.yaml`: matching schema and enum definitions.
- Tests: `tests/test_tags.py` (which pins tag counts), `tests/test_models.py`,
  and `tests/test_fixtures.py` / `tests/fixtures/` if payload shapes changed.

Then run the verification commands in `AGENTS.md`.
