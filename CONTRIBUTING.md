# Contributing

Thanks for helping! Because Advocu does not publish a public OpenAPI spec for
the Personal API, bug reports when Advocu adds fields, tags, or validation
rules are just as valuable as code.

## Development setup

```bash
git clone https://github.com/lukwam/advocu.git
cd advocu
python -m venv .venv
source .venv/bin/activate
pip install -e ".[cli,mcp,test]"
pytest
```

All tests run offline with mocked HTTP responses (`respx`). Client tests run
against both `AdvocuClient` and `AsyncAdvocuClient`.

Lint with ruff or install the pre-commit hooks:

```bash
ruff check
pre-commit install
```

## Agent instructions

Coding agent rules and contributor skills live in `AGENTS.md` and `.agents/`.
`CLAUDE.md` and `.claude/` only point there, so edit the canonical files under
`.agents/` and `AGENTS.md`.

## Project layout

```text
src/advocu/
    client.py        AdvocuClient and AsyncAdvocuClient: every operation written once
    transport.py     Requests, sliding-window rate limiter, retries and error mapping
    models.py        Typed Pydantic read models (9 types) and write models (7 types)
    tags.py          TAGS_DRAFT (86) and TAGS_ALL (331) vocabularies + normalization
    exceptions.py    Error hierarchy
    stats.py         Activity summary statistics
    views.py         Plain data views shared by CLI and MCP server
    files.py         Atomic file writes with 0600 permissions for config secrets
    mcp_server.py    Optional MCP server (the "mcp" extra)
    mcp_cli.py       Entry point for advocu-mcp
    cli/             Optional advocu command line (the "cli" extra)
        app.py       Root command, global options, redaction and error handling
        activities.py activities list/get/update/stats
        drafts.py    drafts create/schema and tags list
        settings.py  auth and config commands
        config.py    INI profile storage
        state.py     Shared CLI state and credential resolution
        output.py    --format handling (table, json, yaml, csv, value)
        extension.py Stable public API for building CLIs on top of advocu
tests/               Offline unit tests (library, transport, CLI, MCP)
scripts/             Packaging checks (`check_extra.py`, `check_sdist.sh`) and manual drift checker (`check_api_drift.py`)
docs/openapi.yaml    Unofficial OpenAPI 3.1 specification for the supported endpoints
```

## Releases

Bump `__version__` in `src/advocu/__init__.py`, update `CHANGELOG.md`, and push
a `vX.Y.Z` tag to create a GitHub release.
