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

- Never log full email addresses, client secrets, Advocu tokens, Google OAuth secrets, signing keys, authorization codes, ID tokens, cookies, or access/refresh tokens; log keyed `email_hash=` digests for auth outcomes.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene`, `tests/test_mcp.py::test_streamable_http_mixed_callbacks_exact_and_boundary_matching`, and `tests/test_mcp.py::test_streamable_http_token_auth_methods_dual_secret_and_logging`.
- Match redirect URIs against exact allowlisted URLs (`DEFAULT_ALLOWED_REDIRECT_URIS` and `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`), loopback callbacks, or path-boundary prefixes (`DEFAULT_ALLOWED_REDIRECT_PREFIXES` and `ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES`). Reject fragments, embedded credentials, literal or percent-encoded dot segments (`%2e`/`%2E`), and backslashes (`\`/`%5c`), and drop disallowed callbacks from mixed registration lists.
  Guarded by `tests/test_mcp.py::test_streamable_http_health_discovery_and_dcr_allowlist`, `tests/test_mcp.py::test_streamable_http_mixed_callbacks_exact_and_boundary_matching`, and `tests/test_mcp.py::test_redirect_uri_normalization_rejects_encoded_dots_and_backslashes`.
- Never allow a whole host or shared relay origin in `DEFAULT_ALLOWED_REDIRECT_PREFIXES` or in deployment defaults; per-user relay callbacks must be configured as exact URLs through `ADVOCU_MCP_ALLOWED_REDIRECT_URIS`.
- Enforce `ADVOCU_MCP_ALLOWED_EMAILS` (with verified Google email) and optional `ADVOCU_MCP_ALLOWED_SUBS` at sign-in, on every Bearer access token, and on every refresh token exchange.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_google_sub_pinning`.
- Preserve `auth_time` across token refreshes and cap total stateless session lifetime at `ADVOCU_MCP_MAX_SESSION_DAYS` (clamping refresh `exp` and rejecting expired sessions).
  Guarded by `tests/test_mcp.py::test_streamable_http_max_session_lifetime_caps_refresh`.
- Require per-client user consent with CSRF cookie verification, HTML-escaped client names, and anti-framing/no-store headers (`Content-Security-Policy: frame-ancestors 'none'`, `X-Frame-Options: DENY`, `Cache-Control: no-store`), and bind the Google callback to the browser that approved consent via the sign-in cookie.
  Guarded by `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene` and `tests/test_mcp.py::test_streamable_http_consent_deny_xss_escaping_and_localhost_cookie`.
- Refuse `auth="none"` on non-loopback hosts, fail fast at startup if `ADVOCU_TOKEN` or required OAuth environment variables are missing or the signing key is shorter than `MIN_SIGNING_KEY_BYTES`, and never fall back to `~/.config/advocu/config.ini` in HTTP mode.
  Guarded by `tests/test_mcp.py::test_streamable_http_startup_validation_loopback_none_and_cli_dispatch` and `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene`.
- Enforce DNS-rebinding `Host` header validation on `/mcp` while keeping `/health` reachable for probes without echoing request headers.
  Guarded by `tests/test_mcp.py::test_streamable_http_health_discovery_and_dcr_allowlist` and `tests/test_mcp.py::test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene`.
- Keep per-user deployment values (allowlisted emails, per-user callback URLs, GCP project IDs, service URLs, and secrets) in the deployer's own environment or Terraform variables, never in this repository.
