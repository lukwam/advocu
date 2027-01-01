# PATCH Safety & Non-GDE Communities

Because `PATCH /activities/{activityId}` modifies already-submitted records in
Advocu (and the API has no undo or draft-listing endpoint), `advocu` centralizes
pre-flight validation in `_Operations._op_prepare_update` (`prepare_update()`
and `update_activity()`). Both the CLI and the MCP server rely on this layer.

## Automatic Lookup and Type Checks

When preparing a `PATCH`:

1. **Read-only types refused:** `github-repository` and `youtube-video` are
   auto-tracked by Advocu and cannot be drafted or patched. Both `prepare_draft()`
   and `prepare_update()` reject them before any write request is sent.
2. **Automatic lookup:** `prepare_update()` always fetches the current activity
   first so read-only types, type mismatches, missing IDs, and HTML downgrades
   are caught before any `PATCH` request is sent.
3. **Type mismatch refused:** If the caller supplied an explicit `activity_type`
   that disagrees with the fetched activity's type, the update raises
   `ValueError` instead of validating against the wrong schema.
4. **Immutable prepared payloads:** `PreparedDraft` and `PreparedUpdate` snapshot
   their serialized JSON payload at creation time and carry an internal guard so
   hand-constructed or mutated objects cannot bypass validation.

## Rich-Text HTML Downgrade Protection

Advocu stores rich-text fields (`description`, `additionalInfo`,
`whyIsSignificant`, `productDescription`, `additionalLinks`) as HTML alongside
read-only `*_plain_text` twins.

- `views.activity_detail()` (used by `advocu activities get` and MCP
  `get_activity`) returns both the raw HTML field and its `*_plain_text` twin,
  plus a `rich_text_fields` list identifying which fields contain HTML.
- If a `PATCH` attempts to replace a stored HTML value with text that contains
  no HTML markup, `prepare_update()` blocks the request with a `ValueError`
  unless the caller explicitly sets `allow_html_downgrade=True` (or
  `--allow-html-downgrade` in the CLI).

## Replacement Semantics for `tags` and `metrics`

Treat `tags` and `metrics` on `PATCH` as replacing the stored value rather than
merging. To add a tag safely, fetch the existing activity first and send the
full updated list.

## Non-GDE Communities

The default community is `gde`, which validates drafts and updates against the
GDE write models and tag vocabularies.

When `community != "gde"` (for example, Docker Captains or other Advocu
programs):

- Read-only types (`github-repository`, `youtube-video`) are still refused, and
  custom activity type slugs are validated against a strict path-safe pattern.
- Draft and update payloads pass through without GDE schema or GDE tag
  validation, returning an `"unvalidated"` warning so callers know local schema
  checks were skipped.
