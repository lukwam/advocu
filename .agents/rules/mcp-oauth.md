---
trigger: glob
globs: "src/advocu/mcp_auth.py, src/advocu/mcp_server.py, deploy/**, scripts/deploy-gcp.sh, Dockerfile"
paths:
  - "src/advocu/mcp_auth.py"
  - "src/advocu/mcp_server.py"
  - "deploy/**"
  - "scripts/deploy-gcp.sh"
  - "Dockerfile"
description: Security invariants for the hosted Streamable HTTP MCP server and its deploy files.
---

# Hosted MCP OAuth security invariants

Hosted OAuth 2.1 logic (authorization server, Google sign-in, CIMD, DCR, consent,
and refresh-token rotation) is delegated to `altissimo-mcp-auth` through
`src/advocu/mcp_auth.py` (`build_advocu_auth`). Keep these invariants enforced
and covered by integration tests in `tests/test_mcp.py`:

- Never log full email addresses, client secrets, Advocu tokens, Google OAuth secrets, signing keys, authorization codes, ID tokens, cookies, refresh token `jti`/full family IDs, Google ADC bearer tokens, or access/refresh tokens; log keyed `email_hash=` digests (and at most 8-char family prefixes) for auth outcomes.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_token_auth_methods_dual_secret_and_logging`.
- Rotate refresh tokens atomically via `RefreshTokenStore` (for both public and confidential clients; `ADVOCU_MCP_REFRESH_STORE=stateless` is rejected at startup while CIMD or DCR is enabled): presenting the immediately preceding `previous_jti` within the 60s reuse grace window succeeds without rotating again, while presenting any older token, `previous_jti` after the grace window, or a revoked family revokes the entire token family and rejects with `invalid_grant`; store failures fail closed with HTTP 503 (`temporarily_unavailable`), and `POST /revoke` revokes the token family. Authorization codes are AES-256-GCM sealed and single-use (replay revokes the family).
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_refresh_rotation_grace_window_store_outage_and_config`.
- Match redirect URIs against built-in presets, exact allowlisted URLs (`ADVOCU_MCP_ALLOWED_REDIRECT_URIS`), loopback callbacks, or path-boundary prefixes (`ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES`). Reject fragments, embedded credentials, literal or percent-encoded dot segments (`%2e`/`%2E`), and backslashes (`\`/`%5c`), and drop disallowed callbacks from mixed registration lists.
  Guarded by `tests/test_mcp.py::test_streamable_http_health_discovery_and_dcr_allowlist` and `tests/test_mcp.py::test_streamable_http_mixed_callbacks_exact_and_boundary_matching`.
- Never allow a whole host or shared relay origin in built-in defaults or deployment defaults; per-user relay callbacks must be configured as exact URLs through `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`.
- Enforce CIMD invariants whenever `ADVOCU_MCP_CIMD=true`: validate URL client IDs (`https` only, default port, non-empty path, no IP literals/userinfo/fragments, optional `ADVOCU_MCP_CIMD_ALLOWED_HOSTS`), reject non-public IPs and pin fetches to the validated IP (preserving `Host` and TLS SNI), require public-client auth (`none`) without logging document bodies, carry the verified client-ID host in the signed consent state, and display the loopback warning on the consent screen. Keep previously signed DCR client JWTs valid when `ADVOCU_MCP_DCR=false`, and refuse disabling both CIMD and DCR at startup.
  Guarded by `tests/test_mcp.py::test_streamable_http_cimd_discovery_flow_and_feature_flags`.
- Enforce `ADVOCU_MCP_ALLOWED_EMAILS` (with verified Google email) and optional `ADVOCU_MCP_ALLOWED_SUBS` at sign-in, on every Bearer access token, and on every refresh token exchange.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_google_sub_pinning_and_max_session_lifetime`.
- Preserve `auth_time` across token refreshes and cap total session lifetime at `ADVOCU_MCP_MAX_SESSION_DAYS`.
  Guarded by `tests/test_mcp.py::test_streamable_http_google_sub_pinning_and_max_session_lifetime`.
- Require per-client user consent with CSRF cookie verification, HTML-escaped client names, and anti-framing/no-store headers (`Content-Security-Policy` with `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `Cache-Control: no-store`), and bind the Google callback to the browser that approved consent via the sign-in cookie.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_consent_deny_xss_escaping_and_localhost_cookie`.
- Refuse `auth="none"` on non-loopback hosts, fail fast at startup if `ADVOCU_TOKEN` or required OAuth environment variables are missing or signing keys are invalid/too short (or both `ADVOCU_MCP_SIGNING_KEY` and `ADVOCU_MCP_SIGNING_KEYS` are set), and never fall back to `~/.config/advocu/config.ini` in HTTP mode.
  Guarded by `tests/test_mcp.py::test_streamable_http_startup_validation_loopback_none_and_cli_dispatch`, `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene`, and `tests/test_mcp.py::test_streamable_http_refresh_rotation_grace_window_store_outage_and_config`.
- Enforce DNS-rebinding `Host` header validation on `/mcp` while keeping `/health` reachable for probes without echoing request headers.
  Guarded by `tests/test_mcp.py::test_streamable_http_health_discovery_and_dcr_allowlist` and `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene`.
- Keep per-user deployment values (allowlisted emails, per-user callback URLs, GCP project IDs, service URLs, and secrets) in the deployer's own environment or Terraform variables, never in this repository.
