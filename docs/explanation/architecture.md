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

## Hosted MCP OAuth: CIMD and DCR

In Streamable HTTP mode, `src/advocu/mcp_auth.py` delegates single-owner
OAuth 2.1 authentication (Google sign-in, CIMD, DCR, per-client consent,
refresh-token rotation, and token revocation) to
[`altissimo-mcp-auth`](https://github.com/altissimo-hq/mcp-auth-python)
(`altissimo.mcp_auth`), wired with Advocu's `ADVOCU_MCP_*` environment prefix
and defaults.

- **CIMD trust model:** When `ADVOCU_MCP_CIMD=true`, an `https://` URL
  `client_id` is fetched server-side with strict SSRF checks (HTTPS only,
  default port, no IP literals or private/link-local/multicast addresses, and
  DNS pinning so the TCP connection uses the validated IP while keeping `Host`
  and TLS SNI set to the hostname). The document must echo `client_id` verbatim,
  use public-client auth (`none` with PKCE `S256`), and pass the same redirect
  allowlist as DCR. The consent screen displays the verified client-ID host
  carried in the signed consent JWT without refetching the document.
- **Why DCR stays alongside CIMD:** Both CIMD (`ADVOCU_MCP_CIMD=true`) and DCR
  (`ADVOCU_MCP_DCR=true`) are enabled by default because not every MCP client
  supports CIMD yet. Operators can disable `/register` with
  `ADVOCU_MCP_DCR=false` once all of their clients support CIMD (previously
  issued DCR client IDs remain valid), or disable CIMD with
  `ADVOCU_MCP_CIMD=false` (startup refuses disabling both).
- **Loopback callback caveat:** Native CLI clients (such as Claude Code) often
  register port-less loopback URIs (`http://localhost/callback`,
  `http://127.0.0.1/callback`) and bind an ephemeral port at runtime. CIMD
  clients apply RFC 8252 §7.3 loopback matching (ignoring port while matching
  scheme, literal host, path, and query—`localhost` and `127.0.0.1` are not
  interchangeable). Because any process on the user's machine can listen on a
  loopback port, the consent screen displays a warning whenever a redirect URI
  targets loopback, for both DCR and CIMD.
- **Refresh token rotation, sealed codes, and revocation:** Authorization codes
  are AES-256-GCM sealed and single-use (replaying a code revokes its token
  family), and all OAuth clients (both public CIMD/DCR clients and confidential
  DCR clients) rotate refresh tokens on every refresh per OAuth 2.1 §4.3.1, with
  RFC 7009 `POST /revoke` support. Each sign-in creates a token family (`fam`)
  with a unique current `jti` stored in a pluggable `RefreshTokenStore`.
  Refreshing atomically advances `current_jti` and records `previous_jti` and
  `rotated_at`: if the immediately preceding token is presented again within a
  60-second grace window (for example, when multiple local CLI sessions share
  one credential or a lost response is retried), the server returns a fresh
  access token and a refresh token carrying the already-rotated `current_jti`
  without rotating again. Any token older than `previous_jti`, or
  `previous_jti` after the 60-second window, revokes the entire family and
  rejects with `invalid_grant` (existing short-lived 1-hour access tokens remain
  valid until expiry unless the signing key is rotated). The default
  `InMemoryRefreshTokenStore` works for single-process runs (logging a startup
  warning when `K_SERVICE` is set on Cloud Run); Cloud Run deployments that
  scale to zero (`--min-instances=0`) can opt into `FirestoreRefreshTokenStore`
  (`ADVOCU_MCP_REFRESH_STORE=firestore`), which uses Cloud Firestore's REST API
  over `httpx` + Google ADC with atomic read-write transactions and `expireAt`
  TTL timestamps. `ADVOCU_MCP_REFRESH_STORE=stateless` is rejected at startup
  while CIMD or DCR is enabled so OAuth 2.1 §4.3.1 reuse detection and `/revoke`
  cannot be silently disabled.
