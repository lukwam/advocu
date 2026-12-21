---
name: add-operation
description: Use when adding a new Advocu Personal API operation across the sync/async client, CLI, MCP server, tests, and OpenAPI docs.
---

# Adding an Advocu API operation

Follow this end-to-end checklist whenever adding a new Advocu Personal API
endpoint or operation. Use `activities_page` / `activities` as the worked
read example (and `prepare_update` / `update_activity` for write operations
that need pre-flight validation).

## 1. Implement the sans-IO operation once

In `src/advocu/client.py`, add `_op_<name>` on `_Operations` yielding
`transport.Request` objects (`Operation[T]`).

- Validate inputs before yielding a request (for example, `validate_activity_id`
  or `normalize_activity_type`).
- Call `self._require_token()` before building authenticated requests.
- Parse JSON responses through the Pydantic models in `src/advocu/models.py`
  (add or extend read/write models there first if the endpoint introduces new
  fields or types).
- Worked example: `_Operations._op_activities_page` and `_Operations._op_activities`
  in `src/advocu/client.py`. For writes, split validation into a pure or
  pre-flight `_op_prepare_*` step as in `_Operations._op_prepare_update`.

## 2. Add typed sync and async wrappers

Add matching public methods on both `AdvocuClient` (calling `run_sync`) and
`AsyncAdvocuClient` (calling `run_async`) in `src/advocu/client.py`.

- Keep full explicit parameter and return type annotations on both wrappers so
  `ty` and IDEs see accurate signatures.
- Write Google-style reference docstrings (`Args:`, `Returns:`, `Raises:`) on
  both wrappers.
- Worked example: `AdvocuClient.activities_page` and
  `AsyncAdvocuClient.activities_page`.

## 3. Export new public types

If the operation adds a public model, enum, exception, or helper:

- Export it in `src/advocu/__init__.py` and add its name to `__all__`.
- Ensure the exported class or function has a Google-style reference docstring
  (`tests/test_docstrings.py` enforces this for all of `advocu.__all__`).

## 4. Wire the CLI command and shared views

- If the CLI and MCP server will return the same plain JSON-compatible shape,
  add a helper in `src/advocu/views.py` (worked example: `views.activity_summary`
  and `views.activity_detail`).
- Add the Typer command in the matching module under `src/advocu/cli/`
  (worked example: `src/advocu/cli/activities.py::activities_list`) and register
  it in `src/advocu/cli/app.py`.
- Use `state.client()` and `emit(data, fmt, table)` so `--format` (`table`,
  `json`, `yaml`, `csv`, `value`) works consistently. Give every Typer command
  help text (`tests/test_docstrings.py` checks this).

## 5. Wire the MCP tool (if it fits)

In `src/advocu/mcp_server.py`:

- Add an `@advocu_errors` async function and register it inside
  `register_mcp_components` with accurate `ToolAnnotations` (`readOnlyHint`,
  `destructiveHint`, `idempotentHint`, `openWorldHint`).
- Write a reference-style docstring tailored for models, stating usage rules
  clearly without history or hardcoded counts.
- Reuse `views.*` helpers and the shared module `client()` context manager.
- Worked example: `list_activities` in `src/advocu/mcp_server.py`.

## 6. Add offline tests mocked with `respx`

Never hit the live Advocu API in unit tests.

- `tests/test_client.py`: test the new operation with the `dual` fixture so
  both `AdvocuClient` and `AsyncAdvocuClient` are verified (worked example:
  `test_activities_page_and_pagination`).
- `tests/test_cli.py`: test CLI flags, error handling, and output formats.
- `tests/test_mcp.py`: test MCP tool listing, annotations, results, and error
  translation (worked example: `test_read_tools`).

## 7. Update docs and changelog

- `docs/openapi.yaml`: document the endpoint, query/path parameters, and
  response/request schemas.
- `README.md`: add the library method, CLI command, or MCP tool to the
  relevant reference tables if user-facing.
- `CHANGELOG.md`: add a concise entry under `Unreleased`.

## 8. Verify

Run the full verification suite from `AGENTS.md`:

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
