# AGENTS.md — Contributor & Coding Agent Guide

## Overview

`advocu` is an unofficial Python client library (sync + async), Typer CLI (`advocu`),
and stdio and Streamable HTTP MCP server (`advocu-mcp`, with Google sign-in in
`src/advocu/mcp_auth.py`) for the Advocu Personal API.

## Architecture & Design Docs

Architecture and safety rationale live in `docs/explanation/`:

- [docs/explanation/architecture.md](docs/explanation/architecture.md) — sans-IO generator client (`_Operations._op_*`), read/write models, tag vocabularies, shared CLI/MCP views, and atomic `0600` secret storage.
- [docs/explanation/patch-safety.md](docs/explanation/patch-safety.md) — centralized PATCH pre-flight validation, read-only guards, rich-text HTML-downgrade protection, and non-GDE passthrough.
- [docs/explanation/compatibility.md](docs/explanation/compatibility.md) — versioning, Python support, public API scope, and deprecation policy.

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
uv run ruff check
uv run ruff format --check
uv run ty check src
uv run pytest --cov=advocu --cov-report=term-missing
uv run python scripts/check_extra.py core
uv run python scripts/check_extra.py cli
uv run python scripts/check_extra.py mcp
uv run python scripts/check_extra.py server
```

## Rules for Agents

- Never commit or print real Advocu tokens (`~/.config/advocu/config.ini` / `ADVOCU_TOKEN`).
- Never call `create_draft` or `update_activity` against the live Advocu API without explicit user approval.
- Keep offline tests (`pytest`, default excludes `-m live`) fast and mocked with `respx`.
