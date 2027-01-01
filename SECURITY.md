# Security Policy

## Supported Versions

Security fixes are applied to the latest code on `main` and the latest release.

| Version | Supported |
| --- | --- |
| Latest release / `main` | Yes |

## Scope

This security policy covers all components shipped in this repository:

- Python client library (`advocu`, sync and async)
- Command-line tool (`advocu`, the `cli` extra)
- Local stdio MCP server and bundled MCP Apps UI views (`advocu-mcp`,
  `src/advocu/ui/`, `ui/`, the `mcp` extra)
- Hosted Streamable HTTP MCP server and OAuth 2.1 Google sign-in layer
  (`src/advocu/mcp_auth.py`, the `server` extra)
- Cloud Run deployment artifacts (`Dockerfile`, `scripts/deploy-gcp.sh`,
  `deploy/terraform/`)

Vulnerabilities in Advocu's own website, portal, or Personal API are out of
scope here — please report those directly to Advocu.

## Reporting a Vulnerability

**Do not open a public GitHub issue for security vulnerabilities.**

Please report vulnerabilities privately using
[GitHub Private Vulnerability Reporting](https://github.com/lukwam/advocu/security/advisories/new).
If private reporting is unavailable, email the maintainer at `lukwam@gmail.com`.

When reporting, please include:

- Affected component(s) and version or commit SHA
- Reproduction steps or proof of concept
- Potential impact and any suggested remediation

**Never include real Advocu Personal API tokens, Google OAuth client secrets,
JWT signing keys, or private Advocu activity data in a report.**

## Response Process

This is an unofficial, independently maintained project. You can expect an
acknowledgement within 5 days, after which we will work with you to verify the
issue, prepare a fix, and coordinate disclosure.
