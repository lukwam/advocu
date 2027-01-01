# Contributing

Thanks for helping! Because Advocu does not publish a public OpenAPI spec for
the Personal API, bug reports when Advocu adds fields, tags, or validation
rules are just as valuable as code.

## Development setup

The repository uses [uv](https://docs.astral.sh/uv/) with a committed `uv.lock`
and PEP 735 `[dependency-groups]`:

```bash
git clone https://github.com/lukwam/advocu.git
cd advocu
uv sync
uv run pytest
```

All tests run offline with mocked HTTP responses (`respx`). Client tests run
against both `AdvocuClient` and `AsyncAdvocuClient`. Without `uv`, install with
`pip >= 25.1` using `pip install --group test -e ".[cli,mcp,server]"`.

Lint, type-check, or install the pre-commit hooks (run `uv sync` first, since
the `ruff` hooks invoke the project's locked `ruff` with `uv run --no-sync`):

```bash
uv run ruff check
uv run ruff format --check
uv run ty check src
uv run pre-commit install
```

Build or test the MCP Apps UI bundles (Node.js 22+ is only needed when editing
files under `ui/`; the built single-file HTML bundles are committed under
`src/advocu/ui/`):

```bash
npm --prefix ui ci
npm --prefix ui run build
npm --prefix ui test
```

Build or preview the documentation site locally (regenerate reference pages
after changing CLI commands, MCP tools/resources/prompts, or `docs/openapi.yaml`):

```bash
uv run python scripts/gen_docs.py
uv run zensical build --strict
uv run zensical serve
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
    mcp_auth.py      Hosted OAuth 2.1 Google sign-in adapter (the "server" extra)
    mcp_cli.py       Entry point for advocu-mcp
    ui/              Built self-contained MCP Apps HTML bundles packaged in the wheel
    cli/             Optional advocu command line (the "cli" extra)
        app.py       Root command, global options, redaction and error handling
        activities.py activities list/get/update/stats
        drafts.py    drafts create/schema and tags list
        settings.py  auth and config commands
        config.py    INI profile storage
        state.py     Shared CLI state and credential resolution
        output.py    --format handling (table, json, yaml, csv, value)
        extension.py Stable public API for building CLIs on top of advocu
ui/                  TypeScript/esbuild source and `node:test` tests for the MCP Apps views
tests/               Offline unit tests (library, transport, CLI, MCP)
scripts/             Packaging checks (`check_extra.py`, `check_sdist.sh`) and manual drift checker (`check_api_drift.py`)
docs/openapi.yaml    Unofficial OpenAPI 3.1 specification for the supported endpoints
```

## Releases

See [docs/explanation/compatibility.md](docs/explanation/compatibility.md) for
versioning, Python support, public API scope, and deprecation policy.

1. Bump the version in both `src/advocu/__init__.py` (`__version__`) and
   `server.json` (root `version`, `packages[0].version`, and the pinned
   `runtimeArguments` `--with` value), and move the entries under
   `## Unreleased` in `CHANGELOG.md` into a `## X.Y.Z – YYYY-MM-DD` heading.
2. Open a PR and merge it to `main`.
3. Optionally test the build and TestPyPI upload first by triggering the
   **Publish to PyPI** workflow (`publish.yml`) manually (`workflow_dispatch`)
   from any branch (manual runs publish to TestPyPI only).
4. Push a `vX.Y.Z` tag from `main`. The `publish.yml` workflow verifies the tag
   against `__version__`, `server.json`, and `CHANGELOG.md`, runs the test and
   distribution checks (`twine check --strict`, `check-wheel-contents`,
   `check_sdist.sh`), publishes to TestPyPI and PyPI via Trusted Publishing,
   publishes the `io.github.lukwam/advocu` listing to the MCP Registry, and
   creates the immutable GitHub release with the built assets and generated
   release notes.
