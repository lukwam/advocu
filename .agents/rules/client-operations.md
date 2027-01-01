---
trigger: glob
globs: "src/advocu/client.py, src/advocu/transport.py, src/advocu/models.py, src/advocu/cli/**, src/advocu/mcp_server.py"
paths:
  - "src/advocu/client.py"
  - "src/advocu/transport.py"
  - "src/advocu/models.py"
  - "src/advocu/cli/**"
  - "src/advocu/mcp_server.py"
description: Invariants for Advocu API operations, sync/async parity, and PATCH safety.
---

# Client operations and PATCH safety

## Sync and async parity

- Write every API operation once as `_op_*` in `_Operations` (`src/advocu/client.py`), yielding `transport.Request` objects.
- Add matching explicitly typed public wrappers on both `AdvocuClient` (using `run_sync`) and `AsyncAdvocuClient` (using `run_async`). Keep `prepare_draft` synchronous on both clients, and use `aclose()` on `AsyncAdvocuClient`.
- Guarded by the parametrized `dual` fixture in `tests/test_client.py` (`test_activities_page_and_pagination`, `test_activity_lookup_found_and_not_found`, `test_update_activity_sends_wrapped_data`, `test_create_draft_and_convenience_methods`, `test_verify_token`).

## PATCH safety (`_Operations._op_prepare_update`)

- Refuse read-only activity types (`github-repository`, `youtube-video`) on both drafts and updates, even when the caller supplies an explicit writable model or `activity_type` without rich text.
  Guarded by `tests/test_client.py::test_update_activity_refuses_read_only_types`.
- Always look up the existing activity in `_op_prepare_update` before patching, and refuse mismatches between the caller's type and the stored activity's type.
  Guarded by `tests/test_client.py::test_update_activity_sends_wrapped_data` and `tests/test_mcp.py::test_mcp_update_delegates_validation_and_html_guard_to_client`.
- Block silent HTML-to-plain-text overwrites on rich-text fields unless `allow_html_downgrade=True`.
  Guarded by `tests/test_client.py::test_update_activity_sends_wrapped_data`, `tests/test_client.py::test_non_gde_community_raw_passthrough_and_filtering`, and `tests/test_mcp.py::test_mcp_update_delegates_validation_and_html_guard_to_client`.
- Validate GDE write payloads against `WRITE_MODELS` (`extra="forbid"`). For non-GDE communities, use raw passthrough with strict activity-type slug validation and ISO date serialization, raising `ValueError` for non-JSON-serializable values.
  Guarded by `tests/test_client.py::test_update_activity_sends_wrapped_data` and `tests/test_client.py::test_non_gde_community_raw_passthrough_and_filtering`.
- Reject hand-constructed `PreparedDraft` / `PreparedUpdate` instances, cross-community prepared objects, and in-place mutations to `prepared.payload` after preparation.
  Guarded by `tests/test_client.py::test_hand_built_prepared_objects_are_rejected`.

## Tags, concurrency, and secrets

- Collect tag warnings in async code through pure `check_tags()` / `to_payload_with_warnings()`, never `warnings.catch_warnings()`.
  Guarded by `tests/test_mcp.py::test_mcp_warnings_are_isolated_across_concurrent_calls`.
- Never log, return, or print Advocu tokens; share plain JSON-compatible projections through `src/advocu/views.py`.
  Guarded by `tests/test_mcp.py::test_account_status_never_returns_token`.
- Never call `create_draft` or `update_activity` against the live Advocu API without explicit user approval. Keep offline tests fast and mocked with `respx`.
