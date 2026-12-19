"""Read-only live checks against the real Advocu Personal API.

Deselected by default (see pyproject.toml). Run explicitly with::

    ADVOCU_TOKEN=... pytest -m live

Never writes drafts or modifies existing activities.
"""

import os

import pytest

from advocu import AdvocuClient
from advocu import AsyncAdvocuClient

pytestmark = pytest.mark.live


def _live_token() -> str:
    token = os.environ.get("ADVOCU_TOKEN", "").strip()
    if not token:
        pytest.skip("ADVOCU_TOKEN is not set; skipping live Advocu API checks")
    return token


def test_live_verify_and_activities_page_sync():
    community = os.environ.get("ADVOCU_COMMUNITY", "gde")
    with AdvocuClient(token=_live_token(), community=community) as client:
        assert client.verify_token() is True
        page = client.activities_page(page=0, size=1)
        assert page.page == 0
        assert page.size == 1
        assert len(page.content) <= 1


async def test_live_verify_and_activities_page_async():
    community = os.environ.get("ADVOCU_COMMUNITY", "gde")
    async with AsyncAdvocuClient(token=_live_token(), community=community) as client:
        assert await client.verify_token() is True
        page = await client.activities_page(page=0, size=1)
        assert len(page.content) <= 1
