# Changelog

All notable changes to this project will be documented in this file.

## Unreleased

Initial release:

- Sync (`AdvocuClient`) and async (`AsyncAdvocuClient`) Python clients for the
  Advocu Personal API (`GET /activities`, `PATCH /activities/{activityId}`, and
  all 7 `POST /activity-drafts/{type}` endpoints).
- Typed Pydantic read models for all 9 activity types (plus graceful fallback
  for future types) and write models for all 7 writable types with field
  constraints, conditional `eventFormat` rules, and camelCase/snake_case input.
- Complete GDE `TAGS_DRAFT` (86) and `TAGS_ALL` (331) tag registries with
  normalization for trailing-space draft tags and configurable strict mode.
- Client-side sliding-window rate limiting (30 req/min) and retry/backoff on
  HTTP 429 and transient errors (with duplicate-safe POST retry behavior).
- Optional `advocu` CLI (`[cli]` extra) with `auth`, `config`,
  `activities`, `drafts`, `tags`, and `mcp config` commands, named profiles, and
  `table`/`json`/`yaml`/`csv`/`value(...)` output formats.
- Optional `advocu-mcp` stdio MCP server (`[mcp]` extra) for AI
  agents with read (`list_activities` returns a paginated object
  `{activities, count, pages_fetched, truncated, next_page}` with
  partial-failure recovery instead of a bare list), stats, tag/schema
  discovery, draft creation, activity updates, MCP resources
  (`advocu://guide`, `advocu://tags/*`, `advocu://schemas/*`), and guided MCP
  prompts (`log_activity`, `quarterly_summary`).
