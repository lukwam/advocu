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

Uses `ADVOCU_TOKEN`, or else the active `advocu` CLI profile (`ADVOCU_PROFILE`
selects a different profile). Sends only `GET /activities` requests, writes
nothing, and prints a JSON report.

```bash
.venv/bin/python scripts/check_api_drift.py
```

Reports unknown activity types, unexpected top-level or `data` keys, and tags
returned by Advocu that are missing from `TAGS_ALL`. Pass `--community <slug>`
to override the community.

### Draft probe dry run

Inspects the probe payloads locally without making any HTTP requests and
prints a JSON preview including `probe_count`:

```bash
.venv/bin/python scripts/check_api_drift.py --mode probe-drafts
```

### Live draft probe (`--confirm-live-post`)

Sends real `POST /activity-drafts/*` requests carrying deliberate validation
errors so Advocu replies with HTTP 400 listing every rejected tag or enum value.

**Never run `--confirm-live-post` without the user's explicit approval in the
conversation.** Before running live probes:

1. Run the exact command without `--confirm-live-post` (including any `--type`,
   `--probe-tag`, `--no-enums`, or `--community` flags).
2. Report its `probe_count` to the user as the number of live `POST` requests.
3. Ask for approval, then re-run with `--confirm-live-post`.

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
