"""Stateless OAuth 2.1 authorization server with Google sign-in for ``advocu-mcp``.

Requires the ``server`` extra::

    pip install "advocu[server] @ git+https://github.com/lukwam/advocu.git"

Each deployment is single-owner: Google handles login, only emails listed in
``ADVOCU_MCP_ALLOWED_EMAILS`` are admitted (checked at sign-in and at every
refresh), and all OAuth artifacts (client IDs, state, authorization codes,
access tokens, and refresh tokens) are stateless HS256 JWTs signed with
``ADVOCU_MCP_SIGNING_KEY``.

Trade-offs of stateless JWTs:
- Access and refresh tokens cannot be revoked individually before expiry
  (1 hour for access tokens; 30 days for refresh tokens, with allowlist
  re-checks on every refresh).
- Rotating ``ADVOCU_MCP_SIGNING_KEY`` immediately signs out every client and
  invalidates all dynamic client registrations.
"""

import hashlib
import hmac
import logging
import os
import secrets
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode
from urllib.parse import urlparse

import anyio
import httpx
from pydantic import AnyUrl
from pydantic import TypeAdapter

try:
    import jwt
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token
    from mcp.server.auth.provider import AccessToken
    from mcp.server.auth.provider import AuthorizationCode
    from mcp.server.auth.provider import AuthorizationParams
    from mcp.server.auth.provider import AuthorizeError
    from mcp.server.auth.provider import OAuthAuthorizationServerProvider
    from mcp.server.auth.provider import RefreshToken
    from mcp.server.auth.provider import RegistrationError
    from mcp.server.auth.provider import TokenError
    from mcp.server.auth.provider import construct_redirect_uri
    from mcp.server.auth.settings import AuthSettings
    from mcp.server.auth.settings import ClientRegistrationOptions
    from mcp.server.auth.settings import RevocationOptions
    from mcp.shared.auth import OAuthClientInformationFull
    from mcp.shared.auth import OAuthToken
    from starlette.requests import Request as StarletteRequest
    from starlette.responses import JSONResponse
    from starlette.responses import RedirectResponse
    from starlette.responses import Response
except ImportError as err:  # pragma: no cover
    raise ImportError(
        "Google sign-in for advocu-mcp requires the server extra. Install it with: "
        'pip install "advocu[server] @ git+https://github.com/lukwam/advocu.git"',
        name=err.name,
    ) from err

logger = logging.getLogger("advocu.mcp_auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALLBACK_PATH = "/oauth/google/callback"

DEFAULT_ALLOWED_REDIRECT_URIS: tuple[str, ...] = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)

STATE_TTL_SECONDS = 600
AUTH_CODE_TTL_SECONDS = 300
ACCESS_TOKEN_TTL_SECONDS = 3600
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600
MIN_SIGNING_KEY_BYTES = 32

_JWT_ALG = "HS256"
_TYP_CLIENT = "advocu_client"
_TYP_STATE = "advocu_state"
_TYP_CODE = "advocu_code"
_TYP_ACCESS = "advocu_access"
_TYP_REFRESH = "advocu_refresh"

_ANY_URL_ADAPTER: TypeAdapter[AnyUrl] = TypeAdapter(AnyUrl)

GoogleIdTokenVerifier = Callable[[str, str], Mapping[str, Any]]


def _normalize_base_url(raw: str) -> str:
    cleaned = raw.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid ADVOCU_MCP_BASE_URL {raw!r}: expected an https:// URL (or http://localhost)")
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(f"ADVOCU_MCP_BASE_URL must use https:// (got {raw!r}); http:// is only allowed on loopback")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"ADVOCU_MCP_BASE_URL must not contain query parameters, fragments, or credentials: {raw!r}")
    return cleaned


def _parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _validate_redirect_prefix(prefix: str) -> str:
    parsed = urlparse(prefix)
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Invalid redirect prefix {prefix!r}: fragments and credentials are not allowed")
    if parsed.scheme == "https" and parsed.netloc:
        return prefix
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        return prefix
    raise ValueError(f"Invalid redirect prefix {prefix!r}: must use https:// (or http://localhost / http://127.0.0.1)")


def is_allowed_redirect_uri(uri: str, extra_prefixes: Sequence[str] = ()) -> bool:
    """Return True if ``uri`` is permitted for dynamic client registration and authorization."""
    parsed = urlparse(uri)
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        return False

    if uri in DEFAULT_ALLOWED_REDIRECT_URIS:
        return True

    # Loopback callbacks (Claude Code and other local desktop/CLI clients).
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        try:
            _ = parsed.port
        except ValueError:
            return False
        return True

    for prefix in extra_prefixes:
        pref_parsed = urlparse(prefix)
        if parsed.scheme != pref_parsed.scheme or parsed.netloc.lower() != pref_parsed.netloc.lower():
            continue
        pref_path = pref_parsed.path
        uri_path = parsed.path
        if not pref_path or pref_path == "/":
            return True
        if pref_path.endswith("/"):
            if uri_path.startswith(pref_path):
                return True
        elif uri_path == pref_path or uri_path.startswith(pref_path + "/"):
            return True

    return False


def verify_google_id_token_default(raw_id_token: str, google_client_id: str) -> Mapping[str, Any]:
    """Verify a Google ID token signature, issuer, audience, and expiry via ``google-auth``."""
    claims: Mapping[str, Any] = google_id_token.verify_oauth2_token(
        raw_id_token,
        google_requests.Request(),
        audience=google_client_id,
    )
    issuer = claims.get("iss")
    if issuer not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("Unexpected Google ID token issuer")
    return claims


@dataclass(frozen=True)
class GoogleAuthConfig:
    """Validated configuration for Google sign-in OAuth mode."""

    base_url: str
    google_client_id: str
    google_client_secret: str
    signing_key: str
    allowed_emails: frozenset[str]
    extra_redirect_prefixes: tuple[str, ...] = ()

    @property
    def resource_server_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def google_callback_url(self) -> str:
        return f"{self.base_url}{GOOGLE_CALLBACK_PATH}"

    @classmethod
    def from_env(
        cls,
        *,
        base_url: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> "GoogleAuthConfig":
        """Build and validate config from environment variables, failing fast if incomplete."""
        source = os.environ if env is None else env
        missing: list[str] = []

        raw_base = base_url if base_url is not None else source.get("ADVOCU_MCP_BASE_URL", "")
        if not raw_base.strip():
            missing.append("ADVOCU_MCP_BASE_URL")

        client_id = source.get("ADVOCU_MCP_GOOGLE_CLIENT_ID", "").strip()
        if not client_id:
            missing.append("ADVOCU_MCP_GOOGLE_CLIENT_ID")

        client_secret = source.get("ADVOCU_MCP_GOOGLE_CLIENT_SECRET", "").strip()
        if not client_secret:
            missing.append("ADVOCU_MCP_GOOGLE_CLIENT_SECRET")

        signing_key = source.get("ADVOCU_MCP_SIGNING_KEY", "").strip()
        if not signing_key:
            missing.append("ADVOCU_MCP_SIGNING_KEY")

        raw_emails = source.get("ADVOCU_MCP_ALLOWED_EMAILS", "")
        emails = frozenset(e.lower() for e in _parse_csv(raw_emails))
        if not emails:
            missing.append("ADVOCU_MCP_ALLOWED_EMAILS")

        if missing:
            raise ValueError(
                "Missing required configuration for --auth google: "
                + ", ".join(missing)
                + ". Set these environment variables (or use --auth none on loopback for local testing)."
            )

        if len(signing_key.encode("utf-8")) < MIN_SIGNING_KEY_BYTES:
            raise ValueError(
                f"ADVOCU_MCP_SIGNING_KEY must be at least {MIN_SIGNING_KEY_BYTES} bytes "
                "(for example: openssl rand -hex 32)."
            )

        normalized_base = _normalize_base_url(raw_base)
        extra_prefixes = tuple(
            _validate_redirect_prefix(p) for p in _parse_csv(source.get("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES"))
        )
        return cls(
            base_url=normalized_base,
            google_client_id=client_id,
            google_client_secret=client_secret,
            signing_key=signing_key,
            allowed_emails=emails,
            extra_redirect_prefixes=extra_prefixes,
        )


def build_auth_settings(config: GoogleAuthConfig) -> AuthSettings:
    """Build MCP SDK ``AuthSettings`` for the single-owner Google OAuth server."""
    # Pass raw strings to model_validate so AuthSettings' url_preserve_empty_path=True keeps
    # the canonical path-less issuer_url without a trailing slash (RFC 8414 exact match).
    return AuthSettings.model_validate(
        {
            "issuer_url": config.base_url,
            "resource_server_url": config.resource_server_url,
            "validate_token_resource": True,
            "client_registration_options": ClientRegistrationOptions(enabled=True),
            "revocation_options": RevocationOptions(enabled=False),
        }
    )


class GoogleOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """Stateless single-owner OAuth 2.1 authorization server backed by Google sign-in."""

    def __init__(
        self,
        config: GoogleAuthConfig,
        *,
        verify_google_id_token: GoogleIdTokenVerifier | None = None,
    ) -> None:
        self.config = config
        self._verify_google_id_token = verify_google_id_token or verify_google_id_token_default

    def is_email_allowed(self, email: str | None) -> bool:
        """Return True if ``email`` is in the configured allowlist (case-insensitive)."""
        if not email:
            return False
        return email.strip().lower() in self.config.allowed_emails

    def _derive_client_secret(self, client_id: str) -> str:
        return hmac.new(
            self.config.signing_key.encode("utf-8"),
            b"advocu-mcp-client-secret:" + client_id.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _encode_jwt(
        self,
        payload: dict[str, Any],
        *,
        typ: str,
        ttl_seconds: int | None = None,
        audience: str | None = None,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            **payload,
            "iss": self.config.base_url,
            "typ": typ,
            "iat": now,
            "jti": secrets.token_urlsafe(24),
        }
        if ttl_seconds is not None:
            claims["exp"] = now + ttl_seconds
        if audience is not None:
            claims["aud"] = audience
        return jwt.encode(claims, self.config.signing_key, algorithm=_JWT_ALG)

    def _decode_jwt(
        self,
        token: str,
        *,
        expected_typ: str,
        audience: str | None = None,
        require_exp: bool = True,
    ) -> dict[str, Any] | None:
        required_claims = ["iss", "typ", "iat", "exp"] if require_exp else ["iss", "typ", "iat"]
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self.config.signing_key,
                algorithms=[_JWT_ALG],
                issuer=self.config.base_url,
                audience=audience,
                options={"require": required_claims, "verify_aud": audience is not None},
            )
        except jwt.PyJWTError:
            return None
        if claims.get("typ") != expected_typ:
            return None
        return claims

    def _validate_resource(self, resource: str | None) -> str:
        expected = self.config.resource_server_url.rstrip("/")
        if resource is not None and resource.rstrip("/") != expected:
            raise AuthorizeError(
                error="invalid_target",
                error_description="Requested resource does not match this MCP server",
            )
        return self.config.resource_server_url

    # --- OAuthAuthorizationServerProvider methods ---

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = list(client_info.redirect_uris or [])
        if not uris:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="At least one redirect_uri is required",
            )
        for uri in uris:
            if not is_allowed_redirect_uri(str(uri), self.config.extra_redirect_prefixes):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=f"Redirect URI is not permitted by this server: {uri}",
                )

        client_jwt = self._encode_jwt(
            {
                "redirect_uris": [str(u) for u in uris],
                "token_endpoint_auth_method": client_info.token_endpoint_auth_method,
                "grant_types": list(client_info.grant_types),
                "response_types": list(client_info.response_types),
                "scope": client_info.scope,
                "client_name": client_info.client_name,
            },
            typ=_TYP_CLIENT,
            ttl_seconds=None,
        )
        client_info.client_id = client_jwt
        if client_info.token_endpoint_auth_method != "none":
            client_info.client_secret = self._derive_client_secret(client_jwt)
            client_info.client_secret_expires_at = 0
        else:
            client_info.client_secret = None
            client_info.client_secret_expires_at = None

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        claims = self._decode_jwt(client_id, expected_typ=_TYP_CLIENT, require_exp=False)
        if claims is None:
            return None

        raw_uris = claims.get("redirect_uris")
        if not isinstance(raw_uris, list) or not raw_uris:
            return None
        if not all(
            isinstance(u, str) and is_allowed_redirect_uri(u, self.config.extra_redirect_prefixes) for u in raw_uris
        ):
            return None

        auth_method = claims.get("token_endpoint_auth_method") or "client_secret_post"
        secret = self._derive_client_secret(client_id) if auth_method != "none" else None
        secret_expires = 0 if secret is not None else None
        return OAuthClientInformationFull.model_validate(
            {
                "client_id": client_id,
                "client_id_issued_at": int(claims["iat"]),
                "client_secret": secret,
                "client_secret_expires_at": secret_expires,
                "redirect_uris": raw_uris,
                "token_endpoint_auth_method": auth_method,
                "grant_types": claims.get("grant_types", ["authorization_code", "refresh_token"]),
                "response_types": claims.get("response_types", ["code"]),
                "scope": claims.get("scope"),
                "client_name": claims.get("client_name"),
            }
        )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        redirect_str = str(params.redirect_uri)
        if not is_allowed_redirect_uri(redirect_str, self.config.extra_redirect_prefixes):
            raise AuthorizeError(
                error="invalid_request",
                error_description="Redirect URI is not permitted by this server",
            )
        resource = self._validate_resource(params.resource)

        state_jwt = self._encode_jwt(
            {
                "client_id": client.client_id,
                "redirect_uri": redirect_str,
                "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                "code_challenge": params.code_challenge,
                "client_state": params.state,
                "scopes": list(params.scopes or []),
                "resource": resource,
            },
            typ=_TYP_STATE,
            ttl_seconds=STATE_TTL_SECONDS,
        )
        query = urlencode(
            {
                "client_id": self.config.google_client_id,
                "redirect_uri": self.config.google_callback_url,
                "response_type": "code",
                "scope": "openid email",
                "state": state_jwt,
                "prompt": "select_account",
            }
        )
        return f"{GOOGLE_AUTH_URL}?{query}"

    async def handle_google_callback(self, request: StarletteRequest) -> Response:
        """Exchange Google's authorization code, verify email allowlist, and redirect back to the client."""
        raw_state = request.query_params.get("state")
        if not raw_state:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Missing OAuth state"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        state_claims = self._decode_jwt(raw_state, expected_typ=_TYP_STATE, require_exp=True)
        if state_claims is None:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid or expired OAuth state"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        redirect_uri = state_claims.get("redirect_uri")
        client_id = state_claims.get("client_id")
        client_state = state_claims.get("client_state")
        if (
            not isinstance(redirect_uri, str)
            or not isinstance(client_id, str)
            or not is_allowed_redirect_uri(redirect_uri, self.config.extra_redirect_prefixes)
        ):
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid redirect_uri in OAuth state"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        google_error = request.query_params.get("error")
        google_code = request.query_params.get("code")
        if google_error or not google_code:
            logger.warning("Google sign-in did not complete (provider returned error or no code)")
            target = construct_redirect_uri(
                redirect_uri,
                error="access_denied",
                error_description="Google sign-in was cancelled or failed",
                state=client_state if isinstance(client_state, str) else None,
            )
            return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})

        try:
            async with httpx.AsyncClient(timeout=15.0) as http:
                token_resp = await http.post(
                    GOOGLE_TOKEN_URL,
                    data={
                        "code": google_code,
                        "client_id": self.config.google_client_id,
                        "client_secret": self.config.google_client_secret,
                        "redirect_uri": self.config.google_callback_url,
                        "grant_type": "authorization_code",
                    },
                    headers={"Accept": "application/json"},
                )
            if token_resp.status_code != 200:
                logger.warning("Google token exchange failed with HTTP %d", token_resp.status_code)
                target = construct_redirect_uri(
                    redirect_uri,
                    error="server_error",
                    error_description="Failed to complete Google sign-in",
                    state=client_state if isinstance(client_state, str) else None,
                )
                return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})
            token_data = token_resp.json()
            raw_id_token = token_data.get("id_token")
            if not isinstance(raw_id_token, str) or not raw_id_token:
                raise ValueError("Google response did not include an id_token")
            id_claims = await anyio.to_thread.run_sync(
                self._verify_google_id_token,
                raw_id_token,
                self.config.google_client_id,
            )
        except Exception:  # noqa: BLE001 - never leak upstream token payloads or secrets
            logger.warning("Google ID token verification failed")
            target = construct_redirect_uri(
                redirect_uri,
                error="server_error",
                error_description="Failed to verify Google identity",
                state=client_state if isinstance(client_state, str) else None,
            )
            return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})

        email = id_claims.get("email")
        email_verified = id_claims.get("email_verified")
        normalized_email = email.strip().lower() if isinstance(email, str) else ""

        if email_verified is not True or not self.is_email_allowed(normalized_email):
            logger.warning("Sign-in denied for email=%s", normalized_email or "<missing>")
            target = construct_redirect_uri(
                redirect_uri,
                error="access_denied",
                error_description="This Google account is not authorized for this server",
                state=client_state if isinstance(client_state, str) else None,
            )
            return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})

        logger.info("Sign-in approved for email=%s", normalized_email)
        auth_code_jwt = self._encode_jwt(
            {
                "client_id": client_id,
                "sub": normalized_email,
                "code_challenge": state_claims["code_challenge"],
                "redirect_uri": redirect_uri,
                "redirect_uri_provided_explicitly": bool(state_claims.get("redirect_uri_provided_explicitly", True)),
                "scopes": list(state_claims.get("scopes") or []),
                "resource": state_claims.get("resource") or self.config.resource_server_url,
            },
            typ=_TYP_CODE,
            ttl_seconds=AUTH_CODE_TTL_SECONDS,
        )
        target = construct_redirect_uri(
            redirect_uri,
            code=auth_code_jwt,
            state=client_state if isinstance(client_state, str) else None,
        )
        return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: str,
    ) -> AuthorizationCode | None:
        claims = self._decode_jwt(authorization_code, expected_typ=_TYP_CODE, require_exp=True)
        if claims is None or claims.get("client_id") != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=list(claims.get("scopes") or []),
            expires_at=float(claims["exp"]),
            client_id=client.client_id,
            code_challenge=str(claims["code_challenge"]),
            redirect_uri=_ANY_URL_ADAPTER.validate_python(claims["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(claims.get("redirect_uri_provided_explicitly", True)),
            resource=claims.get("resource"),
            subject=claims.get("sub"),
        )

    def _mint_tokens(
        self,
        *,
        client_id: str,
        email: str,
        scopes: list[str],
        resource: str | None,
    ) -> OAuthToken:
        target_resource = resource or self.config.resource_server_url
        access_jwt = self._encode_jwt(
            {
                "client_id": client_id,
                "sub": email,
                "scopes": scopes,
                "resource": target_resource,
            },
            typ=_TYP_ACCESS,
            ttl_seconds=ACCESS_TOKEN_TTL_SECONDS,
            audience=target_resource,
        )
        refresh_jwt = self._encode_jwt(
            {
                "client_id": client_id,
                "sub": email,
                "scopes": scopes,
                "resource": target_resource,
            },
            typ=_TYP_REFRESH,
            ttl_seconds=REFRESH_TOKEN_TTL_SECONDS,
        )
        return OAuthToken(
            access_token=access_jwt,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh_jwt,
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        email = authorization_code.subject
        if not self.is_email_allowed(email):
            logger.warning("Code exchange denied for email=%s", email or "<missing>")
            raise TokenError(error="invalid_grant", error_description="Account is not authorized")
        assert email is not None
        return self._mint_tokens(
            client_id=client.client_id,
            email=email,
            scopes=list(authorization_code.scopes),
            resource=authorization_code.resource,
        )

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:
        claims = self._decode_jwt(refresh_token, expected_typ=_TYP_REFRESH, require_exp=True)
        if claims is None or claims.get("client_id") != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=list(claims.get("scopes") or []),
            expires_at=int(claims["exp"]),
            resource=claims.get("resource"),
            subject=claims.get("sub"),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        email = refresh_token.subject
        if not self.is_email_allowed(email):
            logger.warning("Token refresh denied for email=%s", email or "<missing>")
            raise TokenError(error="invalid_grant", error_description="Account is no longer authorized")
        assert email is not None
        logger.info("Token refreshed for email=%s", email)
        return self._mint_tokens(
            client_id=client.client_id,
            email=email,
            scopes=list(scopes),
            resource=refresh_token.resource,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        claims = self._decode_jwt(
            token,
            expected_typ=_TYP_ACCESS,
            audience=self.config.resource_server_url,
            require_exp=True,
        )
        if claims is None:
            return None
        client_id = claims.get("client_id")
        email = claims.get("sub")
        if not isinstance(client_id, str) or not isinstance(email, str):
            return None
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=list(claims.get("scopes") or []),
            expires_at=int(claims["exp"]),
            resource=claims.get("resource"),
            subject=email,
            claims={"iss": claims["iss"]},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        # Stateless JWTs cannot be revoked individually before expiry.
        return None
