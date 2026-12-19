"""Tests for advocu.transport: retries, Retry-After, rate limiting and error mapping."""

import asyncio
import datetime
import email.utils
from unittest import mock

import httpx
import pytest
import respx

from advocu.exceptions import AdvocuAuthenticationError
from advocu.exceptions import AdvocuHTTPError
from advocu.exceptions import AdvocuNotFoundError
from advocu.exceptions import AdvocuParseError
from advocu.exceptions import AdvocuRateLimitError
from advocu.exceptions import AdvocuValidationError
from advocu.transport import RateLimiter
from advocu.transport import Request
from advocu.transport import Settings
from advocu.transport import _build
from advocu.transport import retry_after
from advocu.transport import run_async
from advocu.transport import run_sync

BASE = "https://api.advocu.com/personal-api/v1/gde"


def _settings(**overrides) -> Settings:
    defaults = {
        "token": "tok-secret-123",
        "user_agent": "advocu/test",
        "base_url": BASE,
        "retries": 2,
        "backoff": 0.01,
        "rate_limiter": RateLimiter(max_requests=None),
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_build_only_sends_bearer_token_to_base_url():
    settings = _settings()
    req_internal = _build(settings, Request("/activities", params={"page": 0, "from": None}))
    assert req_internal["url"] == f"{BASE}/activities"
    assert req_internal["headers"]["Authorization"] == "Bearer tok-secret-123"
    assert req_internal["params"] == {"page": 0}

    req_external = _build(settings, Request("https://evil.example.com/steal"))
    assert "Authorization" not in req_external["headers"]


def test_retry_after_parsing():
    r1 = httpx.Response(429, headers={"Retry-After": "12.5"})
    assert retry_after(r1) == 12.5

    r2 = httpx.Response(429, headers={"Retry-After": "invalid"})
    assert retry_after(r2) is None

    future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)
    r3 = httpx.Response(429, headers={"Retry-After": email.utils.format_datetime(future, usegmt=True)})
    parsed = retry_after(r3)
    assert parsed is not None and 20 <= parsed <= 35


@respx.mock
def test_get_retries_on_429_and_503_then_succeeds(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("advocu.transport.time.sleep", sleeps.append)

    route = respx.get(f"{BASE}/activities").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(503),
            httpx.Response(200, json={"content": []}),
        ]
    )

    def op():
        return (yield Request("/activities"))

    with httpx.Client() as http:
        result = run_sync(http, _settings(retries=2, backoff=0.1), op())
    assert result == {"content": []}
    assert route.call_count == 3
    assert sleeps[0] == 2.0


@respx.mock
def test_post_retries_on_429_but_not_on_500_or_transport_error(monkeypatch):
    monkeypatch.setattr("advocu.transport.time.sleep", lambda _: None)

    route_429 = respx.post(f"{BASE}/activity-drafts/stories").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(201, json={"id": "draft-1"}),
        ]
    )

    def post_op():
        return (yield Request("/activity-drafts/stories", method="POST", json={"title": "Hello"}))

    with httpx.Client() as http:
        assert run_sync(http, _settings(retries=2), post_op()) == {"id": "draft-1"}
    assert route_429.call_count == 2

    route_429.reset()
    route_500 = respx.post(f"{BASE}/activity-drafts/stories").mock(return_value=httpx.Response(500))
    with httpx.Client() as http:
        with pytest.raises(AdvocuHTTPError) as exc:
            run_sync(http, _settings(retries=2), post_op())
    assert exc.value.status_code == 500
    assert route_500.call_count == 1

    route_500.reset()
    route_net = respx.post(f"{BASE}/activity-drafts/stories").mock(side_effect=httpx.ConnectError("boom"))
    with httpx.Client() as http:
        with pytest.raises(httpx.ConnectError):
            run_sync(http, _settings(retries=2), post_op())
    assert route_net.call_count == 1


@respx.mock
def test_error_status_mapping(monkeypatch):
    monkeypatch.setattr("advocu.transport.time.sleep", lambda _: None)

    def run_status(status: int, **response_kwargs):
        respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(status, **response_kwargs))

        def op():
            return (yield Request("/activities", not_found="Missing thing"))

        with httpx.Client() as http:
            return run_sync(http, _settings(retries=0), op())

    with pytest.raises(AdvocuAuthenticationError):
        run_status(401)
    with pytest.raises(AdvocuAuthenticationError):
        run_status(403)
    with pytest.raises(AdvocuNotFoundError, match="Missing thing"):
        run_status(404)
    with pytest.raises(AdvocuValidationError, match="title too short") as val_exc:
        run_status(400, json={"message": "title too short (echo tok-secret-123)"})
    assert "tok-secret-123" not in str(val_exc.value)
    assert "[redacted]" in str(val_exc.value)
    assert val_exc.value.details == {"message": "title too short (echo [redacted])"}
    with pytest.raises(AdvocuValidationError):
        run_status(422, json={"errors": ["bad"]})
    with pytest.raises(AdvocuRateLimitError) as rl_exc:
        run_status(429, headers={"Retry-After": "999"})
    assert rl_exc.value.retry_after == 999.0
    with pytest.raises(AdvocuParseError):
        run_status(200, text="<html>not json</html>")


def test_rate_limiter_sync_and_async(monkeypatch):
    now = [100.0]
    sleeps: list[float] = []

    def fake_monotonic():
        return now[0]

    def fake_sleep(seconds: float):
        sleeps.append(seconds)
        now[0] += seconds

    async def fake_async_sleep(seconds: float):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr("advocu.transport.time.monotonic", fake_monotonic)
    monkeypatch.setattr("advocu.transport.time.sleep", fake_sleep)
    monkeypatch.setattr("advocu.transport.asyncio.sleep", fake_async_sleep)

    limiter = RateLimiter(max_requests=2, window=10.0)
    limiter.acquire_sync()
    limiter.acquire_sync()
    assert sleeps == []
    limiter.acquire_sync()
    assert sleeps == [10.0]

    sleeps.clear()
    limiter_async = RateLimiter(max_requests=2, window=10.0)

    async def run():
        await limiter_async.acquire_async()
        await limiter_async.acquire_async()
        await limiter_async.acquire_async()

    asyncio.run(run())
    assert sleeps == [10.0]


@respx.mock
def test_async_transport_retry(monkeypatch):
    monkeypatch.setattr("advocu.transport.asyncio.sleep", mock.AsyncMock())
    route = respx.get(f"{BASE}/activities").mock(
        side_effect=[httpx.Response(502), httpx.Response(200, json={"content": []})]
    )

    def op():
        return (yield Request("/activities"))

    async def go():
        async with httpx.AsyncClient() as http:
            return await run_async(http, _settings(retries=1), op())

    assert asyncio.run(go()) == {"content": []}
    assert route.call_count == 2
