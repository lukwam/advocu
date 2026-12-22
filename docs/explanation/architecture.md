# Architecture

`advocu` is built as a small, strictly typed Python core with optional `cli`,
`mcp`, and `server` extras layered on top.

## Sans-IO Generator Client

Every Advocu Personal API operation is implemented once as a generator method
(`_Operations._op_*`) in `src/advocu/client.py` that yields `transport.Request`
objects (`Operation[T]`).

- `AdvocuClient` drives each generator synchronously via `transport.run_sync`.
- `AsyncAdvocuClient` drives the exact same generator asynchronously via
  `transport.run_async`.
- Both classes expose explicit typed public wrapper methods so static type
  checkers (`ty`) and IDEs see concrete return types rather than generator types.
- Transport concerns—base URL resolution, bearer authorization headers, an
  in-process sliding-window rate limiter (30 requests/minute), transient retries,
  HTTP error mapping, and token redaction—live in `src/advocu/transport.py`.

## Read and Write Models

`src/advocu/models.py` separates read and write validation deliberately:

- **Read models (`AdvocuModel`):** configured with `extra="allow"` and
  `hide_input_in_errors=True`. They cover every GDE activity type plus a
  `GenericActivityData` fallback so new fields or activity types added by Advocu
  never break deserialization, and parse errors never echo user content.
- **Write models (`AdvocuWriteModel`):** configured with `extra="forbid"` and
  `populate_by_name=True`. Shared between draft creation
  (`POST /activity-drafts/{type}`) and partial updates
  (`PATCH /activities/{activityId}`), they accept both `snake_case` and
  `camelCase` input, validate length limits, dates, URLs, enums, and conditional
  `eventFormat` rules, and serialize to Advocu's `camelCase` JSON.

## Tag Vocabularies

Advocu accepts two different GDE tag vocabularies, modeled in `src/advocu/tags.py`:

- `TAGS_DRAFT`: the draft-creation vocabulary, preserving Advocu's exact
  trailing spaces where required (such as `"Cloud - BigQuery "` and
  `"Cloud - Conversational Data Analytics "`).
- `TAGS_ALL`: the full vocabulary returned on reads and accepted by `PATCH`.

Async callers (such as `advocu-mcp`) collect warnings via the pure functions
`check_tags()` and `to_payload_with_warnings()` instead of mutating process-wide
warning filters with `warnings.catch_warnings()`.

## Shared Views and Secret Handling

- The CLI (`src/advocu/cli/`) and MCP server (`src/advocu/mcp_server.py`) share
  plain JSON-compatible view builders from `src/advocu/views.py`.
- Saved CLI profiles in `~/.config/advocu/config.ini` are written atomically
  with `0600` permissions via `src/advocu/files.py`.
- Tokens are never printed or logged; error formatting scrubs bearer tokens
  before displaying or returning messages.
