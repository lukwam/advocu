"""HTTP transport for the sync and async Advocu clients.

Client operations are written once, as generators that yield ``Request``s and
receive decoded responses. ``run_sync`` drives one with an ``httpx.Client`` and
``run_async`` with an ``httpx.AsyncClient``, so both clients share every URL,
parser, rate limit, retry and error rule.
"""

import asyncio
import datetime
import email.utils
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Generator
from typing import TypeVar

import httpx

from advocu.exceptions import AdvocuAuthenticationError
from advocu.exceptions import AdvocuHTTPError
from advocu.exceptions import AdvocuNotFoundError
from advocu.exceptions import AdvocuParseError
from advocu.exceptions import AdvocuRateLimitError
from advocu.exceptions import AdvocuValidationError

logger = logging.getLogger("advocu")

ADVOCU_API_ROOT = "https://api.advocu.com/personal-api/v1"
DEFAULT_COMMUNITY = "gde"
BASE_URL_ENV = "ADVOCU_BASE_URL"
API_URL_ENV = "ADVOCU_API_URL"
DEFAULT_RATE_LIMIT = 30
RATE_LIMIT_WINDOW = 60.0
RETRY_STATUSES = (429, 500, 502, 503, 504)
#: The longest exponential backoff waits between retries.
BACKOFF_CAP = 60
#: The longest Retry-After the client waits for before raising immediately.
RETRY_AFTER_LIMIT = 300

T = TypeVar("T")


def resolve_base_url() -> str | None:
    """Return an explicit API base URL override from environment, if set."""
    return os.environ.get(BASE_URL_ENV) or os.environ.get(API_URL_ENV) or None


@dataclass
class Request:
    """One HTTP request to the Advocu Personal API.

    ``url`` is relative to the client's ``base_url`` (starting with ``/``).
    ``method`` is ``"GET"``, ``"POST"`` or ``"PATCH"``.
    """

    url: str
    method: str = "GET"
    params: dict[str, Any] = field(default_factory=dict)
    json: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    not_found: str | None = None


Operation = Generator[Request, Any, T]


class RateLimiter:
    """Sliding-window rate limiter matching Advocu's 30 requests / minute cap.

    The first ``max_requests`` requests within ``window`` seconds run without
    any delay. Once the window is full, subsequent requests sleep just until
    the oldest recorded timestamp falls out of the window.
    """

    def __init__(self, max_requests: int | None = DEFAULT_RATE_LIMIT, window: float = RATE_LIMIT_WINDOW):
        self.max_requests = max_requests
        self.window = window
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def _reserve(self) -> float:
        """Reserve a slot or return the seconds to wait before trying again."""
        if not self.max_requests or self.max_requests <= 0:
            return 0.0
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()
            if len(self._timestamps) < self.max_requests:
                self._timestamps.append(now)
                return 0.0
            return max(0.0, self.window - (now - self._timestamps[0]))

    def acquire_sync(self) -> None:
        while True:
            wait = self._reserve()
            if wait <= 0:
                return
            time.sleep(wait)

    async def acquire_async(self) -> None:
        while True:
            wait = self._reserve()
            if wait <= 0:
                return
            await asyncio.sleep(wait)


@dataclass
class Settings:
    """Shared request settings for sync and async clients."""

    token: str | None
    user_agent: str
    base_url: str = f"{ADVOCU_API_ROOT}/{DEFAULT_COMMUNITY}"
    retries: int = 3
    backoff: float = 0.5
    rate_limiter: RateLimiter = field(default_factory=RateLimiter)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def retry_after(response: httpx.Response) -> float | None:
    """Return the seconds a response's Retry-After asks to wait (seconds or
    an HTTP date), or None if absent or malformed."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return max(0.0, seconds) if math.isfinite(seconds) else None
    try:
        when = email.utils.parsedate_to_datetime(value)
        return max(0.0, (when - _utcnow()).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _delay(settings: Settings, attempt: int, response: httpx.Response | None) -> float:
    """The wait before the next attempt: exponential backoff (capped at
    BACKOFF_CAP), or the response's Retry-After when longer."""
    wait = min(settings.backoff * (2**attempt), BACKOFF_CAP)
    after = retry_after(response) if response is not None else None
    return max(wait, after or 0)


def _should_retry(settings: Settings, request: Request, attempt: int, response: httpx.Response | None) -> bool:
    if attempt >= settings.retries:
        return False
    method = request.method.upper()
    if response is None:
        # Never retry POST on transport errors to avoid creating duplicate drafts.
        return method != "POST"
    if method == "POST":
        # Only retry POST on 429 (rejected before creation).
        if response.status_code != 429:
            return False
    elif response.status_code not in RETRY_STATUSES:
        return False
    after = retry_after(response)
    return after is None or after <= RETRY_AFTER_LIMIT


def _build(settings: Settings, request: Request) -> dict[str, Any]:
    base = settings.base_url.rstrip("/")
    url = request.url if request.url.startswith(("https://", "http://")) else base + request.url
    headers = {
        "User-Agent": settings.user_agent,
        "Accept": "application/json",
        **request.headers,
    }
    if settings.token and url.startswith(base + "/"):
        headers["Authorization"] = f"Bearer {settings.token}"
    params = {k: v for k, v in request.params.items() if v is not None}
    kwargs: dict[str, Any] = {
        "method": request.method.upper(),
        "url": url,
        "params": params,
        "headers": headers,
    }
    if request.json is not None:
        headers["Content-Type"] = "application/json"
        kwargs["json"] = request.json
    return kwargs


def scrub_secret(value: Any, secret: str | None) -> Any:
    """Recursively redact ``secret`` from strings and JSON-like structures."""
    if not secret or len(secret) < 4:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [scrub_secret(item, secret) for item in value]
    if isinstance(value, dict):
        return {k: scrub_secret(v, secret) for k, v in value.items()}
    return value


def _error_details(response: httpx.Response, token: str | None = None) -> tuple[Any, str | None]:
    """Extract JSON error details and a concise summary if present, redacting any echoed token."""
    try:
        body = response.json()
    except ValueError:
        return None, None
    body = scrub_secret(body, token)
    if isinstance(body, dict):
        for key in ("message", "detail", "error"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return body, value.strip()
        return body, None
    return body, None


def _decode(request: Request, response: httpx.Response, token: str | None = None) -> Any:
    """Return the decoded JSON body, or raise the matching Advocu error."""
    logger.info("%s %s -> %s", request.method.upper(), response.request.url, response.status_code)
    status = response.status_code
    if status >= 400:
        message = scrub_secret(f"HTTP {status} for {request.method.upper()} {response.request.url}", token)
        if status == 429:
            raise AdvocuRateLimitError(
                message,
                status_code=status,
                response=response,
                retry_after=retry_after(response),
            )
        if status == 404:
            not_found_msg = scrub_secret(request.not_found, token) if request.not_found else message
            raise AdvocuNotFoundError(not_found_msg, status_code=status, response=response)
        if status in (401, 403):
            raise AdvocuAuthenticationError(message, status_code=status, response=response)
        if status in (400, 422):
            details, summary = _error_details(response, token=token)
            if summary:
                message = f"{message}: {summary}"
            raise AdvocuValidationError(message, status_code=status, response=response, details=details)
        raise AdvocuHTTPError(message, status_code=status, response=response)
    try:
        return response.json()
    except ValueError:
        raise AdvocuParseError(f"Expected JSON from {response.request.url}, got something else") from None


def run_sync(client: httpx.Client, settings: Settings, operation: Operation[T]) -> T:
    """Run an operation with a sync ``httpx.Client`` and return its result."""
    try:
        request = next(operation)
        while True:
            try:
                response = _send_sync(client, settings, request)
            except AdvocuHTTPError as error:
                request = operation.throw(error)
            else:
                request = operation.send(response)
    except StopIteration as stop:
        return stop.value


def _send_sync(client: httpx.Client, settings: Settings, request: Request) -> Any:
    attempt = 0
    while True:
        settings.rate_limiter.acquire_sync()
        response = None
        try:
            response = client.request(**_build(settings, request))
        except httpx.TransportError:
            if not _should_retry(settings, request, attempt, None):
                raise
        else:
            if not _should_retry(settings, request, attempt, response):
                return _decode(request, response, token=settings.token)
        time.sleep(_delay(settings, attempt, response))
        attempt += 1


async def run_async(client: httpx.AsyncClient, settings: Settings, operation: Operation[T]) -> T:
    """Run an operation with an async ``httpx.AsyncClient`` and return its result."""
    try:
        request = next(operation)
        while True:
            try:
                response = await _send_async(client, settings, request)
            except AdvocuHTTPError as error:
                request = operation.throw(error)
            else:
                request = operation.send(response)
    except StopIteration as stop:
        return stop.value


async def _send_async(client: httpx.AsyncClient, settings: Settings, request: Request) -> Any:
    attempt = 0
    while True:
        await settings.rate_limiter.acquire_async()
        response = None
        try:
            response = await client.request(**_build(settings, request))
        except httpx.TransportError:
            if not _should_retry(settings, request, attempt, None):
                raise
        else:
            if not _should_retry(settings, request, attempt, response):
                return _decode(request, response, token=settings.token)
        await asyncio.sleep(_delay(settings, attempt, response))
        attempt += 1
