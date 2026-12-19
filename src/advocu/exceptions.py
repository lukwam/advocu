"""Advocu Personal API exceptions."""

from typing import Any

import httpx


class AdvocuError(Exception):
    """Base class for Advocu errors."""


class AdvocuHTTPError(AdvocuError):
    """Advocu returned an HTTP error.

    ``status_code`` is the HTTP status, and ``response`` is the
    ``httpx.Response``, when there is one.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response: httpx.Response | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class AdvocuAuthenticationError(AdvocuHTTPError):
    """Advocu rejected the request as unauthenticated or unauthorized (HTTP 401/403).

    Usually the Personal API bearer token is missing, invalid or has been revoked.
    """


class AdvocuNotFoundError(AdvocuHTTPError):
    """Advocu has no resource for the request (HTTP 404)."""


class AdvocuValidationError(AdvocuHTTPError):
    """Advocu rejected the request payload or parameters (HTTP 400 or 422).

    ``details`` holds the parsed JSON error body if Advocu returned one.
    """

    def __init__(self, *args: Any, details: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.details = details


class AdvocuRateLimitError(AdvocuHTTPError):
    """Advocu is rate limiting requests (HTTP 429), even after retrying.

    Advocu enforces 30 requests per minute per IP address. ``retry_after`` is
    how many seconds the server asked to wait, if it said.
    """

    def __init__(self, *args: Any, retry_after: float | None = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.retry_after = retry_after


class AdvocuParseError(AdvocuError, ValueError):
    """An Advocu response did not contain the expected JSON structure."""
