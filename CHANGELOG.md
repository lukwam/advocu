# Changelog

All notable changes to this project will be documented in this file.

## Unreleased

- Added Cancel-last placement, 500 ms double-click cooldown, and disarm-on-edit/Validate to uncertain-outcome retries in the Batch Draft Triage Queue (`ui://advocu/batch-triage.html`), matching the single Draft Review Card.
- Surfaced duplicate-check errors, raw-JSON parse errors, and empty-input state explicitly in the Draft & Update Review Card (`ui://advocu/draft-editor.html`) and Batch Draft Triage Queue re-checks instead of failing silently or displaying "No matching submitted activities found".

## 0.4.1 – 2027-01-01

- `prepare_update()` and `update_activity()` (and CLI `advocu activities update --dry-run`) now always look up the existing activity first so read-only types (`github-repository`, `youtube-video`), type mismatches, missing IDs, and HTML downgrades are caught before sending any `PATCH`. Callers passing an explicit type or write model now require a valid token and network access and may scan up to all pages of activities, while invalid or empty payloads still fail locally before any network call (#68).
- Added uncertain-outcome duplicate warnings across all draft-creation paths (`create_activity_draft`, `advocu drafts create`, and the single Draft & Update Review Card) for HTTP 408/5xx, response parse errors, and `httpx.RequestError` (including timeouts and decoding errors), plus a cooldown-guarded two-click retry confirmation, **Open in Advocu** link, and `updateModelContext` notification in the review card (#68).
- Caught `httpx.RequestError` cleanly in MCP tools, resources, and `prepare_batch_drafts` duplicate scans so connection and decoding errors return redacted MCP errors instead of unhandled exceptions (#68).
- Polished README, getting-started tutorial (`--date` flag and real-data examples), `SECURITY.md`, `CONTRIBUTING.md`, Cloud Run Firestore guidance, Gemini & Antigravity setup guides, and the companion skill (`skills/advocu/SKILL.md`) for MCP Apps and `prepare_batch_drafts` (#67).

## 0.4.0 – 2026-12-31

- Bumped `altissimo-mcp-auth[google]` minimum to `>=0.2.2,<0.3` (`advocu[server]`
  extra), excluding per-user redirect callback origins from `/mcp`'s
  `TransportSecuritySettings.allowed_origins` and adding newline-separated env
  list and `ADVOCU_MCP_GOOGLE_ENFORCE_HD_DOMAINS` support.
- Added Phase 3 MCP Apps **Batch Draft Triage Queue**
  (`ui://advocu/batch-triage.html`, `text/html;profile=mcp-app`) paired with
  the new read-only `prepare_batch_drafts` tool and updated
  `batch_draft_activities` prompt: validates up to 25 candidate drafts and
  checks submitted duplicates in a single bounded pass, renders an interactive
  checklist with duplicate badges, inline schema-driven field editing and
  re-validation, structured `outcome` classification (`created` / `failed` /
  `unknown`) on `app_submit_draft`, rate-limit-aware sequential submission
  progress (with cancel/retry and two-click confirmation for uncertain
  outcomes), and `updateModelContext` sync (#53, #56, #58).
- Added Phase 2 MCP Apps **Activity Stats & History Explorer**
  (`ui://advocu/dashboard.html`, `text/html;profile=mcp-app`) attached to
  `activity_stats` (with Antigravity `aux_pane` and `global` entrypoints
  accepting empty `{}` arguments, backed by `list_activities` and
  `get_activity`), featuring date-range filtering, balanced responsive KPI
  cards with duration subtext, clickable human-readable type/year/tag
  breakdowns, a multi-column summed reach metrics grid, a searchable/sortable
  activity table with detail inspection, and conversation context attachment
  via `updateModelContext` for updates and draft templates (#53, #55, #58).
- Added Phase 1 MCP Apps interactive UI support to `advocu-mcp`: serves a
  self-contained single-file `ui://advocu/draft-editor.html` resource
  (`text/html;profile=mcp-app`) attached to `create_activity_draft` and
  `update_activity`, with schema-driven fields, GDE tag autocomplete,
  duplicate checks, PATCH field diffs, HTML-downgrade/overwrite warnings,
  light/dark host theming, and app-only submit tools (`app_submit_draft`,
  `app_apply_update` with `_meta.ui.visibility = ["app"]`) that work over both
  local `stdio` and OAuth-protected Streamable HTTP (#53, #54).

## 0.3.0 – 2026-12-28

- Replaced the embedded Streamable HTTP OAuth 2.1 implementation in
  `src/advocu/mcp_auth.py` with a thin adapter around
  `altissimo-mcp-auth[google]>=0.2.1,<0.3` (`advocu[server]` extra), preserving
  all `ADVOCU_MCP_*` environment variables, zero-Firestore default (`memory`
  with Cloud Run `K_SERVICE` warning), and `advocu_refresh_families` default
  Firestore collection.
- Added support for zero-downtime signing key rotation via
  `ADVOCU_MCP_SIGNING_KEYS` (also supported by `advocu mcp email-id`),
  AES-256-GCM sealed single-use authorization codes, upstream Google OAuth PKCE
  `S256` + OIDC `nonce` verification, RFC 7009 `POST /revoke`, RFC 9207 `iss`
  authorization response parameters, root + path-scoped Protected Resource
  Metadata, and refresh token rotation for confidential DCR clients as well as
  public clients.
- **Upgrade note for hosted `advocu-mcp` deployments:** because
  `altissimo-mcp-auth` derives purpose-separated HKDF-SHA256 subkeys and uses
  `mcp_auth_*` JWT `typ` values, upgrading from `0.2.0` invalidates existing
  DCR client IDs and refresh/access tokens once; clients will sign in again and
  manually registered clients (such as Gemini) should re-run
  `advocu mcp register-client` once. `email_hash` values in logs and the output
  of `advocu mcp email-id` also change under the HKDF-derived log key, so hashes
  from `0.2.0` logs will not match new output. Unpinned sign-in logs now emit
  `subject=<id>` instead of `google_sub=<id>`.

## 0.2.0 – 2026-12-22

- Added server-side Client ID Metadata Documents (CIMD) support in
  `src/advocu/mcp_auth.py`, so claude.ai and Claude Code sign in with their
  published client metadata instead of registering a client. CIMD is on by
  default (`ADVOCU_MCP_CIMD=true`) alongside Dynamic Client Registration
  (`ADVOCU_MCP_DCR=true`), so clients without CIMD support keep working, and
  `ADVOCU_MCP_CIMD_ALLOWED_HOSTS` optionally pins the accepted hosts. It
  includes SSRF guards with DNS-pinned fetches, bounded caching, RFC 8252 §7.3
  loopback redirect matching, verified client-ID host display and loopback
  warnings on the consent screen, and `client_id_metadata_document_supported`
  metadata advertising. `scripts/deploy-gcp.sh` (`ENABLE_CIMD`, `ENABLE_DCR`,
  `CIMD_ALLOWED_HOSTS`) and `deploy/terraform` (`enable_cimd`, `enable_dcr`,
  `cimd_allowed_hosts`) can set all three (#16).
- Added refresh token rotation with reuse detection (including a 60-second
  grace window on the immediately preceding token for concurrent refreshes or
  retried responses) for public OAuth clients
  (`token_endpoint_auth_method="none"`, including CIMD and public DCR clients)
  in `src/advocu/mcp_auth.py`, backed by a pluggable `RefreshTokenStore`
  (`InMemoryRefreshTokenStore` by default—with a Cloud Run startup warning when
  `K_SERVICE` is set—plus zero-dependency `FirestoreRefreshTokenStore` via
  `ADVOCU_MCP_REFRESH_STORE=firestore` with atomic REST transactions and
  optional Terraform / `scripts/deploy-gcp.sh` wiring); confidential DCR
  clients remain stateless. Existing public-client refresh tokens issued before
  this change (without a `fam` claim) are refused once, so those clients sign in
  again after upgrading (#42).
- Added a Zensical + `mkdocstrings` documentation site organized in Diátaxis
  sections (`tutorials/`, `how-to/`, `reference/`, `explanation/`), split the
  MCP client guide into one page per client, added `scripts/gen_docs.py`
  (generating CLI, MCP, `mcp-schema.json`, and Scalar OpenAPI references),
  added offline tutorial example and generated-doc tests, and added a hardened
  `.github/workflows/docs.yml` workflow (`--strict`, `lychee`, `llmstxt`, and
  GitHub Pages deployment) with the unofficial disclaimer in the docs footer.
- Pointed the README's documentation links at the docs site,
  <https://lukwam.github.io/advocu/>, which is also what the PyPI project page
  shows.
- Added Redocly strict OpenAPI linting in CI and offline Pydantic-to-OpenAPI
  component parity tests in `tests/test_openapi.py`, and fixed OpenAPI 3.1
  `allOf`/`anyOf`/`license` schema issues in `docs/openapi.yaml`.
- Moved test and developer dependencies from the `test` extra into PEP 735
  `[dependency-groups]` (`dev` and `test`) with a committed `uv.lock`, switched
  CI and contributor docs to `uv run`, and updated Dependabot to the `uv` and
  `docker` ecosystems.

## 0.1.1 – 2026-12-22

- Listed in the official MCP Registry as `io.github.lukwam/advocu`.
- Added `advocu mcp serve`, which starts the stdio MCP server (same as
  `advocu-mcp`) and is what the MCP Registry entry runs.
- Updated `.github/workflows/publish.yml` to verify `server.json` and publish
  to the MCP Registry automatically on `v*` tag pushes.
- README: removed the references to other repositories (#35).

## 0.1.0 – 2026-12-21

Initial release:

- Sync (`AdvocuClient`) and async (`AsyncAdvocuClient`) Python clients for the
  Advocu Personal API (`GET /activities`, `PATCH /activities/{activityId}`, and
  all 7 `POST /activity-drafts/{type}` endpoints).
- Typed Pydantic read models for all 9 activity types (plus graceful fallback
  for future types) and write models for all 7 writable types with field
  constraints, conditional `eventFormat` rules, and camelCase/snake_case input.
- Complete GDE `TAGS_DRAFT` (86) and `TAGS_ALL` (331) tag registries with
  normalization for trailing-space draft tags, configurable strict mode,
  pure fuzzy "did you mean?" suggestions on mistyped tags/types/enums, and
  offline GDE enum discovery (`describe_enums`, `advocu enums list`, and
  `advocu://enums`).
- Client-side sliding-window rate limiting (30 req/min) and retry/backoff on
  HTTP 429 and transient errors (with duplicate-safe POST retry behavior).
- Client-side keyword search (`query` / `--search`) across activity titles,
  descriptions, URLs, and tags, plus local duplicate detection
  (`find_possible_duplicates`, CLI `--check-duplicates`, and MCP
  `find_duplicate_activities`) over submitted activities.
- Non-GDE community raw-dict passthrough (e.g., Docker Captains' custom
  activity types) with an explicit `"unvalidated"` warning when
  `community != "gde"`.
- Manual, opt-in API schema drift checker (`scripts/check_api_drift.py`) with a
  read-only `GET /activities` scan by default and an explicit
  `--mode probe-drafts --confirm-live-post` option.
- Optional `advocu` CLI (`[cli]` extra) with `auth`, `config`,
  `activities`, `drafts`, `tags`, `enums`, and `mcp config` (supporting
  `claude-desktop`, `claude-code`, `codex`, `cursor`, `vscode`, and
  `antigravity`, plus `--uvx` zero-install snippets) commands, named profiles,
  and `table`/`json`/`yaml`/`csv`/`value(...)` output formats.
- Optional `advocu-mcp` MCP server (`[mcp]` extra for local `stdio` default,
  plus `[server]` extra for stateless Streamable HTTP `--transport streamable-http`
  protected by single-owner Google sign-in OAuth 2.1 with PKCE S256,
  per-client CSRF-protected consent screen, browser-bound sign-in state,
  stateless JWT DCR/tokens with `auth_time` max session lifetime
  (`ADVOCU_MCP_MAX_SESSION_DAYS`), email and optional Google `sub` allowlists
  (`ADVOCU_MCP_ALLOWED_SUBS`) re-checked on every access token and refresh,
  keyed-hash email logging, normalized redirect URI traversal checks, and
  unauthenticated `GET /health`) for AI agents with read (`list_activities`
  returns a paginated object
  `{activities, count, pages_fetched, truncated, next_page}` with
  partial-failure recovery instead of a bare list), stats, tag/schema
  discovery, draft creation, activity updates, MCP resources
  (`advocu://guide`, `advocu://enums`, `advocu://tags/*`,
  `advocu://schemas/*`, `advocu://activities/recent`,
  `advocu://activities/{activity_id}`), and guided MCP prompts
  (`log_activity`, `batch_draft_activities`, `update_activity_guided`,
  `quarterly_summary`).
- Google Cloud Run single-owner deployment packaging: multi-stage non-root
  `Dockerfile` + `.dockerignore`, guided Cloud Shell script
  (`scripts/deploy-gcp.sh`), Terraform example (`deploy/terraform/`), and
  deployment/operations guide (`docs/deploy-gcp.md`).
- Companion cross-agent skill (`skills/advocu/SKILL.md`) with progressive-disclosure
  playbooks for activity classification/logging, PATCH safety, impact/renewal
  reporting, API quirks, and sanitized issue reporting on `lukwam/advocu`.
- Broadened remote MCP client compatibility for `advocu-mcp` HTTP mode:
  RFC 7591 callback filtering on `POST /register`, exact callback matching via
  `ADVOCU_MCP_ALLOWED_REDIRECT_URIS` (for per-user relay URLs like Gemini),
  built-in ChatGPT and Antigravity (`antigravity.google/oauth-callback`,
  `antigravity.google.com/oauth/callback`) callbacks, dual `Basic` header /
  form-body secret authentication on `POST /token`, secret-free rejection
  logging, and the `advocu mcp register-client` manual-client fallback CLI
  command.
- Hosted MCP sign-in hardening: an approved Google sign-in is bound to the
  approving browser with an `HttpOnly` sign-in cookie, so the consent screen
  can't be skipped by forwarding the Google link to the owner; and access
  tokens re-check `ADVOCU_MCP_ALLOWED_EMAILS`, so removing an email takes
  effect immediately.
- Published on PyPI as `advocu` with `cli`, `mcp`, and `server` extras;
  `python -m advocu` runs the CLI; and `docs/explanation/compatibility.md`
  sets out the versioning, Python support, public API, and deprecation policies.
