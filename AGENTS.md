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
  - Read models (`AdvocuModel`, `extra="allow"`, `hide_input_in_errors=True`) cover all 9
    activity types plus `GenericActivityData` fallback.
  - Write models (`AdvocuWriteModel`, `extra="forbid"`, `populate_by_name=True`) cover
    the 7 writable types (shared between drafts and PATCH), accepting both snake_case and
    camelCase input and serializing to camelCase JSON.
- **Centralized PATCH safety (`client._op_prepare_update`):**
  `prepare_update()` and `update_activity()` look up the existing activity whenever
  `activity_type` is omitted or a rich-text field is sent (with `allow_html_downgrade=False`),
  reject read-only types (`github-repository`, `youtube-video`) and type mismatches,
  validate against `WRITE_MODELS`, and block silent HTML-to-plain-text overwrites.
- **Tag vocabularies (`src/advocu/tags.py`):**
  `TAGS_DRAFT` (86 GDE draft tags, preserving `"Cloud - BigQuery "` and
  `"Cloud - Conversational Data Analytics "`) and `TAGS_ALL` (331 GDE read/patch tags).
  Use pure `check_tags()` / `to_payload_with_warnings()` when collecting warnings in async
  code (never `warnings.catch_warnings()`). GDE tag checks are skipped automatically when
  `community != "gde"` (non-GDE communities use unvalidated raw passthrough).
- **CLI (`src/advocu/cli/`) & MCP (`src/advocu/mcp_server.py`):**
  Share plain JSON-compatible views from `src/advocu/views.py`. Never log or return tokens;
  config files are written atomically with `0600` permissions via `src/advocu/files.py`.

## Comments and docstrings

This repo is public, and agents copy what they see. Keep comments rare, so the
code stays readable and the guidance lives in one place. Design and rationale
belong in `docs/`, agent workflows in skills, and history in commit messages,
PR descriptions and `CHANGELOG.md`. None of it belongs in the code.

### Docstrings: reference documentation only

Write docstrings for the public API as they would appear in generated reference
docs (pdoc, Sphinx, mkdocstrings), in Google style (`Args:`, `Returns:`,
`Raises:`): what it does, its parameters, what it returns, and what it raises.
The public API is everything in `advocu.__all__`, the public methods of
`AdvocuClient` and `AsyncAdvocuClient`, CLI commands and MCP tools. Everything
else gets a docstring only when its contract isn't obvious from the name and
signature; never add one just to have one.

A docstring never says how the code works, why it changed, or which bug, client
or conversation prompted it.

Good:

```python
def prepare_draft(self, activity_type, data) -> PreparedDraft:
    """Validate and serialize a draft payload without sending it.

    Raises:
        ValueError: if the activity type is read-only or the data fails validation.
    """
```

Bad:

```python
def prepare_draft(self, activity_type, data) -> PreparedDraft:
    """Validate a draft. We added this after the Gemini test showed raw dicts
    slipping through; it now also strips None values (previously it didn't),
    which fixes the 400s we saw from Advocu."""
```

MCP tool docstrings are the tool descriptions that models read. They may state
usage rules a model needs ("drafts are not submitted"), but the same
reference-only standard applies.

### Inline comments: only what the code can't say

The default is no comment. An inline comment is allowed only for a constraint
that a reader at that line would otherwise break, and that the code can't
express itself:

- a security invariant: `# never log the request body: it can carry client secrets`
- a workaround for an external bug or limitation, naming it: `# mcp 2.3 reads client_id only from the form body`
- a non-obvious ordering or protocol requirement: `# defined before the imports: advocu.client imports __version__`

Keep it to one or two lines, in the present tense. If it needs more, it belongs
in `docs/`.

Never write:

- history or narrative ("previously", "we changed", "per discussion", "fix for #12")
- a restatement of the next line (`# Parse the response`)
- facts that drift: lists of supported clients, counts or versions. Use a data structure or `docs/` instead.
- `TODO` without an issue link, or commented-out code
- `noqa`, `type: ignore` or similar for a rule that isn't enabled, or without a reason
- code that exists only to keep an unused import or variable alive

When you change code, update or delete any comment or docstring it makes wrong.
Delete a claim you can't verify rather than soften it.

### Enforced

- `ruff` checks docstring format with the Google convention (`D`, but not the
  `D100`–`D107` "missing docstring" rules, which would demand noise on internal
  code), plus `RUF100` (unused `noqa`), `ERA001` (commented-out code) and `TD003`
  (TODO needs an issue link).
- `tests/test_docstrings.py` checks that every public API object listed above
  has a docstring.
- Code review checks the rest of these rules on every PR.

## Verification Commands

```bash
.venv/bin/ruff check
.venv/bin/ruff format --check
uv tool run ty check src
.venv/bin/pytest --cov=advocu --cov-report=term-missing
.venv/bin/python scripts/check_extra.py core
.venv/bin/python scripts/check_extra.py cli
.venv/bin/python scripts/check_extra.py mcp
```

## Rules for Agents

- Never commit or print real Advocu tokens (`~/.config/advocu/config.ini` / `ADVOCU_TOKEN`).
- Never call `create_draft` or `update_activity` against the live Advocu API without explicit user approval.
- Keep offline tests (`pytest`, default excludes `-m live`) fast and mocked with `respx`.
- When adding a new client operation, write `_op_*` once in `_Operations` and add matching typed wrappers on both `AdvocuClient` and `AsyncAdvocuClient`.
