"""OAuth 2.1 authorization server with Google sign-in for ``advocu-mcp``.

Requires the ``server`` extra::

    pip install "advocu[server]"

Each deployment is single-owner: Google handles login, only emails listed in
``ADVOCU_MCP_ALLOWED_EMAILS`` (and optionally Google account IDs in
``ADVOCU_MCP_ALLOWED_SUBS``) are admitted (checked at sign-in, on every access
token, and at every refresh), and OAuth artifacts (client IDs, state,
authorization codes, access tokens, and refresh tokens) are HS256 JWTs signed
with ``ADVOCU_MCP_SIGNING_KEY``.

Public OAuth clients (``token_endpoint_auth_method="none"``, including CIMD and
public DCR clients) rotate refresh tokens on every refresh with reuse detection
(allowing a short grace window for concurrent refreshes or retried responses on
the immediately preceding token) backed by a pluggable ``RefreshTokenStore``
(in-memory by default, or Cloud Firestore via ``ADVOCU_MCP_REFRESH_STORE=firestore``).
Confidential DCR clients remain stateless.
"""

import base64
import hashlib
import hmac
import html
import inspect
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from typing import Any
from typing import Literal
from typing import Protocol
from urllib.parse import parse_qs
from urllib.parse import parse_qsl
from urllib.parse import quote
from urllib.parse import unquote
from urllib.parse import urlencode
from urllib.parse import urlparse

import anyio
import httpx
from pydantic import AnyUrl
from pydantic import PrivateAttr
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
    from mcp.shared.auth import InvalidRedirectUriError
    from mcp.shared.auth import OAuthClientInformationFull
    from mcp.shared.auth import OAuthToken
    from starlette.requests import Request as StarletteRequest
    from starlette.responses import HTMLResponse
    from starlette.responses import JSONResponse
    from starlette.responses import RedirectResponse
    from starlette.responses import Response
except ImportError as err:  # pragma: no cover
    raise ImportError(
        'Google sign-in for advocu-mcp requires the server extra. Install it with: pip install "advocu[server]"',
        name=err.name,
    ) from err

logger = logging.getLogger("advocu.mcp_auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
CONSENT_PATH = "/oauth/consent"
GOOGLE_CALLBACK_PATH = "/oauth/google/callback"

_CONSENT_COOKIE_HTTPS = "__Host-advocu_consent"
_CONSENT_COOKIE_HTTP = "advocu_consent"
_SIGNIN_COOKIE_HTTPS = "__Host-advocu_signin"
_SIGNIN_COOKIE_HTTP = "advocu_signin"
_MAX_CONSENT_FORM_BYTES = 65536
_MAX_TOKEN_BODY_BYTES = 1024 * 1024
_MAX_CLIENT_NAME_DISPLAY = 120

DEFAULT_ALLOWED_REDIRECT_URIS: tuple[str, ...] = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://antigravity.google/oauth-callback",
    "https://antigravity.google.com/oauth/callback",
)

DEFAULT_ALLOWED_REDIRECT_PREFIXES: tuple[str, ...] = ("https://chatgpt.com/connector/oauth/",)

#: Carries the current HTTP request's User-Agent for safe OAuth rejection logging.
_REQUEST_USER_AGENT: ContextVar[str] = ContextVar("_advocu_request_user_agent", default="")

STATE_TTL_SECONDS = 600
AUTH_CODE_TTL_SECONDS = 300
ACCESS_TOKEN_TTL_SECONDS = 3600
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600
DEFAULT_MAX_SESSION_DAYS = 90
DEFAULT_MAX_SESSION_TTL_SECONDS = DEFAULT_MAX_SESSION_DAYS * 24 * 3600
MIN_SIGNING_KEY_BYTES = 32

_MAX_CIMD_URL_LENGTH = 512
_MAX_CIMD_BODY_BYTES = 64 * 1024
_CIMD_TIMEOUT_SECONDS = 5.0
_CIMD_CACHE_MIN_TTL_SECONDS = 60
_CIMD_CACHE_DEFAULT_TTL_SECONDS = 300
_CIMD_CACHE_MAX_TTL_SECONDS = 3600
_CIMD_FAILURE_TTL_SECONDS = 60
_CIMD_CACHE_MAX_ENTRIES = 256
_CIMD_SUPPORTED_GRANT_TYPES = frozenset({"authorization_code", "refresh_token"})
_CIMD_SUPPORTED_RESPONSE_TYPES = frozenset({"code"})
_CIMD_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")

DEFAULT_FIRESTORE_DATABASE = "(default)"
DEFAULT_FIRESTORE_COLLECTION = "advocu_refresh_families"
REFRESH_REUSE_GRACE_SECONDS = 60
_REFRESH_STORE_MAX_ENTRIES = 4096
_FIRESTORE_API_BASE = "https://firestore.googleapis.com/v1"
_FIRESTORE_SCOPE = "https://www.googleapis.com/auth/datastore"
_FIRESTORE_TIMEOUT_SECONDS = 5.0
_FIRESTORE_MAX_TX_RETRIES = 5
_FIRESTORE_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-:.]{1,127}$")
_FIRESTORE_DATABASE_RE = re.compile(r"^(\(default\)|[a-z][a-z0-9-]{2,62}[a-z0-9])$")
_FIRESTORE_COLLECTION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_FAMILY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

RefreshRotateOutcome = Literal["ok", "reused", "unknown"]
RefreshStoreBackend = Literal["memory", "firestore"]
AccessTokenProvider = Callable[[], str | Awaitable[str]]

_JWT_ALG = "HS256"
_TYP_CLIENT = "advocu_client"
_TYP_CONSENT = "advocu_consent"
_TYP_STATE = "advocu_state"
_TYP_CODE = "advocu_code"
_TYP_ACCESS = "advocu_access"
_TYP_REFRESH = "advocu_refresh"

_ANY_URL_ADAPTER: TypeAdapter[AnyUrl] = TypeAdapter(AnyUrl)

GoogleIdTokenVerifier = Callable[[str, str], Mapping[str, Any]]
HostResolver = Callable[[str], Sequence[str] | Awaitable[Sequence[str]]]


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


def _parse_bool_env(raw: str | None, *, default: bool, name: str) -> bool:
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned in ("true", "1", "yes", "on"):
        return True
    if cleaned in ("false", "0", "no", "off"):
        return False
    raise ValueError(f"{name} must be a boolean ('true' or 'false'), got {raw!r}")


def _validate_cimd_allowed_host(raw: str) -> str:
    host = raw.strip().lower()
    if not host or len(host) > 253 or not _CIMD_HOSTNAME_RE.match(host):
        raise ValueError(f"Invalid hostname in ADVOCU_MCP_CIMD_ALLOWED_HOSTS: {raw!r}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError(f"IP literals are not allowed in ADVOCU_MCP_CIMD_ALLOWED_HOSTS: {raw!r}")


def _validate_firestore_project(raw: str) -> str:
    project = raw.strip()
    if not project or ".." in project or "/" in project or not _FIRESTORE_PROJECT_RE.match(project):
        raise ValueError(f"Invalid ADVOCU_MCP_FIRESTORE_PROJECT: {raw!r}")
    return project


def _validate_firestore_database(raw: str) -> str:
    database = raw.strip()
    if not database or not _FIRESTORE_DATABASE_RE.match(database):
        raise ValueError(f"Invalid ADVOCU_MCP_FIRESTORE_DATABASE: {raw!r}")
    return database


def _validate_firestore_collection(raw: str) -> str:
    collection = raw.strip()
    if not collection or not _FIRESTORE_COLLECTION_RE.match(collection):
        raise ValueError(f"Invalid ADVOCU_MCP_FIRESTORE_COLLECTION: {raw!r}")
    return collection


def _format_rfc3339(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RefreshTokenStoreError(RuntimeError):
    """Raised when a refresh token persistence backend fails."""


@dataclass(frozen=True)
class RefreshRotateResult:
    """Result of an atomic refresh-token rotation attempt."""

    outcome: RefreshRotateOutcome
    active_jti: str | None = None


class RefreshTokenStore(Protocol):
    """Persistence backend for rotating public-client refresh token families."""

    async def create_family(
        self,
        *,
        family_id: str,
        client_id: str,
        jti: str,
        expires_at: int,
    ) -> None:
        """Persist a newly issued refresh token family."""
        ...

    async def rotate_family(
        self,
        *,
        family_id: str,
        client_id: str,
        presented_jti: str,
        new_jti: str,
        expires_at: int,
    ) -> RefreshRotateResult:
        """Atomically advance ``current_jti`` or revoke the family on reuse.

        Returns ``RefreshRotateResult("ok", active_jti=new_jti)`` when
        ``presented_jti`` matches ``current_jti`` on a non-revoked, unexpired
        family for ``client_id``. When ``presented_jti`` matches the immediately
        preceding ``previous_jti`` within ``REFRESH_REUSE_GRACE_SECONDS``,
        returns ``RefreshRotateResult("ok", active_jti=current_jti)`` without
        rotating again. Marks the family revoked and returns
        ``RefreshRotateResult("reused")`` when the family is already revoked,
        belongs to another client, or ``presented_jti`` is stale beyond the
        grace window. Returns ``RefreshRotateResult("unknown")`` when the family
        does not exist or has expired.
        """
        ...

    async def revoke_family(self, *, family_id: str) -> None:
        """Mark a refresh token family as revoked if it exists."""
        ...


@dataclass
class _RefreshFamilyRecord:
    client_id: str
    current_jti: str
    expires_at: int
    previous_jti: str | None = None
    rotated_at: float | None = None
    revoked: bool = False


class InMemoryRefreshTokenStore:
    """Thread-safe in-memory ``RefreshTokenStore`` with atomic rotation and grace-window retries."""

    def __init__(
        self,
        *,
        max_entries: int = _REFRESH_STORE_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
        reuse_grace_seconds: int = REFRESH_REUSE_GRACE_SECONDS,
    ) -> None:
        self._max_entries = max(1, max_entries)
        self._clock = clock or time.time
        self._reuse_grace_seconds = max(0, reuse_grace_seconds)
        self._lock = threading.Lock()
        self._families: OrderedDict[str, _RefreshFamilyRecord] = OrderedDict()

    def _prune_locked(self, now: float) -> None:
        expired = [fid for fid, rec in self._families.items() if rec.expires_at <= now]
        for fid in expired:
            self._families.pop(fid, None)

    async def create_family(
        self,
        *,
        family_id: str,
        client_id: str,
        jti: str,
        expires_at: int,
    ) -> None:
        if not _FAMILY_ID_RE.match(family_id):
            raise ValueError("Invalid refresh token family ID")
        with self._lock:
            self._prune_locked(self._clock())
            if family_id in self._families:
                self._families.pop(family_id)
            while len(self._families) >= self._max_entries:
                self._families.popitem(last=False)
            self._families[family_id] = _RefreshFamilyRecord(
                client_id=client_id,
                current_jti=jti,
                expires_at=expires_at,
                revoked=False,
            )

    async def rotate_family(
        self,
        *,
        family_id: str,
        client_id: str,
        presented_jti: str,
        new_jti: str,
        expires_at: int,
    ) -> RefreshRotateResult:
        if not _FAMILY_ID_RE.match(family_id):
            return RefreshRotateResult("unknown")
        with self._lock:
            now = self._clock()
            record = self._families.get(family_id)
            if record is None:
                return RefreshRotateResult("unknown")
            if record.revoked:
                return RefreshRotateResult("reused")
            if now >= record.expires_at:
                self._families.pop(family_id, None)
                return RefreshRotateResult("unknown")
            if record.client_id != client_id:
                record.revoked = True
                self._families.move_to_end(family_id)
                return RefreshRotateResult("reused")
            if hmac.compare_digest(record.current_jti, presented_jti):
                record.previous_jti = record.current_jti
                record.current_jti = new_jti
                record.rotated_at = now
                record.expires_at = expires_at
                self._families.move_to_end(family_id)
                return RefreshRotateResult("ok", active_jti=new_jti)
            if (
                record.previous_jti is not None
                and record.rotated_at is not None
                and hmac.compare_digest(record.previous_jti, presented_jti)
                and now <= record.rotated_at + self._reuse_grace_seconds
            ):
                self._families.move_to_end(family_id)
                return RefreshRotateResult("ok", active_jti=record.current_jti)
            record.revoked = True
            self._families.move_to_end(family_id)
            return RefreshRotateResult("reused")

    async def revoke_family(self, *, family_id: str) -> None:
        if not _FAMILY_ID_RE.match(family_id):
            return
        with self._lock:
            record = self._families.get(family_id)
            if record is not None:
                record.revoked = True
                self._families.move_to_end(family_id)


class FirestoreRefreshTokenStore:
    """Cloud Firestore REST API ``RefreshTokenStore`` using atomic read-write transactions."""

    def __init__(
        self,
        *,
        project_id: str,
        database: str = DEFAULT_FIRESTORE_DATABASE,
        collection: str = DEFAULT_FIRESTORE_COLLECTION,
        token_provider: AccessTokenProvider | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        max_tx_retries: int = _FIRESTORE_MAX_TX_RETRIES,
        reuse_grace_seconds: int = REFRESH_REUSE_GRACE_SECONDS,
    ) -> None:
        self.project_id = _validate_firestore_project(project_id)
        self.database = _validate_firestore_database(database)
        self.collection = _validate_firestore_collection(collection)
        self._token_provider = token_provider
        self._transport = transport
        self._clock = clock or time.time
        self._max_tx_retries = max(1, max_tx_retries)
        self._reuse_grace_seconds = max(0, reuse_grace_seconds)
        self._documents_base = f"{_FIRESTORE_API_BASE}/projects/{self.project_id}/databases/{self.database}/documents"
        self._adc_lock = threading.Lock()
        self._adc_credentials: Any | None = None

    def _document_name(self, family_id: str) -> str:
        return f"projects/{self.project_id}/databases/{self.database}/documents/{self.collection}/{family_id}"

    def _document_url(self, family_id: str) -> str:
        return f"{self._documents_base}/{self.collection}/{family_id}"

    @staticmethod
    def _encode_fields(
        *,
        client_id: str,
        current_jti: str,
        revoked: bool,
        expires_at: int,
        previous_jti: str | None = None,
        rotated_at: int | None = None,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "client_id": {"stringValue": client_id},
            "current_jti": {"stringValue": current_jti},
            "revoked": {"booleanValue": revoked},
            "expires_at": {"integerValue": str(expires_at)},
            "expireAt": {"timestampValue": _format_rfc3339(expires_at)},
        }
        if previous_jti is not None:
            fields["previous_jti"] = {"stringValue": previous_jti}
        if rotated_at is not None:
            fields["rotated_at"] = {"integerValue": str(rotated_at)}
        return fields

    @staticmethod
    def _decode_fields(fields: Any) -> _RefreshFamilyRecord:
        if not isinstance(fields, dict):
            raise RefreshTokenStoreError("Invalid Firestore document payload")
        client_id = fields.get("client_id", {}).get("stringValue")
        current_jti = fields.get("current_jti", {}).get("stringValue")
        revoked = fields.get("revoked", {}).get("booleanValue", False)
        raw_expires = fields.get("expires_at", {}).get("integerValue")
        if (
            not isinstance(client_id, str)
            or not client_id
            or not isinstance(current_jti, str)
            or not current_jti
            or not isinstance(revoked, bool)
            or raw_expires is None
        ):
            raise RefreshTokenStoreError("Incomplete Firestore refresh family document")
        try:
            expires_at = int(raw_expires)
        except (TypeError, ValueError) as err:
            raise RefreshTokenStoreError("Invalid expires_at in Firestore refresh family document") from err

        raw_prev = fields.get("previous_jti", {}).get("stringValue")
        previous_jti = raw_prev if isinstance(raw_prev, str) and raw_prev else None
        raw_rotated = fields.get("rotated_at", {}).get("integerValue")
        rotated_at: float | None = None
        if raw_rotated is not None:
            try:
                rotated_at = float(int(raw_rotated))
            except (TypeError, ValueError) as err:
                raise RefreshTokenStoreError("Invalid rotated_at in Firestore refresh family document") from err

        return _RefreshFamilyRecord(
            client_id=client_id,
            current_jti=current_jti,
            expires_at=expires_at,
            previous_jti=previous_jti,
            rotated_at=rotated_at,
            revoked=revoked,
        )

    def _get_adc_token_sync(self) -> str:
        import google.auth

        with self._adc_lock:
            if self._adc_credentials is None:
                creds, _ = google.auth.default(scopes=[_FIRESTORE_SCOPE])
                self._adc_credentials = creds
            if not self._adc_credentials.valid or not self._adc_credentials.token:
                self._adc_credentials.refresh(google_requests.Request())
            token = self._adc_credentials.token
            if not isinstance(token, str) or not token:
                raise RefreshTokenStoreError("Failed to obtain Google Cloud ADC access token for Firestore")
            return token

    async def _get_access_token(self) -> str:
        try:
            if self._token_provider is not None:
                result = self._token_provider()
                token = await result if inspect.isawaitable(result) else result
                if not isinstance(token, str) or not token:
                    raise RefreshTokenStoreError("Firestore token provider returned an empty token")
                return token
            return await anyio.to_thread.run_sync(self._get_adc_token_sync)
        except RefreshTokenStoreError:
            raise
        except Exception as err:  # never leak Google ADC internals or tokens
            logger.warning("Failed to obtain Firestore access token")
            raise RefreshTokenStoreError("Failed to obtain Firestore access token") from err

    def _http_client(self) -> httpx.AsyncClient:
        # Disable redirects and proxy/netrc env vars so Google ADC bearer tokens cannot be redirected.
        return httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(_FIRESTORE_TIMEOUT_SECONDS),
        )

    async def _rollback(self, http: httpx.AsyncClient, headers: dict[str, str], transaction: str) -> None:
        try:
            await http.post(
                f"{self._documents_base}:rollback",
                headers=headers,
                json={"transaction": transaction},
            )
        except httpx.HTTPError:
            return

    async def create_family(
        self,
        *,
        family_id: str,
        client_id: str,
        jti: str,
        expires_at: int,
    ) -> None:
        if not _FAMILY_ID_RE.match(family_id):
            raise ValueError("Invalid refresh token family ID")
        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
        body = {
            "writes": [
                {
                    "update": {
                        "name": self._document_name(family_id),
                        "fields": self._encode_fields(
                            client_id=client_id,
                            current_jti=jti,
                            revoked=False,
                            expires_at=expires_at,
                        ),
                    },
                    "currentDocument": {"exists": False},
                }
            ]
        }
        try:
            async with self._http_client() as http:
                resp = await http.post(f"{self._documents_base}:commit", headers=headers, json=body)
        except httpx.HTTPError as err:
            logger.warning("Firestore create_family failed: network error")
            raise RefreshTokenStoreError("Failed to persist refresh token family") from err
        if resp.status_code != 200:
            logger.warning("Firestore create_family failed with HTTP %d", resp.status_code)
            raise RefreshTokenStoreError("Failed to persist refresh token family")

    async def rotate_family(
        self,
        *,
        family_id: str,
        client_id: str,
        presented_jti: str,
        new_jti: str,
        expires_at: int,
    ) -> RefreshRotateResult:
        if not _FAMILY_ID_RE.match(family_id):
            return RefreshRotateResult("unknown")
        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
        doc_name = self._document_name(family_id)
        doc_url = self._document_url(family_id)

        try:
            async with self._http_client() as http:
                for attempt in range(self._max_tx_retries):
                    begin_resp = await http.post(
                        f"{self._documents_base}:beginTransaction",
                        headers=headers,
                        json={"options": {"readWrite": {}}},
                    )
                    if begin_resp.status_code != 200:
                        logger.warning("Firestore beginTransaction failed with HTTP %d", begin_resp.status_code)
                        raise RefreshTokenStoreError("Failed to start Firestore transaction")
                    try:
                        tx = begin_resp.json().get("transaction")
                    except ValueError as err:
                        raise RefreshTokenStoreError("Invalid Firestore beginTransaction response") from err
                    if not isinstance(tx, str) or not tx:
                        raise RefreshTokenStoreError("Missing transaction ID from Firestore")

                    get_resp = await http.get(doc_url, headers=headers, params={"transaction": tx})
                    if get_resp.status_code == 404:
                        await self._rollback(http, headers, tx)
                        return RefreshRotateResult("unknown")
                    if get_resp.status_code != 200:
                        await self._rollback(http, headers, tx)
                        logger.warning("Firestore document read failed with HTTP %d", get_resp.status_code)
                        raise RefreshTokenStoreError("Failed to read refresh token family")

                    try:
                        record = self._decode_fields(get_resp.json().get("fields"))
                    except (ValueError, RefreshTokenStoreError) as err:
                        await self._rollback(http, headers, tx)
                        raise RefreshTokenStoreError("Invalid refresh token family record") from err

                    now = self._clock()
                    if record.revoked:
                        await self._rollback(http, headers, tx)
                        return RefreshRotateResult("reused")
                    if now >= record.expires_at:
                        await self._rollback(http, headers, tx)
                        return RefreshRotateResult("unknown")

                    if record.client_id == client_id and hmac.compare_digest(record.current_jti, presented_jti):
                        result = RefreshRotateResult("ok", active_jti=new_jti)
                        updated_fields = self._encode_fields(
                            client_id=client_id,
                            current_jti=new_jti,
                            revoked=False,
                            expires_at=expires_at,
                            previous_jti=record.current_jti,
                            rotated_at=int(now),
                        )
                    elif (
                        record.client_id == client_id
                        and record.previous_jti is not None
                        and record.rotated_at is not None
                        and hmac.compare_digest(record.previous_jti, presented_jti)
                        and now <= record.rotated_at + self._reuse_grace_seconds
                    ):
                        await self._rollback(http, headers, tx)
                        return RefreshRotateResult("ok", active_jti=record.current_jti)
                    else:
                        result = RefreshRotateResult("reused")
                        updated_fields = self._encode_fields(
                            client_id=record.client_id,
                            current_jti=record.current_jti,
                            revoked=True,
                            expires_at=record.expires_at,
                            previous_jti=record.previous_jti,
                            rotated_at=int(record.rotated_at) if record.rotated_at is not None else None,
                        )

                    commit_resp = await http.post(
                        f"{self._documents_base}:commit",
                        headers=headers,
                        json={
                            "transaction": tx,
                            "writes": [
                                {
                                    "update": {"name": doc_name, "fields": updated_fields},
                                    "currentDocument": {"exists": True},
                                }
                            ],
                        },
                    )
                    if commit_resp.status_code == 200:
                        return result
                    if commit_resp.status_code == 409:
                        # Transaction contention: retry so concurrent refreshes serialize against latest state.
                        if attempt + 1 < self._max_tx_retries:
                            await anyio.sleep(0.02 * (attempt + 1))
                            continue
                        raise RefreshTokenStoreError("Refresh token rotation aborted due to transaction contention")
                    logger.warning("Firestore commit failed with HTTP %d", commit_resp.status_code)
                    raise RefreshTokenStoreError("Failed to commit refresh token rotation")
        except RefreshTokenStoreError:
            raise
        except httpx.HTTPError as err:
            logger.warning("Firestore rotate_family failed: network error")
            raise RefreshTokenStoreError("Failed to rotate refresh token family") from err

        raise RefreshTokenStoreError("Refresh token rotation aborted after retries")

    async def revoke_family(self, *, family_id: str) -> None:
        if not _FAMILY_ID_RE.match(family_id):
            return
        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
        try:
            async with self._http_client() as http:
                resp = await http.patch(
                    self._document_url(family_id),
                    headers=headers,
                    params={"updateMask.fieldPaths": "revoked", "currentDocument.exists": "true"},
                    json={"fields": {"revoked": {"booleanValue": True}}},
                )
        except httpx.HTTPError as err:
            logger.warning("Firestore revoke_family failed: network error")
            raise RefreshTokenStoreError("Failed to revoke refresh token family") from err
        if resp.status_code not in (200, 404):
            logger.warning("Firestore revoke_family failed with HTTP %d", resp.status_code)
            raise RefreshTokenStoreError("Failed to revoke refresh token family")


def _is_loopback_http_uri(uri: str) -> bool:
    parsed = urlparse(uri)
    if parsed.scheme.lower() != "http":
        return False
    if parsed.hostname not in ("localhost", "127.0.0.1"):
        return False
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        return False
    if "\\" in parsed.netloc or _has_unsafe_path(parsed.path):
        return False
    try:
        _ = parsed.port
    except ValueError:
        return False
    return True


def _is_public_routable_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def validate_cimd_client_id(
    client_id: str,
    *,
    allowed_hosts: frozenset[str] = frozenset(),
) -> tuple[str, str]:
    """Validate a CIMD client ID URL and return ``(hostname, path_and_query)``.

    Raises:
        ValueError: if the URL violates CIMD format, SSRF host rules, or ``allowed_hosts``.
    """
    if not client_id or len(client_id) > _MAX_CIMD_URL_LENGTH:
        raise ValueError("url_too_long")
    if client_id != client_id.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in client_id):
        raise ValueError("invalid_url_characters")
    if "#" in client_id:
        raise ValueError("fragment_not_allowed")

    parsed = urlparse(client_id)
    if parsed.scheme != "https":
        raise ValueError("https_required")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("userinfo_not_allowed")
    if ":" in parsed.netloc:
        raise ValueError("non_default_port_or_ip_literal")

    hostname = parsed.netloc.lower()
    if not hostname or len(hostname) > 253 or not _CIMD_HOSTNAME_RE.match(hostname):
        raise ValueError("invalid_hostname")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ValueError("ip_literal_not_allowed")

    if not parsed.path or parsed.path == "/" or _has_unsafe_path(parsed.path):
        raise ValueError("invalid_path")

    if allowed_hosts and hostname not in allowed_hosts:
        raise ValueError("host_not_allowed")

    path_and_query = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
    return hostname, path_and_query


def _parse_cache_control_ttl(header_value: str | None) -> int:
    if not header_value:
        return _CIMD_CACHE_DEFAULT_TTL_SECONDS
    max_age: int | None = None
    for part in header_value.split(","):
        directive = part.strip().lower()
        if directive == "no-store":
            return _CIMD_CACHE_MIN_TTL_SECONDS
        if directive.startswith("max-age="):
            raw_val = directive.split("=", 1)[1].strip().strip('"')
            if raw_val.isdigit():
                max_age = int(raw_val)
    if max_age is None:
        return _CIMD_CACHE_DEFAULT_TTL_SECONDS
    return max(_CIMD_CACHE_MIN_TTL_SECONDS, min(_CIMD_CACHE_MAX_TTL_SECONDS, max_age))


@dataclass(frozen=True)
class CIMDDocument:
    """Validated Client ID Metadata Document fields."""

    client_id: str
    host: str
    client_name: str
    redirect_uris: tuple[str, ...]
    grant_types: tuple[str, ...]
    response_types: tuple[str, ...]


@dataclass(frozen=True)
class _CIMDCacheEntry:
    document: CIMDDocument | None
    expires_at: float


def _validate_cimd_document(raw: Any, *, expected_client_id: str, host: str) -> tuple[CIMDDocument | None, str | None]:
    if not isinstance(raw, dict):
        return None, "not_json_object"
    if raw.get("client_id") != expected_client_id:
        return None, "client_id_mismatch"
    client_name = raw.get("client_name")
    if not isinstance(client_name, str) or not client_name.strip():
        return None, "missing_client_name"
    raw_uris = raw.get("redirect_uris")
    if (
        not isinstance(raw_uris, list)
        or not raw_uris
        or not all(isinstance(u, str) and bool(u.strip()) for u in raw_uris)
    ):
        return None, "invalid_redirect_uris"

    auth_method = raw.get("token_endpoint_auth_method")
    if auth_method is not None and auth_method != "none":
        return None, "unsupported_auth_method"

    raw_grants = raw.get("grant_types")
    if raw_grants is None:
        raw_grants = ["authorization_code", "refresh_token"]
    if not isinstance(raw_grants, list) or not all(isinstance(g, str) for g in raw_grants):
        return None, "invalid_grant_types"
    grant_types = tuple(g for g in dict.fromkeys(raw_grants) if g in _CIMD_SUPPORTED_GRANT_TYPES)
    if "authorization_code" not in grant_types:
        return None, "unsupported_grant_types"

    raw_responses = raw.get("response_types")
    if raw_responses is None:
        raw_responses = ["code"]
    if not isinstance(raw_responses, list) or not all(isinstance(r, str) for r in raw_responses):
        return None, "invalid_response_types"
    response_types = tuple(r for r in dict.fromkeys(raw_responses) if r in _CIMD_SUPPORTED_RESPONSE_TYPES)
    if "code" not in response_types:
        return None, "unsupported_response_types"

    return (
        CIMDDocument(
            client_id=expected_client_id,
            host=host,
            client_name=client_name.strip(),
            redirect_uris=tuple(raw_uris),
            grant_types=grant_types,
            response_types=response_types,
        ),
        None,
    )


async def _default_resolve_host(host: str) -> list[str]:
    infos = await anyio.to_thread.run_sync(
        socket.getaddrinfo,
        host,
        443,
        socket.AF_UNSPEC,
        socket.SOCK_STREAM,
    )
    addresses: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in addresses:
            addresses.append(addr)
    return addresses


class CIMDMetadataFetcher:
    """SSRF-guarded, DNS-pinning fetcher and bounded cache for CIMD documents."""

    def __init__(
        self,
        *,
        allowed_hosts: frozenset[str] = frozenset(),
        resolver: HostResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        max_cache_entries: int = _CIMD_CACHE_MAX_ENTRIES,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self._resolver = resolver or _default_resolve_host
        self._transport = transport
        self._clock = clock or time.monotonic
        self._max_cache_entries = max(1, max_cache_entries)
        self._cache: OrderedDict[str, _CIMDCacheEntry] = OrderedDict()

    def _cache_get(self, client_id: str) -> tuple[bool, CIMDDocument | None]:
        entry = self._cache.get(client_id)
        if entry is None:
            return False, None
        if self._clock() >= entry.expires_at:
            self._cache.pop(client_id, None)
            return False, None
        return True, entry.document

    def _cache_set(self, client_id: str, document: CIMDDocument | None, ttl_seconds: int) -> None:
        if client_id in self._cache:
            self._cache.pop(client_id)
        while len(self._cache) >= self._max_cache_entries:
            self._cache.popitem(last=False)
        self._cache[client_id] = _CIMDCacheEntry(document=document, expires_at=self._clock() + ttl_seconds)

    async def _resolve(self, host: str) -> list[str]:
        result = self._resolver(host)
        if inspect.isawaitable(result):
            resolved = await result
        else:
            resolved = result
        return list(resolved)

    async def fetch(self, client_id: str) -> CIMDDocument | None:
        """Fetch, validate, and cache a CIMD document, returning ``None`` on any rejection."""
        try:
            hostname, path_and_query = validate_cimd_client_id(client_id, allowed_hosts=self.allowed_hosts)
        except ValueError as err:
            try:
                safe_host = urlparse(client_id).hostname or "<invalid>"
            except ValueError:
                safe_host = "<invalid>"
            logger.warning("Rejected CIMD client_id for host=%r reason=%s", safe_host, err)
            return None

        hit, cached_doc = self._cache_get(client_id)
        if hit:
            return cached_doc

        try:
            addresses = await self._resolve(hostname)
        except Exception:  # never leak resolver error internals
            logger.warning("Rejected CIMD metadata for host=%s reason=dns_resolution_failed", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None

        if not addresses or not all(_is_public_routable_ip(addr) for addr in addresses):
            logger.warning("Rejected CIMD metadata for host=%s reason=ssrf_non_global_address", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None

        pinned_ip = ipaddress.ip_address(addresses[0])
        if isinstance(pinned_ip, ipaddress.IPv6Address) and pinned_ip.ipv4_mapped is not None:
            pinned_ip = pinned_ip.ipv4_mapped
        pinned_host = f"[{pinned_ip}]" if pinned_ip.version == 6 else str(pinned_ip)
        pinned_url = f"https://{pinned_host}{path_and_query}"

        # Connect directly to the validated IP while preserving Host and TLS SNI to prevent DNS rebinding.
        body_chunks: list[bytes] = []
        cache_control: str | None = None
        try:
            with anyio.fail_after(_CIMD_TIMEOUT_SECONDS):
                async with httpx.AsyncClient(
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=httpx.Timeout(_CIMD_TIMEOUT_SECONDS),
                ) as http:
                    req = http.build_request(
                        "GET",
                        pinned_url,
                        headers={"Host": hostname, "Accept": "application/json"},
                        extensions={"sni_hostname": hostname},
                    )
                    async with http.stream(
                        req.method,
                        req.url,
                        headers=req.headers,
                        extensions=req.extensions,
                    ) as resp:
                        if 300 <= resp.status_code < 400:
                            logger.warning("Rejected CIMD metadata for host=%s reason=redirect_not_allowed", hostname)
                            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
                            return None
                        if resp.status_code != 200:
                            logger.warning(
                                "Rejected CIMD metadata for host=%s reason=http_%d",
                                hostname,
                                resp.status_code,
                            )
                            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
                            return None
                        content_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        if content_type != "application/json" and not content_type.endswith("+json"):
                            logger.warning("Rejected CIMD metadata for host=%s reason=non_json_content_type", hostname)
                            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
                            return None
                        cache_control = resp.headers.get("cache-control")
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > _MAX_CIMD_BODY_BYTES:
                                logger.warning("Rejected CIMD metadata for host=%s reason=body_too_large", hostname)
                                self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
                                return None
                            body_chunks.append(chunk)
        except TimeoutError:
            logger.warning("Rejected CIMD metadata for host=%s reason=timeout", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None
        except httpx.TimeoutException:
            logger.warning("Rejected CIMD metadata for host=%s reason=timeout", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None
        except httpx.HTTPError:
            logger.warning("Rejected CIMD metadata for host=%s reason=fetch_failed", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None

        # Never log the response body: it is untrusted remote content.
        try:
            parsed_body = json.loads(b"".join(body_chunks).decode("utf-8"))
        except (ValueError, RecursionError):
            logger.warning("Rejected CIMD metadata for host=%s reason=invalid_json", hostname)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None

        doc, error_reason = _validate_cimd_document(parsed_body, expected_client_id=client_id, host=hostname)
        if doc is None:
            logger.warning("Rejected CIMD metadata for host=%s reason=%s", hostname, error_reason)
            self._cache_set(client_id, None, _CIMD_FAILURE_TTL_SECONDS)
            return None

        ttl = _parse_cache_control_ttl(cache_control)
        self._cache_set(client_id, doc, ttl)
        logger.info("Accepted CIMD metadata for host=%s ttl=%ds", hostname, ttl)
        return doc


class CIMDClientInformation(OAuthClientInformationFull):
    """Public OAuth client loaded from a CIMD document with RFC 8252 §7.3 loopback redirect matching."""

    _cimd_host: str = PrivateAttr(default="")
    _redirect_allowed_checker: Callable[[str], bool] | None = PrivateAttr(default=None)

    @property
    def cimd_host(self) -> str:
        """Verified hostname of the CIMD client ID URL."""
        return self._cimd_host

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        """Validate ``redirect_uri`` with exact match, RFC 8252 §7.3 loopback port matching, and server allowlist."""
        if redirect_uri is None:
            if self.redirect_uris and len(self.redirect_uris) == 1:
                candidate = self.redirect_uris[0]
                if self._redirect_allowed_checker is not None and not self._redirect_allowed_checker(str(candidate)):
                    raise InvalidRedirectUriError("Redirect URI is not permitted by this server")
                return candidate
            raise InvalidRedirectUriError(
                "redirect_uri must be specified unless the client has exactly one registered URI"
            )

        req_str = str(redirect_uri)
        if self._redirect_allowed_checker is not None and not self._redirect_allowed_checker(req_str):
            raise InvalidRedirectUriError("Redirect URI is not permitted by this server")

        if self.redirect_uris and redirect_uri in self.redirect_uris:
            return redirect_uri

        if _is_loopback_http_uri(req_str) and self.redirect_uris:
            req_parsed = urlparse(req_str)
            for registered in self.redirect_uris:
                reg_str = str(registered)
                if not _is_loopback_http_uri(reg_str):
                    continue
                reg_parsed = urlparse(reg_str)
                # Literal host match: localhost and 127.0.0.1 are not interchangeable.
                if (
                    req_parsed.hostname == reg_parsed.hostname
                    and req_parsed.path == reg_parsed.path
                    and req_parsed.query == reg_parsed.query
                ):
                    return redirect_uri

        raise InvalidRedirectUriError(f"Redirect URI '{redirect_uri}' not registered for client")


def _has_unsafe_path(path: str) -> bool:
    current = path
    for _ in range(5):
        lowered = current.lower()
        if "\\" in current or "%2e" in lowered or "%5c" in lowered:
            return True
        if any(segment in (".", "..") for segment in current.split("/")):
            return True
        decoded = unquote(current)
        if decoded == current:
            return False
        current = decoded
    return True


def _normalize_exact_redirect_uri(uri: str) -> str:
    parsed = urlparse(uri.strip())
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Invalid redirect URI {uri!r}: fragments and credentials are not allowed")
    if "\\" in parsed.netloc or _has_unsafe_path(parsed.path):
        raise ValueError(f"Invalid redirect URI {uri!r}: dot segments and backslashes are not allowed")
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme == "https" and netloc:
        base = f"{scheme}://{netloc}{parsed.path}"
        return f"{base}?{parsed.query}" if parsed.query else base
    if scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        base = f"{scheme}://{netloc}{parsed.path}"
        return f"{base}?{parsed.query}" if parsed.query else base
    raise ValueError(f"Invalid redirect URI {uri!r}: must use https:// (or http://localhost / http://127.0.0.1)")


def _validate_redirect_prefix(prefix: str) -> str:
    parsed = urlparse(prefix.strip())
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Invalid redirect prefix {prefix!r}: fragments and credentials are not allowed")
    if parsed.query:
        raise ValueError(
            f"Invalid redirect prefix {prefix!r}: query strings are not allowed in prefixes "
            "(use ADVOCU_MCP_ALLOWED_REDIRECT_URIS for exact callback URLs)"
        )
    if "\\" in parsed.netloc or _has_unsafe_path(parsed.path):
        raise ValueError(f"Invalid redirect prefix {prefix!r}: dot segments and backslashes are not allowed")
    if parsed.scheme == "https" and parsed.netloc:
        return prefix.strip()
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        return prefix.strip()
    raise ValueError(f"Invalid redirect prefix {prefix!r}: must use https:// (or http://localhost / http://127.0.0.1)")


def is_allowed_redirect_uri(
    uri: str,
    extra_prefixes: Sequence[str] = (),
    *,
    allowed_uris: Sequence[str] = (),
) -> bool:
    """Return True if ``uri`` is permitted for dynamic client registration and authorization."""
    parsed = urlparse(uri)
    if parsed.fragment or parsed.username is not None or parsed.password is not None:
        return False
    if "\\" in parsed.netloc or _has_unsafe_path(parsed.path):
        return False

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    normalized = f"{scheme}://{netloc}{parsed.path}" + (f"?{parsed.query}" if parsed.query else "")

    if normalized in DEFAULT_ALLOWED_REDIRECT_URIS:
        return True

    for exact in allowed_uris:
        exact_parsed = urlparse(exact)
        exact_norm = f"{exact_parsed.scheme.lower()}://{exact_parsed.netloc.lower()}{exact_parsed.path}" + (
            f"?{exact_parsed.query}" if exact_parsed.query else ""
        )
        if normalized == exact_norm:
            return True

    # Loopback callbacks (Claude Code, Codex CLI, and other local desktop/CLI clients).
    if scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        try:
            _ = parsed.port
        except ValueError:
            return False
        return True

    for prefix in (*DEFAULT_ALLOWED_REDIRECT_PREFIXES, *extra_prefixes):
        pref_parsed = urlparse(prefix)
        if scheme != pref_parsed.scheme.lower() or netloc != pref_parsed.netloc.lower():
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


def email_log_id(email: str | None, signing_key: str) -> str:
    """Return a 12-character keyed HMAC identifier for logging an email address.

    Normalizes ``email`` by stripping whitespace and lowercasing before hashing
    with ``signing_key``. Returns ``"<missing>"`` when ``email`` is empty.
    """
    if not email or not email.strip():
        return "<missing>"
    digest = hmac.new(
        signing_key.encode("utf-8"),
        b"advocu-mcp-log-email:" + email.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:12]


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
    allowed_subs: frozenset[str] = frozenset()
    allowed_redirect_uris: tuple[str, ...] = ()
    extra_redirect_prefixes: tuple[str, ...] = ()
    max_session_ttl_seconds: int = DEFAULT_MAX_SESSION_TTL_SECONDS
    cimd_enabled: bool = False
    dcr_enabled: bool = True
    cimd_allowed_hosts: frozenset[str] = frozenset()
    refresh_store_backend: RefreshStoreBackend = "memory"
    firestore_project: str | None = None
    firestore_database: str = DEFAULT_FIRESTORE_DATABASE
    firestore_collection: str = DEFAULT_FIRESTORE_COLLECTION

    def __post_init__(self) -> None:
        if not self.cimd_enabled and not self.dcr_enabled:
            raise ValueError(
                "At least one client registration method must be enabled "
                "(set ADVOCU_MCP_CIMD=true or ADVOCU_MCP_DCR=true)."
            )
        if self.refresh_store_backend not in ("memory", "firestore"):
            raise ValueError(
                f"Invalid ADVOCU_MCP_REFRESH_STORE {self.refresh_store_backend!r}: expected 'memory' or 'firestore'."
            )
        if self.refresh_store_backend == "firestore":
            if not self.firestore_project or not self.firestore_project.strip():
                raise ValueError(
                    "ADVOCU_MCP_REFRESH_STORE=firestore requires ADVOCU_MCP_FIRESTORE_PROJECT "
                    "(or GOOGLE_CLOUD_PROJECT) to be set."
                )
            _validate_firestore_project(self.firestore_project)
            _validate_firestore_database(self.firestore_database)
            _validate_firestore_collection(self.firestore_collection)

    @property
    def is_https(self) -> bool:
        return urlparse(self.base_url).scheme == "https"

    @property
    def resource_server_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def consent_url(self) -> str:
        return f"{self.base_url}{CONSENT_PATH}"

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
        allowed_subs = frozenset(_parse_csv(source.get("ADVOCU_MCP_ALLOWED_SUBS")))
        allowed_uris = tuple(
            _normalize_exact_redirect_uri(u) for u in _parse_csv(source.get("ADVOCU_MCP_ALLOWED_REDIRECT_URIS"))
        )
        extra_prefixes = tuple(
            _validate_redirect_prefix(p) for p in _parse_csv(source.get("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES"))
        )
        raw_max_days = source.get("ADVOCU_MCP_MAX_SESSION_DAYS", "").strip()
        if raw_max_days:
            try:
                max_days = int(raw_max_days)
            except ValueError as err:
                raise ValueError(
                    f"ADVOCU_MCP_MAX_SESSION_DAYS must be a positive integer (got {raw_max_days!r})"
                ) from err
            if max_days < 1:
                raise ValueError(f"ADVOCU_MCP_MAX_SESSION_DAYS must be a positive integer (got {raw_max_days!r})")
            max_session_ttl_seconds = max_days * 24 * 3600
        else:
            max_session_ttl_seconds = DEFAULT_MAX_SESSION_TTL_SECONDS
        cimd_enabled = _parse_bool_env(source.get("ADVOCU_MCP_CIMD"), default=False, name="ADVOCU_MCP_CIMD")
        dcr_enabled = _parse_bool_env(source.get("ADVOCU_MCP_DCR"), default=True, name="ADVOCU_MCP_DCR")
        cimd_allowed_hosts = frozenset(
            _validate_cimd_allowed_host(h) for h in _parse_csv(source.get("ADVOCU_MCP_CIMD_ALLOWED_HOSTS"))
        )
        raw_refresh_store = source.get("ADVOCU_MCP_REFRESH_STORE", "").strip().lower() or "memory"
        if raw_refresh_store not in ("memory", "firestore"):
            raise ValueError(
                f"Invalid ADVOCU_MCP_REFRESH_STORE {raw_refresh_store!r}: expected 'memory' or 'firestore'."
            )
        refresh_store_backend: RefreshStoreBackend = "firestore" if raw_refresh_store == "firestore" else "memory"
        raw_fs_project = (
            source.get("ADVOCU_MCP_FIRESTORE_PROJECT", "").strip()
            or source.get("GOOGLE_CLOUD_PROJECT", "").strip()
            or None
        )
        raw_fs_database = source.get("ADVOCU_MCP_FIRESTORE_DATABASE", "").strip() or DEFAULT_FIRESTORE_DATABASE
        raw_fs_collection = source.get("ADVOCU_MCP_FIRESTORE_COLLECTION", "").strip() or DEFAULT_FIRESTORE_COLLECTION
        if refresh_store_backend == "firestore":
            if not raw_fs_project:
                raise ValueError(
                    "ADVOCU_MCP_REFRESH_STORE=firestore requires ADVOCU_MCP_FIRESTORE_PROJECT "
                    "(or GOOGLE_CLOUD_PROJECT) to be set."
                )
            firestore_project: str | None = _validate_firestore_project(raw_fs_project)
            firestore_database = _validate_firestore_database(raw_fs_database)
            firestore_collection = _validate_firestore_collection(raw_fs_collection)
        else:
            firestore_project = raw_fs_project
            firestore_database = raw_fs_database
            firestore_collection = raw_fs_collection
        return cls(
            base_url=normalized_base,
            google_client_id=client_id,
            google_client_secret=client_secret,
            signing_key=signing_key,
            allowed_emails=emails,
            allowed_subs=allowed_subs,
            allowed_redirect_uris=allowed_uris,
            extra_redirect_prefixes=extra_prefixes,
            max_session_ttl_seconds=max_session_ttl_seconds,
            cimd_enabled=cimd_enabled,
            dcr_enabled=dcr_enabled,
            cimd_allowed_hosts=cimd_allowed_hosts,
            refresh_store_backend=refresh_store_backend,
            firestore_project=firestore_project,
            firestore_database=firestore_database,
            firestore_collection=firestore_collection,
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
            "client_registration_options": ClientRegistrationOptions(enabled=config.dcr_enabled),
            "revocation_options": RevocationOptions(enabled=False),
        }
    )


class GoogleOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """Single-owner OAuth 2.1 authorization server backed by Google sign-in."""

    def __init__(
        self,
        config: GoogleAuthConfig,
        *,
        verify_google_id_token: GoogleIdTokenVerifier | None = None,
        cimd_resolver: HostResolver | None = None,
        cimd_transport: httpx.AsyncBaseTransport | None = None,
        cimd_clock: Callable[[], float] | None = None,
        refresh_store: RefreshTokenStore | None = None,
    ) -> None:
        self.config = config
        self._verify_google_id_token = verify_google_id_token or verify_google_id_token_default
        self._cimd_fetcher = CIMDMetadataFetcher(
            allowed_hosts=config.cimd_allowed_hosts,
            resolver=cimd_resolver,
            transport=cimd_transport,
            clock=cimd_clock,
        )
        if refresh_store is not None:
            self._refresh_store: RefreshTokenStore = refresh_store
        elif config.refresh_store_backend == "firestore":
            if not config.firestore_project:
                raise ValueError("ADVOCU_MCP_FIRESTORE_PROJECT is required when refresh_store_backend='firestore'")
            self._refresh_store = FirestoreRefreshTokenStore(
                project_id=config.firestore_project,
                database=config.firestore_database,
                collection=config.firestore_collection,
            )
        else:
            if os.environ.get("K_SERVICE", "").strip():
                logger.warning(
                    "Running on Cloud Run with the in-memory refresh token store; public-client "
                    "sessions will not survive cold starts or redeploys. Set "
                    "ADVOCU_MCP_REFRESH_STORE=firestore to persist rotating refresh tokens across restarts."
                )
            self._refresh_store = InMemoryRefreshTokenStore()

    def is_email_allowed(self, email: str | None) -> bool:
        """Return True if ``email`` is in the configured allowlist (case-insensitive)."""
        if not email:
            return False
        return email.strip().lower() in self.config.allowed_emails

    def is_sub_allowed(self, google_sub: str | None) -> bool:
        """Return True if Google account ``sub`` pinning is disabled or ``google_sub`` matches."""
        if not self.config.allowed_subs:
            return True
        if not isinstance(google_sub, str) or not google_sub.strip():
            return False
        return google_sub.strip() in self.config.allowed_subs

    def _email_log_id(self, email: str | None) -> str:
        # Never log full email addresses; use a short keyed HMAC for correlation.
        return email_log_id(email, self.config.signing_key)

    def _remaining_session_seconds(self, auth_time: int, *, now: int | None = None) -> int:
        current = int(time.time()) if now is None else now
        return (auth_time + self.config.max_session_ttl_seconds) - current

    @staticmethod
    def _extract_auth_time(claims: Mapping[str, Any]) -> int:
        raw = claims.get("auth_time")
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return int(claims["iat"])

    def _is_redirect_allowed(self, uri: str) -> bool:
        return is_allowed_redirect_uri(
            uri,
            self.config.extra_redirect_prefixes,
            allowed_uris=self.config.allowed_redirect_uris,
        )

    @property
    def consent_cookie_name(self) -> str:
        """Cookie name for the consent CSRF token (``__Host-`` on HTTPS, plain on loopback HTTP)."""
        return _CONSENT_COOKIE_HTTPS if self.config.is_https else _CONSENT_COOKIE_HTTP

    @property
    def signin_cookie_name(self) -> str:
        """Cookie that binds the Google sign-in state to the browser that approved consent."""
        return _SIGNIN_COOKIE_HTTPS if self.config.is_https else _SIGNIN_COOKIE_HTTP

    def _hash_signin_nonce(self, nonce: str) -> str:
        return hmac.new(
            self.config.signing_key.encode("utf-8"),
            b"advocu-mcp-signin-binding:" + nonce.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _clear_signin_cookie(self, response: Response) -> None:
        response.delete_cookie(
            key=self.signin_cookie_name,
            path="/",
            secure=self.config.is_https,
            httponly=True,
            samesite="lax",
        )

    def _derive_client_secret(self, client_id: str) -> str:
        return hmac.new(
            self.config.signing_key.encode("utf-8"),
            b"advocu-mcp-client-secret:" + client_id.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _hash_csrf_token(self, token: str) -> str:
        return hmac.new(
            self.config.signing_key.encode("utf-8"),
            b"advocu-mcp-consent-csrf:" + token.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _consent_security_headers(self, *, style_nonce: str | None = None) -> dict[str, str]:
        if style_nonce is not None:
            csp = (
                "default-src 'none'; script-src 'none'; object-src 'none'; base-uri 'none'; "
                f"style-src 'nonce-{style_nonce}'; frame-ancestors 'none'"
            )
        else:
            csp = "default-src 'none'; frame-ancestors 'none'"
        return {
            "Content-Security-Policy": csp,
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Cache-Control": "no-store",
        }

    def _clear_consent_cookie(self, response: Response) -> None:
        response.delete_cookie(
            key=self.consent_cookie_name,
            path="/",
            secure=self.config.is_https,
            httponly=True,
            samesite="lax",
        )

    def _validate_consent_state(self, raw_state: str | None) -> tuple[dict[str, Any] | None, Response | None]:
        if not raw_state:
            return None, JSONResponse(
                {"error": "invalid_request", "error_description": "Missing OAuth consent state"},
                status_code=400,
                headers=self._consent_security_headers(),
            )
        claims = self._decode_jwt(raw_state, expected_typ=_TYP_CONSENT, require_exp=True)
        if claims is None:
            return None, JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid or expired OAuth consent state"},
                status_code=400,
                headers=self._consent_security_headers(),
            )
        redirect_uri = claims.get("redirect_uri")
        client_id = claims.get("client_id")
        code_challenge = claims.get("code_challenge")
        if (
            not isinstance(redirect_uri, str)
            or not isinstance(client_id, str)
            or not isinstance(code_challenge, str)
            or not self._is_redirect_allowed(redirect_uri)
        ):
            return None, JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid redirect_uri in OAuth consent state"},
                status_code=400,
                headers=self._consent_security_headers(),
            )
        return claims, None

    def _encode_jwt(
        self,
        payload: dict[str, Any],
        *,
        typ: str,
        ttl_seconds: int | None = None,
        audience: str | None = None,
        jti: str | None = None,
        now: int | None = None,
    ) -> str:
        issued_at = int(time.time()) if now is None else now
        claims: dict[str, Any] = {
            **payload,
            "iss": self.config.base_url,
            "typ": typ,
            "iat": issued_at,
            "jti": jti if jti is not None else secrets.token_urlsafe(24),
        }
        if ttl_seconds is not None:
            claims["exp"] = issued_at + ttl_seconds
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
        user_agent = _REQUEST_USER_AGENT.get() or "<unknown>"
        if not uris:
            logger.warning("Rejected /register: missing redirect_uris (user_agent=%r)", user_agent)
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="At least one redirect_uri is required",
            )

        allowed_uris = [uri for uri in uris if self._is_redirect_allowed(str(uri))]
        rejected_uris = [str(uri) for uri in uris if not self._is_redirect_allowed(str(uri))]

        if not allowed_uris:
            logger.warning(
                "Rejected /register: no allowed redirect_uris (rejected=%s, user_agent=%r)",
                rejected_uris,
                user_agent,
            )
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="None of the requested redirect_uris are permitted by this server",
            )

        if rejected_uris:
            logger.info(
                "Filtered /register redirect_uris: kept=%d dropped=%s user_agent=%r",
                len(allowed_uris),
                rejected_uris,
                user_agent,
            )
            # RFC 7591 allows returning the reduced server-approved redirect_uris list.
            client_info.redirect_uris = allowed_uris

        client_jwt = self._encode_jwt(
            {
                "redirect_uris": [str(u) for u in allowed_uris],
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
        if client_id.startswith("https://"):
            if not self.config.cimd_enabled:
                return None
            doc = await self._cimd_fetcher.fetch(client_id)
            if doc is None:
                return None

            allowed_uris = [uri for uri in doc.redirect_uris if self._is_redirect_allowed(uri)]
            dropped_count = len(doc.redirect_uris) - len(allowed_uris)
            if dropped_count:
                logger.info(
                    "Filtered CIMD redirect_uris for host=%s: kept=%d dropped=%d",
                    doc.host,
                    len(allowed_uris),
                    dropped_count,
                )
            if not allowed_uris:
                logger.warning("Rejected CIMD client for host=%s reason=no_allowed_redirect_uris", doc.host)
                return None

            cimd_client = CIMDClientInformation.model_validate(
                {
                    "client_id": doc.client_id,
                    "client_secret": None,
                    "client_secret_expires_at": None,
                    "redirect_uris": allowed_uris,
                    "token_endpoint_auth_method": "none",
                    "grant_types": list(doc.grant_types),
                    "response_types": list(doc.response_types),
                    "client_name": doc.client_name,
                }
            )
            cimd_client._cimd_host = doc.host
            cimd_client._redirect_allowed_checker = self._is_redirect_allowed
            return cimd_client

        claims = self._decode_jwt(client_id, expected_typ=_TYP_CLIENT, require_exp=False)
        if claims is None:
            return None

        raw_uris = claims.get("redirect_uris")
        if not isinstance(raw_uris, list) or not raw_uris:
            return None
        if not all(isinstance(u, str) and self._is_redirect_allowed(u) for u in raw_uris):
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
        if not self._is_redirect_allowed(redirect_str):
            raise AuthorizeError(
                error="invalid_request",
                error_description="Redirect URI is not permitted by this server",
            )
        try:
            client.validate_redirect_uri(params.redirect_uri)
        except InvalidRedirectUriError as err:
            raise AuthorizeError(
                error="invalid_request",
                error_description=str(err),
            ) from None
        resource = self._validate_resource(params.resource)

        # Mint a consent-scoped JWT so /oauth/google/callback will not accept it until the
        # owner explicitly approves this client on the server's own consent screen.
        consent_payload: dict[str, Any] = {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uri": redirect_str,
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "code_challenge": params.code_challenge,
            "client_state": params.state,
            "scopes": list(params.scopes or []),
            "resource": resource,
        }
        if isinstance(client, CIMDClientInformation) and client.cimd_host:
            consent_payload["cimd_host"] = client.cimd_host
        consent_jwt = self._encode_jwt(
            consent_payload,
            typ=_TYP_CONSENT,
            ttl_seconds=STATE_TTL_SECONDS,
        )
        return f"{self.config.consent_url}?{urlencode({'state': consent_jwt})}"

    async def handle_consent(self, request: StarletteRequest) -> Response:
        """Render or process the per-client consent page (mitigates OAuth confused deputy)."""
        method = request.method.upper()
        if method == "GET":
            return await self.handle_consent_get(request)
        if method == "POST":
            return await self.handle_consent_post(request)
        return JSONResponse(
            {"error": "invalid_request", "error_description": "Method not allowed"},
            status_code=405,
            headers=self._consent_security_headers(),
        )

    async def handle_consent_get(self, request: StarletteRequest) -> Response:
        """Render the per-client consent screen and set a SameSite=Lax HttpOnly CSRF cookie."""
        raw_state = request.query_params.get("state")
        claims, error_response = self._validate_consent_state(raw_state)
        if error_response is not None or claims is None or raw_state is None:
            return error_response or JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid OAuth consent state"},
                status_code=400,
                headers=self._consent_security_headers(),
            )

        redirect_uri = str(claims["redirect_uri"])
        parsed_redirect = urlparse(redirect_uri)
        redirect_host = parsed_redirect.netloc or parsed_redirect.hostname or redirect_uri

        raw_name = claims.get("client_name")
        clean_name = (
            raw_name.strip()[:_MAX_CLIENT_NAME_DISPLAY] if isinstance(raw_name, str) and raw_name.strip() else ""
        )
        escaped_host = html.escape(redirect_host, quote=True)
        escaped_uri = html.escape(redirect_uri, quote=True)
        if clean_name:
            escaped_name = html.escape(clean_name, quote=True)
            prompt_html = (
                f"Allow <strong>{escaped_name}</strong> (<code>{escaped_host}</code>) "
                "to access your Advocu account through this server?"
            )
        else:
            prompt_html = (
                f"Allow an unnamed MCP client (<code>{escaped_host}</code>) "
                "to access your Advocu account through this server?"
            )

        raw_cimd_host = claims.get("cimd_host")
        cimd_host_html = ""
        if isinstance(raw_cimd_host, str) and raw_cimd_host.strip():
            escaped_cimd_host = html.escape(raw_cimd_host.strip(), quote=True)
            cimd_host_html = f'    <p class="note">Verified client ID host: <code>{escaped_cimd_host}</code></p>\n'

        loopback_warn_html = ""
        if _is_loopback_http_uri(redirect_uri):
            loopback_warn_html = (
                '    <p class="warn"><strong>Localhost callback warning:</strong> '
                "Any app on this computer can use this callback. Approve only if you started "
                "this sign-in just now.</p>\n"
            )

        csrf_token = secrets.token_urlsafe(32)
        csrf_hash = self._hash_csrf_token(csrf_token)
        style_nonce = secrets.token_urlsafe(16)
        escaped_state = html.escape(raw_state, quote=True)
        escaped_csrf_hash = html.escape(csrf_hash, quote=True)
        escaped_action = html.escape(CONSENT_PATH, quote=True)

        body = (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            '  <meta charset="utf-8">\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "  <title>Authorize Advocu MCP Access</title>\n"
            f'  <style nonce="{style_nonce}">'
            "body{font-family:system-ui,-apple-system,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1.25rem;"
            "color:#1f2937;line-height:1.5}"
            ".card{border:1px solid #d1d5db;border-radius:10px;padding:1.5rem;background:#fff}"
            "h1{font-size:1.25rem;margin-top:0}"
            "code{background:#f3f4f6;padding:0.1rem 0.35rem;border-radius:4px;word-break:break-all}"
            ".note{font-size:0.9rem;color:#4b5563}"
            ".warn{font-size:0.9rem;color:#92400e;background:#fffbeb;border:1px solid #fcd34d;"
            "border-radius:6px;padding:0.65rem 0.85rem}"
            ".actions{display:flex;gap:0.75rem;margin-top:1.25rem}"
            "button{padding:0.6rem 1.1rem;border-radius:6px;font-size:0.95rem;cursor:pointer;border:1px solid #d1d5db}"
            ".approve{background:#111827;color:#fff;border-color:#111827}"
            ".deny{background:#fff;color:#1f2937}"
            "</style>\n"
            "</head>\n"
            "<body>\n"
            '  <main class="card">\n'
            "    <h1>Authorize Advocu MCP Client</h1>\n"
            f"    <p>{prompt_html}</p>\n"
            f"{cimd_host_html}"
            f'    <p class="note">Callback URL: <code>{escaped_uri}</code></p>\n'
            f"{loopback_warn_html}"
            '    <p class="note">Only approve if you personally started this connection. '
            "Next, you will sign in with Google to confirm your owner account.</p>\n"
            f'    <form method="post" action="{escaped_action}">\n'
            f'      <input type="hidden" name="state" value="{escaped_state}">\n'
            f'      <input type="hidden" name="csrf_hash" value="{escaped_csrf_hash}">\n'
            '      <div class="actions">\n'
            '        <button class="approve" type="submit" name="decision" value="approve">'
            "Approve &amp; Continue to Google</button>\n"
            '        <button class="deny" type="submit" name="decision" value="deny">Deny</button>\n'
            "      </div>\n"
            "    </form>\n"
            "  </main>\n"
            "</body>\n"
            "</html>\n"
        )
        response = HTMLResponse(
            content=body,
            status_code=200,
            headers=self._consent_security_headers(style_nonce=style_nonce),
        )
        response.set_cookie(
            key=self.consent_cookie_name,
            value=csrf_token,
            max_age=STATE_TTL_SECONDS,
            path="/",
            secure=self.config.is_https,
            httponly=True,
            samesite="lax",
        )
        return response

    async def handle_consent_post(self, request: StarletteRequest) -> Response:
        """Verify CSRF cookie + signed consent state, then redirect to Google or return access_denied."""
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Expected application/x-www-form-urlencoded body"},
                status_code=400,
                headers=self._consent_security_headers(),
            )
        raw_body = await request.body()
        if len(raw_body) > _MAX_CONSENT_FORM_BYTES:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Consent form body too large"},
                status_code=413,
                headers=self._consent_security_headers(),
            )
        try:
            parsed_form = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid UTF-8 form body"},
                status_code=400,
                headers=self._consent_security_headers(),
            )

        raw_state = (parsed_form.get("state") or [""])[0]
        form_csrf_hash = (parsed_form.get("csrf_hash") or [""])[0]
        decision = (parsed_form.get("decision") or [""])[0].strip().lower()

        claims, error_response = self._validate_consent_state(raw_state)
        if error_response is not None or claims is None:
            return error_response or JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid OAuth consent state"},
                status_code=400,
                headers=self._consent_security_headers(),
            )

        cookie_token = request.cookies.get(self.consent_cookie_name)
        if (
            not cookie_token
            or not form_csrf_hash
            or not hmac.compare_digest(self._hash_csrf_token(cookie_token), form_csrf_hash)
        ):
            logger.warning("Consent submission rejected due to missing or mismatched CSRF cookie")
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid or missing consent session cookie"},
                status_code=403,
                headers=self._consent_security_headers(),
            )

        redirect_uri = str(claims["redirect_uri"])
        client_state = claims.get("client_state")
        redirect_host = urlparse(redirect_uri).netloc or urlparse(redirect_uri).hostname or ""

        if decision == "deny":
            logger.info("Client consent denied for redirect_host=%s", redirect_host)
            target = construct_redirect_uri(
                redirect_uri,
                error="access_denied",
                error_description="User denied client authorization",
                state=client_state if isinstance(client_state, str) else None,
            )
            deny_resp = RedirectResponse(url=target, status_code=302, headers=self._consent_security_headers())
            self._clear_consent_cookie(deny_resp)
            return deny_resp

        if decision != "approve":
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid consent decision"},
                status_code=400,
                headers=self._consent_security_headers(),
            )

        logger.info("Client consent approved for redirect_host=%s; redirecting to Google", redirect_host)
        # Bind the Google state to this browser so an approved sign-in link can't be
        # handed to someone else (who would skip the consent screen).
        signin_nonce = secrets.token_urlsafe(32)
        state_jwt = self._encode_jwt(
            {
                "browser_binding": self._hash_signin_nonce(signin_nonce),
                "client_id": claims["client_id"],
                "redirect_uri": redirect_uri,
                "redirect_uri_provided_explicitly": bool(claims.get("redirect_uri_provided_explicitly", True)),
                "code_challenge": claims["code_challenge"],
                "client_state": client_state,
                "scopes": list(claims.get("scopes") or []),
                "resource": claims.get("resource") or self.config.resource_server_url,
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
        approve_resp = RedirectResponse(
            url=f"{GOOGLE_AUTH_URL}?{query}",
            status_code=302,
            headers=self._consent_security_headers(),
        )
        self._clear_consent_cookie(approve_resp)
        approve_resp.set_cookie(
            key=self.signin_cookie_name,
            value=signin_nonce,
            max_age=STATE_TTL_SECONDS,
            path="/",
            secure=self.config.is_https,
            httponly=True,
            samesite="lax",
        )
        return approve_resp

    async def handle_google_callback(self, request: StarletteRequest) -> Response:
        """Complete Google sign-in and redirect the authorization code to the client.

        Verifies the signed state and that this browser started the sign-in
        (returning HTTP 400 without redirecting or calling Google if unbound),
        exchanges Google's authorization code, checks the email and optional
        Google account ``sub`` allowlists, and redirects back to the client's
        callback URI.
        """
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

        expected_binding = state_claims.get("browser_binding")
        signin_nonce = request.cookies.get(self.signin_cookie_name, "")
        if (
            not isinstance(expected_binding, str)
            or not signin_nonce
            or not hmac.compare_digest(self._hash_signin_nonce(signin_nonce), expected_binding)
        ):
            # Not the browser that approved consent: stop here rather than redirect to the client.
            logger.warning("Google callback rejected: sign-in state is not bound to this browser")
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "error_description": "Sign-in was not started in this browser; start again from your MCP client",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        redirect_uri = state_claims.get("redirect_uri")
        client_id = state_claims.get("client_id")
        client_state = state_claims.get("client_state")
        if (
            not isinstance(redirect_uri, str)
            or not isinstance(client_id, str)
            or not self._is_redirect_allowed(redirect_uri)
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
        except Exception:  # never leak upstream token payloads or secrets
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
        raw_google_sub = id_claims.get("sub")
        normalized_email = email.strip().lower() if isinstance(email, str) else ""
        normalized_sub = raw_google_sub.strip() if isinstance(raw_google_sub, str) else ""

        if (
            email_verified is not True
            or not self.is_email_allowed(normalized_email)
            or not self.is_sub_allowed(normalized_sub)
        ):
            logger.warning("Sign-in denied for email_hash=%s", self._email_log_id(normalized_email))
            target = construct_redirect_uri(
                redirect_uri,
                error="access_denied",
                error_description="This Google account is not authorized for this server",
                state=client_state if isinstance(client_state, str) else None,
            )
            return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})

        if not self.config.allowed_subs and normalized_sub:
            logger.info(
                "Sign-in approved for email_hash=%s google_sub=%s",
                self._email_log_id(normalized_email),
                normalized_sub,
            )
        else:
            logger.info("Sign-in approved for email_hash=%s", self._email_log_id(normalized_email))

        code_payload: dict[str, Any] = {
            "client_id": client_id,
            "sub": normalized_email,
            "auth_time": int(time.time()),
            "code_challenge": state_claims["code_challenge"],
            "redirect_uri": redirect_uri,
            "redirect_uri_provided_explicitly": bool(state_claims.get("redirect_uri_provided_explicitly", True)),
            "scopes": list(state_claims.get("scopes") or []),
            "resource": state_claims.get("resource") or self.config.resource_server_url,
        }
        if normalized_sub:
            code_payload["google_sub"] = normalized_sub
        auth_code_jwt = self._encode_jwt(
            code_payload,
            typ=_TYP_CODE,
            ttl_seconds=AUTH_CODE_TTL_SECONDS,
        )
        target = construct_redirect_uri(
            redirect_uri,
            code=auth_code_jwt,
            state=client_state if isinstance(client_state, str) else None,
        )
        ok_resp = RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})
        self._clear_signin_cookie(ok_resp)
        return ok_resp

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

    @staticmethod
    def _is_public_client(client: OAuthClientInformationFull) -> bool:
        return client.token_endpoint_auth_method == "none"

    def _mint_tokens(
        self,
        *,
        client_id: str,
        email: str,
        scopes: list[str],
        resource: str | None,
        google_sub: str | None = None,
        auth_time: int | None = None,
        family_id: str | None = None,
        refresh_jti: str | None = None,
        now: int | None = None,
    ) -> OAuthToken:
        issued_at = int(time.time()) if now is None else now
        effective_auth_time = issued_at if auth_time is None else auth_time
        remaining = self._remaining_session_seconds(effective_auth_time, now=issued_at)
        if remaining <= 0:
            raise TokenError(error="invalid_grant", error_description="Session lifetime expired; sign in again")

        access_ttl = min(ACCESS_TOKEN_TTL_SECONDS, remaining)
        refresh_ttl = min(REFRESH_TOKEN_TTL_SECONDS, remaining)
        target_resource = resource or self.config.resource_server_url
        base_claims: dict[str, Any] = {
            "client_id": client_id,
            "sub": email,
            "auth_time": effective_auth_time,
            "scopes": scopes,
            "resource": target_resource,
        }
        if google_sub:
            base_claims["google_sub"] = google_sub

        access_jwt = self._encode_jwt(
            base_claims,
            typ=_TYP_ACCESS,
            ttl_seconds=access_ttl,
            audience=target_resource,
            now=issued_at,
        )
        refresh_claims = {**base_claims, "fam": family_id} if family_id is not None else base_claims
        refresh_jwt = self._encode_jwt(
            refresh_claims,
            typ=_TYP_REFRESH,
            ttl_seconds=refresh_ttl,
            jti=refresh_jti,
            now=issued_at,
        )
        return OAuthToken(
            access_token=access_jwt,
            token_type="Bearer",
            expires_in=access_ttl,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh_jwt,
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        claims = self._decode_jwt(authorization_code.code, expected_typ=_TYP_CODE, require_exp=True)
        if claims is None or claims.get("client_id") != client.client_id:
            raise TokenError(error="invalid_grant", error_description="Invalid or expired authorization code")
        email = authorization_code.subject
        raw_sub = claims.get("google_sub")
        google_sub = raw_sub if isinstance(raw_sub, str) and raw_sub.strip() else None
        if not isinstance(email, str) or not self.is_email_allowed(email) or not self.is_sub_allowed(google_sub):
            logger.warning("Code exchange denied for email_hash=%s", self._email_log_id(email))
            raise TokenError(error="invalid_grant", error_description="Account is not authorized")
        auth_time = self._extract_auth_time(claims)
        now = int(time.time())
        remaining = self._remaining_session_seconds(auth_time, now=now)
        if remaining <= 0:
            raise TokenError(error="invalid_grant", error_description="Session lifetime expired; sign in again")

        family_id: str | None = None
        refresh_jti: str | None = None
        if self._is_public_client(client):
            family_id = secrets.token_urlsafe(24)
            refresh_jti = secrets.token_urlsafe(24)
            refresh_exp = now + min(REFRESH_TOKEN_TTL_SECONDS, remaining)
            await self._refresh_store.create_family(
                family_id=family_id,
                client_id=client.client_id,
                jti=refresh_jti,
                expires_at=refresh_exp,
            )

        return self._mint_tokens(
            client_id=client.client_id,
            email=email,
            scopes=list(authorization_code.scopes),
            resource=authorization_code.resource,
            google_sub=google_sub,
            auth_time=auth_time,
            family_id=family_id,
            refresh_jti=refresh_jti,
            now=now,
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
        claims = self._decode_jwt(refresh_token.token, expected_typ=_TYP_REFRESH, require_exp=True)
        if claims is None or claims.get("client_id") != client.client_id:
            raise TokenError(error="invalid_grant", error_description="Invalid or expired refresh token")
        email = refresh_token.subject
        raw_sub = claims.get("google_sub")
        google_sub = raw_sub if isinstance(raw_sub, str) and raw_sub.strip() else None
        if not isinstance(email, str) or not self.is_email_allowed(email) or not self.is_sub_allowed(google_sub):
            logger.warning("Token refresh denied for email_hash=%s", self._email_log_id(email))
            raise TokenError(error="invalid_grant", error_description="Account is no longer authorized")
        auth_time = self._extract_auth_time(claims)
        now = int(time.time())
        remaining = self._remaining_session_seconds(auth_time, now=now)
        if remaining <= 0:
            logger.warning(
                "Token refresh denied: max session lifetime exceeded for email_hash=%s",
                self._email_log_id(email),
            )
            raise TokenError(error="invalid_grant", error_description="Session lifetime expired; sign in again")

        family_id: str | None = None
        next_jti: str | None = None
        if self._is_public_client(client):
            raw_family = claims.get("fam")
            presented_jti = claims.get("jti")
            if (
                not isinstance(raw_family, str)
                or not raw_family
                or not isinstance(presented_jti, str)
                or not presented_jti
            ):
                logger.warning(
                    "Token refresh denied: public-client token missing rotation claims for email_hash=%s",
                    self._email_log_id(email),
                )
                raise TokenError(
                    error="invalid_grant",
                    error_description="Refresh token must be rotated; sign in again",
                )
            family_id = raw_family
            proposed_jti = secrets.token_urlsafe(24)
            next_refresh_exp = now + min(REFRESH_TOKEN_TTL_SECONDS, remaining)
            rotate_result = await self._refresh_store.rotate_family(
                family_id=family_id,
                client_id=client.client_id,
                presented_jti=presented_jti,
                new_jti=proposed_jti,
                expires_at=next_refresh_exp,
            )
            if rotate_result.outcome == "reused":
                logger.warning(
                    "Refresh token reuse detected; revoked family=%s for email_hash=%s",
                    family_id[:8],
                    self._email_log_id(email),
                )
                raise TokenError(
                    error="invalid_grant",
                    error_description="Refresh token has already been used; sign in again",
                )
            if rotate_result.outcome != "ok" or not rotate_result.active_jti:
                logger.warning(
                    "Token refresh denied: unknown or expired family=%s for email_hash=%s",
                    family_id[:8],
                    self._email_log_id(email),
                )
                raise TokenError(
                    error="invalid_grant",
                    error_description="Refresh token is no longer valid; sign in again",
                )
            next_jti = rotate_result.active_jti

        logger.info("Token refreshed for email_hash=%s", self._email_log_id(email))
        return self._mint_tokens(
            client_id=client.client_id,
            email=email,
            scopes=list(scopes),
            resource=refresh_token.resource,
            google_sub=google_sub,
            auth_time=auth_time,
            family_id=family_id,
            refresh_jti=next_jti,
            now=now,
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
        raw_sub = claims.get("google_sub")
        google_sub = raw_sub if isinstance(raw_sub, str) and raw_sub.strip() else None
        # Re-check the allowlist so removing an account takes effect immediately, not at token expiry.
        if not self.is_email_allowed(email) or not self.is_sub_allowed(google_sub):
            return None
        if "auth_time" in claims:
            raw_auth_time = claims["auth_time"]
            if (
                not isinstance(raw_auth_time, int)
                or isinstance(raw_auth_time, bool)
                or self._remaining_session_seconds(raw_auth_time) <= 0
            ):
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
        if isinstance(token, RefreshToken):
            claims = self._decode_jwt(token.token, expected_typ=_TYP_REFRESH, require_exp=False)
            if claims is not None:
                fam = claims.get("fam")
                if isinstance(fam, str) and fam:
                    await self._refresh_store.revoke_family(family_id=fam)
        return None


def _get_header(headers: Sequence[tuple[bytes, bytes]], name: bytes) -> str:
    target = name.lower()
    for key, value in headers:
        if key.lower() == target:
            return value.decode("latin-1")
    return ""


def _set_header(headers: Sequence[tuple[bytes, bytes]], name: bytes, value: bytes) -> list[tuple[bytes, bytes]]:
    target = name.lower()
    updated = [(k, v) for k, v in headers if k.lower() != target]
    updated.append((target, value))
    return updated


def _decode_basic_header(auth_header: str) -> tuple[str, str] | None:
    """Decode RFC 6749 §2.3.1 Basic credentials without raising on malformed input."""
    if not auth_header.startswith("Basic "):
        return None
    raw = auth_header[len("Basic ") :].strip()
    if not raw:
        return None
    try:
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
        client_id, client_secret = decoded.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return None
    return unquote(client_id), unquote(client_secret)


def _encode_basic_header(client_id: str, client_secret: str) -> bytes:
    """Encode RFC 6749 §2.3.1 Basic credentials matching MCP SDK's decoder."""
    token = f"{quote(client_id, safe='')}:{quote(client_secret, safe='')}"
    return b"Basic " + base64.b64encode(token.encode("utf-8"))


def _extract_error_code(body: bytes) -> str:
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "<non-json>"
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
        return parsed["error"]
    return "<unknown>"


async def _send_oauth_error(send: Any, status: int, error: str, description: str) -> None:
    payload = json.dumps({"error": error, "error_description": description}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"pragma", b"no-cache"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


class OAuthCompatMiddleware:
    """ASGI wrapper for OAuth metadata advertising, dual ``/token`` auth, and secret-free rejection logs.

    - Sets ``_REQUEST_USER_AGENT`` so ``register_client`` logs User-Agent on callback filtering/rejections.
    - Advertises ``client_id_metadata_document_supported: true`` on authorization server metadata when CIMD is enabled.
    - Accepts a registered secret client's ``client_secret`` in either the ``Authorization: Basic`` header
      or the ``application/x-www-form-urlencoded`` body, regardless of whether the client registered as
      ``client_secret_basic`` or ``client_secret_post``.
    - Logs ``/register`` rejections with the error code and ``User-Agent``, and ``/token`` rejections with
      the registered auth method, where the secret arrived, and ``User-Agent``, never logging secrets,
      codes, or tokens.
    """

    def __init__(self, app: Any, provider: GoogleOAuthProvider) -> None:
        self.app = app
        self.provider = provider

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_headers = scope.get("headers") or []
        user_agent = _get_header(raw_headers, b"user-agent") or "<unknown>"
        ua_token = _REQUEST_USER_AGENT.set(user_agent)
        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        try:
            if path == "/token" and method == "POST":
                await self._handle_token(scope, receive, send, user_agent)
            elif path == "/register" and method == "POST":
                await self._handle_register(scope, receive, send, user_agent)
            elif (
                method == "GET"
                and self.provider.config.cimd_enabled
                and (
                    path == "/.well-known/oauth-authorization-server"
                    or path.startswith("/.well-known/oauth-authorization-server/")
                )
            ):
                await self._handle_auth_server_metadata(scope, receive, send)
            else:
                await self.app(scope, receive, send)
        finally:
            _REQUEST_USER_AGENT.reset(ua_token)

    async def _handle_auth_server_metadata(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        # mcp 2.4 build_metadata has no CIMD flag; inject it into the 200 JSON response.
        start_message: dict[str, Any] | None = None
        chunks: list[bytes] = []

        async def buffering_send(message: dict[str, Any]) -> None:
            nonlocal start_message
            if message["type"] == "http.response.start":
                start_message = message
            elif message["type"] == "http.response.body":
                chunk = message.get("body") or b""
                if chunk:
                    chunks.append(chunk)
                if not message.get("more_body", False) and start_message is not None:
                    raw_body = b"".join(chunks)
                    status = int(start_message.get("status", 200))
                    headers = list(start_message.get("headers") or [])
                    if status == 200:
                        try:
                            data = json.loads(raw_body.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            data = None
                        if isinstance(data, dict):
                            data["client_id_metadata_document_supported"] = True
                            raw_body = json.dumps(data).encode("utf-8")
                            headers = _set_header(headers, b"content-length", str(len(raw_body)).encode("ascii"))
                    await send({**start_message, "headers": headers})
                    await send({"type": "http.response.body", "body": raw_body, "more_body": False})

        await self.app(scope, receive, buffering_send)

    async def _handle_register(self, scope: dict[str, Any], receive: Any, send: Any, user_agent: str) -> None:
        status_code = 200
        error_chunks: list[bytes] = []

        async def logging_send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
            elif message["type"] == "http.response.body" and status_code >= 400:
                chunk = message.get("body") or b""
                if chunk and sum(len(c) for c in error_chunks) < 16384:
                    error_chunks.append(chunk)
                if not message.get("more_body", False):
                    err_code = _extract_error_code(b"".join(error_chunks))
                    if err_code != "invalid_redirect_uri":
                        logger.warning(
                            "Rejected POST /register (HTTP %d): error=%s user_agent=%r",
                            status_code,
                            err_code,
                            user_agent,
                        )
            await send(message)

        await self.app(scope, receive, logging_send)

    async def _handle_token(self, scope: dict[str, Any], receive: Any, send: Any, user_agent: str) -> None:
        # Buffer request body so we can inspect/normalize client auth while keeping secrets out of logs.
        body_parts: list[bytes] = []
        total_bytes = 0
        more_body = True
        while more_body:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            chunk = event.get("body") or b""
            total_bytes += len(chunk)
            if total_bytes > _MAX_TOKEN_BODY_BYTES:
                logger.warning("Rejected POST /token (HTTP 413): body too large (user_agent=%r)", user_agent)
                await _send_oauth_error(send, 413, "invalid_request", "Token request body too large")
                return
            if chunk:
                body_parts.append(chunk)
            more_body = bool(event.get("more_body", False))

        raw_body = b"".join(body_parts)
        raw_headers = list(scope.get("headers") or [])
        auth_header = _get_header(raw_headers, b"authorization")
        content_type = _get_header(raw_headers, b"content-type").split(";", 1)[0].strip().lower()

        basic_id: str | None = None
        basic_secret: str | None = None
        basic_malformed = False
        if auth_header.startswith("Basic "):
            decoded = _decode_basic_header(auth_header)
            if decoded is None:
                basic_malformed = True
            else:
                basic_id, basic_secret = decoded

        form_pairs: list[tuple[str, str]] = []
        body_client_id: str | None = None
        body_client_secret: str | None = None
        if content_type == "application/x-www-form-urlencoded":
            try:
                form_pairs = parse_qsl(raw_body.decode("utf-8"), keep_blank_values=True)
            except UnicodeDecodeError:
                form_pairs = []
            for key, value in form_pairs:
                if key == "client_id" and body_client_id is None:
                    body_client_id = value
                elif key == "client_secret" and body_client_secret is None:
                    body_client_secret = value

        has_basic_secret = bool(basic_secret)
        has_body_secret = bool(body_client_secret)
        if basic_malformed:
            secret_arrival = "header_malformed"
        elif has_basic_secret and has_body_secret:
            secret_arrival = "both"
        elif has_basic_secret:
            secret_arrival = "header"
        elif has_body_secret:
            secret_arrival = "body"
        else:
            secret_arrival = "missing"

        lookup_client_id = body_client_id or basic_id
        client = await self.provider.get_client(lookup_client_id) if lookup_client_id else None
        registered_method = client.token_endpoint_auth_method if client is not None else "<unknown>"

        # Reject conflicting credentials when both header and body are supplied.
        if basic_id and body_client_id and basic_id != body_client_id:
            logger.warning(
                "Rejected POST /token (HTTP 401): error=invalid_client registered_auth_method=%s "
                "secret_arrival=%s reason=client_id_mismatch user_agent=%r",
                registered_method,
                secret_arrival,
                user_agent,
            )
            await _send_oauth_error(
                send,
                401,
                "invalid_client",
                "Client ID mismatch between Authorization header and request body",
            )
            return

        if (
            has_basic_secret
            and has_body_secret
            and basic_secret is not None
            and body_client_secret is not None
            and not hmac.compare_digest(basic_secret.encode("utf-8"), body_client_secret.encode("utf-8"))
        ):
            logger.warning(
                "Rejected POST /token (HTTP 401): error=invalid_client registered_auth_method=%s "
                "secret_arrival=both_mismatch user_agent=%r",
                registered_method,
                user_agent,
            )
            await _send_oauth_error(
                send,
                401,
                "invalid_client",
                "Conflicting client_secret in Authorization header and request body",
            )
            return

        forwarded_headers = raw_headers
        forwarded_body = raw_body
        headers_changed = False

        # Forward body-supplied secret as Basic auth for clients registered with client_secret_basic.
        if (
            client is not None
            and client.token_endpoint_auth_method == "client_secret_basic"
            and has_body_secret
            and not has_basic_secret
            and not basic_malformed
            and body_client_id
            and body_client_secret is not None
        ):
            forwarded_headers = _set_header(
                forwarded_headers,
                b"authorization",
                _encode_basic_header(body_client_id, body_client_secret),
            )
            headers_changed = True

        # Forward Basic-header secret in the form body for clients registered with client_secret_post.
        if (
            content_type == "application/x-www-form-urlencoded"
            and client is not None
            and client.token_endpoint_auth_method == "client_secret_post"
            and has_basic_secret
            and not has_body_secret
            and not basic_malformed
            and basic_id
            and basic_secret is not None
        ):
            updated_pairs = [(k, v) for k, v in form_pairs if k != "client_secret"]
            updated_pairs.append(("client_secret", basic_secret))
            forwarded_body = urlencode(updated_pairs).encode("utf-8")
            forwarded_headers = _set_header(
                forwarded_headers,
                b"content-length",
                str(len(forwarded_body)).encode("ascii"),
            )
            headers_changed = True

        forwarded_scope = {**scope, "headers": forwarded_headers} if headers_changed else scope

        sent_body = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": forwarded_body, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        status_code = 200
        error_chunks: list[bytes] = []

        async def logging_send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
            elif message["type"] == "http.response.body" and status_code >= 400:
                chunk = message.get("body") or b""
                if chunk and sum(len(c) for c in error_chunks) < 16384:
                    error_chunks.append(chunk)
                if not message.get("more_body", False):
                    err_code = _extract_error_code(b"".join(error_chunks))
                    logger.warning(
                        "Rejected POST /token (HTTP %d): error=%s registered_auth_method=%s "
                        "secret_arrival=%s user_agent=%r",
                        status_code,
                        err_code,
                        registered_method,
                        secret_arrival,
                        user_agent,
                    )
            await send(message)

        await self.app(forwarded_scope, replay_receive, logging_send)
