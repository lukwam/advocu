"""Google sign-in OAuth 2.1 integration for hosted ``advocu-mcp``.

Requires the ``server`` extra::

    pip install "advocu[server]"

Delegates OAuth 2.1 authorization server logic, CIMD, DCR, per-client consent,
and refresh-token rotation to ``altissimo-mcp-auth`` with Advocu's
``ADVOCU_MCP_*`` environment variable prefix and defaults.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from collections.abc import Mapping
from typing import Any

import httpx

try:
    from altissimo.mcp_auth import FirestoreRefreshTokenStore
    from altissimo.mcp_auth import GoogleIdentityProvider
    from altissimo.mcp_auth import InMemoryRefreshTokenStore
    from altissimo.mcp_auth import MCPAuth
    from altissimo.mcp_auth import RefreshTokenStore
    from altissimo.mcp_auth import RefreshTokenStoreError
    from altissimo.mcp_auth import StatelessRefreshTokenStore
    from altissimo.mcp_auth import email_log_id
    from altissimo.mcp_auth.cimd import HostResolver
    from altissimo.mcp_auth.google import GOOGLE_TOKEN_URL
    from altissimo.mcp_auth.google import GoogleIdTokenVerifier
except ImportError as err:  # pragma: no cover
    raise ImportError(
        'Google sign-in for advocu-mcp requires the server extra. Install it with: pip install "advocu[server]"',
        name=err.name,
    ) from err

logger = logging.getLogger("advocu.mcp_auth")

ADVOCU_ENV_PREFIX = "ADVOCU_MCP_"
ADVOCU_SERVER_NAME = "Advocu MCP"
ADVOCU_FIRESTORE_COLLECTION = "advocu_refresh_families"

__all__ = [
    "ADVOCU_ENV_PREFIX",
    "ADVOCU_FIRESTORE_COLLECTION",
    "ADVOCU_SERVER_NAME",
    "GOOGLE_TOKEN_URL",
    "FirestoreRefreshTokenStore",
    "GoogleIdentityProvider",
    "InMemoryRefreshTokenStore",
    "MCPAuth",
    "RefreshTokenStore",
    "RefreshTokenStoreError",
    "StatelessRefreshTokenStore",
    "build_advocu_auth",
    "email_log_id",
]


def build_advocu_auth(
    *,
    base_url: str | None = None,
    env: Mapping[str, str] | None = None,
    identity_provider: Any | None = None,
    verify_google_id_token: GoogleIdTokenVerifier | None = None,
    google_transport: httpx.AsyncBaseTransport | None = None,
    refresh_store: RefreshTokenStore | None = None,
    cimd_resolver: HostResolver | None = None,
    cimd_transport: httpx.AsyncBaseTransport | None = None,
    cimd_clock: Callable[[], float] | None = None,
    clock: Callable[[], float] | None = None,
    mcp_path: str = "/mcp",
) -> MCPAuth:
    """Build ``MCPAuth`` for hosted ``advocu-mcp`` from ``ADVOCU_MCP_*`` environment variables.

    Defaults ``ADVOCU_MCP_REFRESH_STORE`` to ``"memory"`` when unset so single-owner
    deployments work without Firestore, while logging a startup warning on Cloud Run
    (``K_SERVICE`` set) recommending ``ADVOCU_MCP_REFRESH_STORE=firestore``.

    Raises:
        ValueError: if required environment variables are missing or invalid.
    """
    source = dict(os.environ if env is None else env)
    raw_store = source.get(f"{ADVOCU_ENV_PREFIX}REFRESH_STORE", "").strip().lower()
    if refresh_store is None and not raw_store:
        source[f"{ADVOCU_ENV_PREFIX}REFRESH_STORE"] = "memory"

    resolved_provider = identity_provider
    if resolved_provider is None and (verify_google_id_token is not None or google_transport is not None):
        client_id = source.get(f"{ADVOCU_ENV_PREFIX}GOOGLE_CLIENT_ID", "").strip()
        client_secret = source.get(f"{ADVOCU_ENV_PREFIX}GOOGLE_CLIENT_SECRET", "").strip()
        if client_id and client_secret:
            resolved_provider = GoogleIdentityProvider(
                client_id=client_id,
                client_secret=client_secret,
                verify_id_token=verify_google_id_token,
                transport=google_transport,
            )

    auth = MCPAuth.from_env(
        prefix=ADVOCU_ENV_PREFIX,
        base_url=base_url,
        env=source,
        server_name=ADVOCU_SERVER_NAME,
        default_firestore_collection=ADVOCU_FIRESTORE_COLLECTION,
        identity_provider=resolved_provider,
        refresh_store=refresh_store,
        allow_ephemeral_refresh_store=True,
        allow_stateless_public_refresh=True,
        cookie_prefix="advocu_mcp",
        mcp_path=mcp_path,
        cimd_resolver=cimd_resolver,
        cimd_transport=cimd_transport,
        cimd_clock=cimd_clock,
        clock=clock,
    )

    if refresh_store is None and isinstance(auth.refresh_store, InMemoryRefreshTokenStore):
        if source.get("K_SERVICE", "").strip():
            logger.warning(
                "Running on Cloud Run with the in-memory refresh token store; sessions "
                "will not survive cold starts or redeploys. Set ADVOCU_MCP_REFRESH_STORE=firestore "
                "to persist rotating refresh tokens across restarts."
            )

    return auth
