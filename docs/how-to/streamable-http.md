# Running over Streamable HTTP

By default `advocu-mcp` runs locally over `stdio`. It also supports stateless
**Streamable HTTP** (`POST /mcp`) protected by **Google sign-in** (OAuth 2.1
with PKCE `S256` and a single-owner email allowlist), plus an unauthenticated
`GET /health` endpoint.

Install the `server` extra to enable Google sign-in:

```bash
pip install "advocu[server]"
```

Each deployment is **single-owner**: the server calls Advocu using only its own
`ADVOCU_TOKEN` / `ADVOCU_COMMUNITY` environment variables (never reading
`~/.config/advocu/config.ini` and never accepting an Advocu token from a client
request) and admits only Google accounts listed in `ADVOCU_MCP_ALLOWED_EMAILS`.

```bash
# Single-owner remote HTTP server with Google sign-in (default --auth google)
ADVOCU_TOKEN="..." \
ADVOCU_MCP_BASE_URL="https://advocu-mcp.example.com" \
ADVOCU_MCP_GOOGLE_CLIENT_ID="..." \
ADVOCU_MCP_GOOGLE_CLIENT_SECRET="..." \
ADVOCU_MCP_SIGNING_KEY="$(openssl rand -hex 32)" \
ADVOCU_MCP_ALLOWED_EMAILS="you@example.com" \
advocu-mcp --transport streamable-http --host 0.0.0.0 --port 8080

# Local-only unauthenticated testing (refused unless --host is loopback)
ADVOCU_TOKEN="..." advocu-mcp --transport streamable-http --host 127.0.0.1 --port 8080 --auth none

# Verify health check
curl http://127.0.0.1:8080/health
```

## Configuration

- **Transport & bind:**
  - `--transport stdio|streamable-http` (`ADVOCU_MCP_TRANSPORT`, default `stdio`)
  - `--host` (`ADVOCU_MCP_HOST`, default `127.0.0.1`)
  - `--port` (`PORT` or `ADVOCU_MCP_PORT`, default `8080`)
  - `--auth google|none` (`ADVOCU_MCP_AUTH`, default `google`; `none` is refused off loopback)
- **Required for `--auth google`** (startup fails fast if any is missing or empty):
  - `ADVOCU_TOKEN` (Advocu Personal API token; optional `ADVOCU_COMMUNITY`, default `gde`)
  - `ADVOCU_MCP_BASE_URL` — public HTTPS URL (sets OAuth issuer, resource URL `/mcp`, Google callback `/oauth/google/callback`, and allowed `Host` for DNS-rebinding protection)
  - `ADVOCU_MCP_GOOGLE_CLIENT_ID` & `ADVOCU_MCP_GOOGLE_CLIENT_SECRET`
  - `ADVOCU_MCP_SIGNING_KEY` — signing secret (at least 32 UTF-8 bytes; HKDF-SHA256 derives purpose-separated signing and encryption subkeys), or `ADVOCU_MCP_SIGNING_KEYS` (comma-separated list for zero-downtime key rotation: the first key signs new tokens with a `kid` header and all keys verify existing tokens; set one or the other, not both)
  - `ADVOCU_MCP_ALLOWED_EMAILS` — comma-separated allowlist of verified Google emails (checked at sign-in, on every access token, and on every token refresh)
- **Optional:**
  - `ADVOCU_MCP_ALLOWED_SUBS` — comma-separated Google account IDs (ID token `sub` claims) pinned in addition to `ADVOCU_MCP_ALLOWED_EMAILS`. When unset, the server logs `subject=<id>` on approved sign-in so you can copy your account ID into this variable; once set, both email and `sub` must match on sign-in, access tokens, and refreshes (and `subject` is no longer logged).
  - `ADVOCU_MCP_MAX_SESSION_DAYS` — positive integer capping total session lifetime across refreshes (default `90` days), after which the client must sign in with Google again.
  - `ADVOCU_MCP_CIMD` — enable Client ID Metadata Documents (`true`/`false`, default `true`). When enabled, the server advertises `client_id_metadata_document_supported: true` and resolves `https://` URL client IDs with SSRF checks, DNS pinning, and bounded caching.
  - `ADVOCU_MCP_DCR` — keep Dynamic Client Registration (`POST /register`) enabled (`true`/`false`, default `true`). Setting `ADVOCU_MCP_DCR=false` removes `/register` and `registration_endpoint` while keeping existing signed DCR client IDs valid. Startup fails if both `ADVOCU_MCP_CIMD` and `ADVOCU_MCP_DCR` are `false`.
  - `ADVOCU_MCP_CIMD_ALLOWED_HOSTS` — optional comma-separated exact hostnames (empty by default, allowing any public host); when set, only CIMD client IDs on those hosts are fetched.
  - `ADVOCU_MCP_REFRESH_STORE` — persistence backend for rotating refresh token families and RFC 7009 `POST /revoke`: `memory` (default; single-process in-memory store), `firestore` (Cloud Firestore REST API using Google Cloud ADC; recommended on Cloud Run with `--min-instances=0` so sessions survive container cold starts), or `stateless` (disables server-side rotation reuse detection and `/revoke`).
  - `ADVOCU_MCP_FIRESTORE_PROJECT` — GCP project ID for `ADVOCU_MCP_REFRESH_STORE=firestore` (falls back to `GOOGLE_CLOUD_PROJECT`; startup fails fast if neither is set when `firestore` is enabled).
  - `ADVOCU_MCP_FIRESTORE_DATABASE` — Firestore database ID (default `(default)`).
  - `ADVOCU_MCP_FIRESTORE_COLLECTION` — Firestore collection name for refresh token families (default `advocu_refresh_families`). Documents include an `expireAt` RFC 3339 timestamp field for optional Firestore TTL cleanup.
  - `ADVOCU_MCP_ALLOWED_REDIRECT_URIS` — comma-separated exact HTTPS redirect URIs allowed during dynamic client registration and CIMD authorization (use this for shared relay hosts like the Gemini app's per-user `oauth-redirect.googleusercontent.com/r/...` callback; never allow the relay host as a prefix).
  - `ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES` — comma-separated extra HTTPS redirect prefixes (matched on path boundaries) allowed during dynamic client registration and CIMD authorization, in addition to the built-in callbacks (`claude.ai`, `claude.com`, `chatgpt.com/connector_platform_oauth_redirect`, `chatgpt.com/connector/oauth/*`, `antigravity.google/oauth-callback`, `antigravity.google.com/oauth/callback`, and loopback `http://localhost:*` / `http://127.0.0.1:*`).
    - **Why Claude, ChatGPT, and Antigravity callbacks are built in while Gemini's relay is not:** Claude's and ChatGPT's callbacks belong directly to the client and deliver the authorization code only to the connector of the user who initiated the flow, and Antigravity's callback displays the code only to the user who signed in (the per-client consent screen + Google sign-in allowlist is what stops anyone else from getting a code). By contrast, `oauth-redirect.googleusercontent.com` is a general Google OAuth relay that forwards to whichever project or connector the URL path names, so only the owner's exact per-user URL should ever be allowed.

### CIMD vs. DCR

Both Client ID Metadata Documents (`ADVOCU_MCP_CIMD=true`) and Dynamic Client
Registration (`ADVOCU_MCP_DCR=true`) are enabled by default, so CIMD-capable
clients (such as `claude.ai` and Claude Code) use URL client IDs while clients
that still rely on DCR continue to register through `/register`. Turn DCR off
with `ADVOCU_MCP_DCR=false` only once every MCP client you use supports CIMD,
or pin accepted CIMD hosts with `ADVOCU_MCP_CIMD_ALLOWED_HOSTS`. See
[Architecture — Hosted MCP OAuth: CIMD and DCR](../explanation/architecture.md#hosted-mcp-oauth-cimd-and-dcr)
for the trust model and loopback callback details.

## Manual OAuth Client Fallback

If an MCP client cannot complete automatic dynamic client registration and asks
you to paste a **Client ID** and **Client Secret**, register one against your
hosted server with the CLI helper:

```bash
advocu mcp register-client \
  --url https://<your-service-url>/mcp \
  --redirect-uri "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>" \
  --client-name "Gemini" \
  --auth-method client_secret_post
```

Or with `curl` directly:

```bash
curl -fsS -X POST "https://<your-service-url>/register" \
  -H "Content-Type: application/json" \
  -d '{
    "client_name": "Gemini",
    "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<your-id>"],
    "token_endpoint_auth_method": "client_secret_post",
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"]
  }'
```

The callback URL must still be allowed by `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`
(or built in). Treat the returned `client_secret` like a password.

## Stateless Trade-Offs & Security

- **Per-client consent screen:** before redirecting to Google, `/authorize`
  renders a server-hosted consent page (`/oauth/consent`) showing the
  requesting client's name and callback host, protected by an `HttpOnly`
  `SameSite=Lax` CSRF cookie (`__Host-advocu_mcp_consent` on HTTPS) and
  anti-clickjacking headers (`Content-Security-Policy` with
  `frame-ancestors 'none'` and `script-src 'none'`, `X-Frame-Options: DENY`).
  Approving sets a short-lived `HttpOnly` sign-in cookie
  (`__Host-advocu_mcp_signin` on HTTPS) whose hash is bound into the Google
  OAuth state (along with upstream PKCE `S256` and OIDC `nonce`) so an approved
  link only completes in the browser that approved it.
- **JWTs, sealed codes, refresh rotation, and `/revoke`:** client IDs,
  consent/OAuth state, access tokens (1 hour), and refresh tokens (30 days) are
  signed with purpose-separated HKDF subkeys derived from
  `ADVOCU_MCP_SIGNING_KEY` (or `ADVOCU_MCP_SIGNING_KEYS` for zero-downtime key
  rotation); authorization codes (5 min) are AES-256-GCM sealed and single-use
  (replaying a code revokes its token family). Refresh tokens carry `auth_time`
  so sessions cannot renew beyond `ADVOCU_MCP_MAX_SESSION_DAYS` (default 90
  days). With `memory` or `firestore` refresh stores, every refresh atomically
  rotates the refresh token `jti` in `RefreshTokenStore` with a 60-second grace
  window on the immediately preceding token for concurrent refreshes or retried
  responses; replaying an older token (or the previous token after the 60-second
  window) revokes the entire token family and forces a fresh Google sign-in, and
  clients can sign out cleanly via RFC 7009 `POST /revoke`. Every access token
  and refresh re-checks `ADVOCU_MCP_ALLOWED_EMAILS` (and
  `ADVOCU_MCP_ALLOWED_SUBS` when set); rotating `ADVOCU_MCP_SIGNING_KEY`
  immediately signs out every client. Auth logs record a 12-character keyed
  HMAC (`email_hash=`) rather than full emails—run
  `ADVOCU_MCP_SIGNING_KEY=... advocu mcp email-id you@example.com` locally to
  compute your hash when inspecting logs.
- **In-process rate limiting:** the 30 req/min Advocu limiter runs in-process
  and is accurate only with a single instance (`--max-instances=1` in Cloud Run).
  See [Deploying to Google Cloud Run](deploy-gcp.md) for the full production
  setup.

## Local Testing

### Local Python Process (`--auth none`, Loopback Only)

```bash
ADVOCU_TOKEN="your-advocu-token" \
  advocu-mcp --transport streamable-http --host 127.0.0.1 --port 8080 --auth none
curl http://127.0.0.1:8080/health
```

Inspect tools, resources, and prompts interactively with the MCP Inspector
pointing at `http://127.0.0.1:8080/mcp`:

```bash
npx @modelcontextprotocol/inspector
```

### Local Docker Build & Run

```bash
docker build -t advocu-mcp .

docker run --rm -p 127.0.0.1:8080:8080 \
  -e ADVOCU_TOKEN="test-token" \
  -e ADVOCU_MCP_BASE_URL="http://localhost:8080" \
  -e ADVOCU_MCP_GOOGLE_CLIENT_ID="test-client.apps.googleusercontent.com" \
  -e ADVOCU_MCP_GOOGLE_CLIENT_SECRET="test-secret" \
  -e ADVOCU_MCP_SIGNING_KEY="$(openssl rand -hex 32)" \
  -e ADVOCU_MCP_ALLOWED_EMAILS="you@example.com" \
  advocu-mcp
```
