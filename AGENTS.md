# AGENTS.md — Contributor & Coding Agent Guide

## Overview

`advocu` is an unofficial Python client library (sync + async), Typer CLI (`advocu`),
and stdio and Streamable HTTP MCP server (`advocu-mcp`, with Google sign-in in
`src/advocu/mcp_auth.py`) for the Advocu Personal API. It follows the same
conventions as `nytimes-games` and `atlantic-games`.

## Architecture

- **Generator-based sans-IO client (`src/advocu/client.py`, `src/advocu/transport.py`):**
  Every API operation is written once in `_Operations._op_*` yielding `transport.Request`
  objects (`Operation[T]`). `AdvocuClient` drives them via `run_sync`, and
  `AsyncAdvocuClient` via `run_async`, with explicit typed public methods so static type
  checkers (`ty`) and IDEs see accurate signatures.
- **Models (`src/advocu/models.py`):**
  - Read models (`AdvocuModel`, `extra="allow"`, `hide_input_in_errors=True`) cover every
    GDE activity type plus `GenericActivityData` fallback.
  - Write models (`AdvocuWriteModel`, `extra="forbid"`, `populate_by_name=True`) cover
    the writable activity types (shared between drafts and PATCH), accepting both snake_case and
    camelCase input and serializing to camelCase JSON.
- **Centralized PATCH safety (`client._op_prepare_update`):**
  `prepare_update()` and `update_activity()` look up the existing activity whenever
  `activity_type` is omitted or a rich-text field is sent (with `allow_html_downgrade=False`),
  reject read-only types (`github-repository`, `youtube-video`) and type mismatches,
  validate against `WRITE_MODELS`, and block silent HTML-to-plain-text overwrites.
- **Tag vocabularies (`src/advocu/tags.py`):**
  `TAGS_DRAFT` (the GDE draft vocabulary, preserving `"Cloud - BigQuery "` and
  `"Cloud - Conversational Data Analytics "`) and `TAGS_ALL` (the full GDE read/patch vocabulary).
  Use pure `check_tags()` / `to_payload_with_warnings()` when collecting warnings in async
  code (never `warnings.catch_warnings()`). GDE tag checks are skipped automatically when
  `community != "gde"` (non-GDE communities use unvalidated raw passthrough).
- **CLI (`src/advocu/cli/`) & MCP (`src/advocu/mcp_server.py`):**
  Share plain JSON-compatible views from `src/advocu/views.py`. Never log or return tokens;
  config files are written atomically with `0600` permissions via `src/advocu/files.py`.

## Rules

Rule files live under `.agents/rules/`. Antigravity (`agy`) reads them natively
via frontmatter (`trigger:`), Claude Code reads them via symlinks in
`.claude/rules/` (`paths:` for scoped rules, always on otherwise), and Codex
follows the links below:

- [code-comments.md](.agents/rules/code-comments.md) — always loaded; reference-only docstrings, rare inline comments, and lint enforcement.
- [client-operations.md](.agents/rules/client-operations.md) — scoped to `src/advocu/{client,transport,models,mcp_server}.py` and `src/advocu/cli/**`; sync/async `_op_*` parity, PATCH safety, and async tag warnings.
- [mcp-oauth.md](.agents/rules/mcp-oauth.md) — scoped to `src/advocu/{mcp_auth,mcp_server}.py`, `deploy/**`, `scripts/deploy-gcp.sh`, and `Dockerfile`; hosted OAuth security invariants and deploy config boundaries.

## Skills

Contributor skills live under `.agents/skills/`: `add-operation` (end-to-end
checklist for a new Advocu API operation) and `api-drift` (running
`scripts/check_api_drift.py` and handling schema or tag drift). `skills/advocu/`
is the user-facing skill for GDEs, not a contributor skill.

## Agent files

`.agents/` is canonical; `CLAUDE.md` and `.claude/` only point there
(`CLAUDE.md` imports `@AGENTS.md`, and `.claude/` holds only relative symlinks).
Always edit the files under `.agents/` and `AGENTS.md`.

## Verification Commands

```bash
.venv/bin/ruff check
.venv/bin/ruff format --check
uv tool run ty check src
.venv/bin/pytest --cov=advocu --cov-report=term-missing
.venv/bin/python scripts/check_extra.py core
.venv/bin/python scripts/check_extra.py cli
.venv/bin/python scripts/check_extra.py mcp
.venv/bin/python scripts/check_extra.py server
```

## Rules for Agents

- Never commit or print real Advocu tokens (`~/.config/advocu/config.ini` / `ADVOCU_TOKEN`).
- Never call `create_draft` or `update_activity` against the live Advocu API without explicit user approval.
- Keep offline tests (`pytest`, default excludes `-m live`) fast and mocked with `respx`.
