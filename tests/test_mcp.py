"""MCP server tests through an in-process MCP client with mocked Advocu calls."""

import asyncio
from unittest import mock

import httpx
import pytest
import respx
from mcp import Client

from advocu import AdvocuAuthenticationError
from advocu import AdvocuNotFoundError
from advocu import AdvocuRateLimitError
from advocu import AsyncAdvocuClient
from advocu import DraftCreated
from advocu import mcp_server
from tests.conftest import sample_activity
from tests.conftest import sample_activity_payload


@pytest.fixture
def adv(monkeypatch, tmp_path):
    """Replace the MCP server's AsyncAdvocuClient with an AsyncMock."""
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "secret-mcp-token")
    monkeypatch.delenv("ADVOCU_COMMUNITY", raising=False)

    fake = mock.AsyncMock()
    fake.__aenter__.return_value = fake
    fake.verify_token.return_value = True
    fake.activities.return_value = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
    ]
    fake.activity.return_value = sample_activity("content-creation", "a1")
    fake.create_draft.return_value = DraftCreated(id="draft-99")
    fake.update_activity.return_value = sample_activity("content-creation", "a1", data={"title": "Patched Title"})
    monkeypatch.setattr(mcp_server, "client", lambda: fake)
    return fake


def call(name: str, arguments: dict | None = None):
    async def run():
        async with Client(mcp_server.server) as client:
            return await client.call_tool(name, arguments or {})

    return asyncio.run(run())


def data(result):
    assert not result.is_error, result.content[0].text
    content = result.structured_content
    return content["result"] if set(content) == {"result"} else content


def error(result):
    assert result.is_error
    return result.content[0].text


def test_tools_are_listed_with_descriptions_and_annotations():
    async def run():
        async with Client(mcp_server.server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(run())}
    assert set(tools) == {
        "account_status",
        "list_tags",
        "activity_schema",
        "list_activities",
        "get_activity",
        "activity_stats",
        "create_activity_draft",
        "update_activity",
    }
    for name, t in tools.items():
        assert t.description and len(t.description) > 40, name
    assert tools["list_activities"].annotations.read_only_hint is True
    assert tools["create_activity_draft"].annotations.read_only_hint is False
    assert tools["create_activity_draft"].annotations.destructive_hint is False
    assert tools["create_activity_draft"].annotations.idempotent_hint is False
    assert tools["update_activity"].annotations.read_only_hint is False
    assert tools["update_activity"].annotations.destructive_hint is True
    assert tools["update_activity"].annotations.idempotent_hint is True


def test_account_status_never_returns_token(adv):
    res = data(call("account_status"))
    assert res["configured"] is True
    assert res["authenticated"] is True
    assert res["token_source"] == "ADVOCU_TOKEN"
    assert res["community"] == "gde"
    assert "secret-mcp-token" not in str(res)


def test_list_tags_and_activity_schema(adv):
    tags = data(call("list_tags", {"scope": "draft", "query": "bigquery"}))
    assert tags == ["Cloud - BigQuery "]

    schema = data(call("activity_schema", {"activity_type": "public-speaking"}))
    assert schema["type"] == "public-speaking"
    assert "properties" in schema["schema"]


def test_read_tools(adv):
    items = data(call("list_activities", {"from_date": "2026-01-01"}))
    assert [i["id"] for i in items] == ["a1", "a2"]

    detail = data(call("get_activity", {"activity_id": "a1"}))
    assert detail["id"] == "a1"
    assert detail["rich_text_fields"] == ["description"]
    assert detail["data"]["description"] == "<p>How to type Firestore models.</p>"
    assert detail["data"]["description_plain_text"] == "How to type Firestore models."

    stats = data(call("activity_stats"))
    assert stats["total"] == 2
    assert stats["metrics"]["readers"] == 250


def test_create_draft_and_update_activity(adv):
    dry = data(
        call(
            "create_activity_draft",
            {
                "activity_type": "content-creation",
                "data": {"title": "MCP Draft", "tags": ["Cloud - BigQuery"], "metrics": {"readers": 120}},
                "dry_run": True,
            },
        )
    )
    assert dry["dry_run"] is True
    assert dry["payload"]["tags"] == ["Cloud - BigQuery "]
    assert dry["warnings"] == []
    adv.create_draft.assert_not_called()

    # Unknown tags surface in warnings (including dry_run)
    warned = data(
        call(
            "create_activity_draft",
            {
                "activity_type": "content-creation",
                "data": {"title": "MCP Draft", "tags": ["Brand New Future Tag"]},
                "dry_run": True,
            },
        )
    )
    assert any("Brand New Future Tag" in w for w in warned["warnings"])

    created = data(
        call(
            "create_activity_draft",
            {
                "activity_type": "content-creation",
                "data": {"title": "MCP Draft", "metrics": {"readers": 120}},
            },
        )
    )
    assert created["id"] == "draft-99"
    assert created["warnings"] == []
    adv.create_draft.assert_called_once()

    updated = data(
        call(
            "update_activity",
            {
                "activity_id": "a1",
                "activity_type": "content-creation",
                "data": {"title": "Patched Title", "tags": ["Unknown Patch Tag"]},
            },
        )
    )
    assert updated["data"]["title"] == "Patched Title"
    assert any("Unknown Patch Tag" in w for w in updated["warnings"])


@respx.mock
def test_mcp_update_delegates_validation_and_html_guard_to_client(monkeypatch, tmp_path):
    base = "https://api.advocu.com/personal-api/v1/gde"
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "tok")
    monkeypatch.setattr(mcp_server, "client", lambda: AsyncAdvocuClient(token="tok", rate_limit=None))

    existing = sample_activity_payload("content-creation", "a1")
    gh = sample_activity_payload("github-repository", "gh-1")
    respx.get(f"{base}/activities").mock(return_value=httpx.Response(200, json={"content": [existing, gh]}))

    # Update without activity_type looks up activity and validates via WRITE_MODELS
    auto = data(call("update_activity", {"activity_id": "a1", "data": {"title": "Auto Lookup"}, "dry_run": True}))
    assert auto["type"] == "content-creation"
    assert auto["body"] == {"data": {"title": "Auto Lookup"}}
    assert auto["warnings"] == []

    # Refuses HTML-to-plain-text downgrade unless allow_html_downgrade=True
    downgrade_err = error(
        call(
            "update_activity",
            {
                "activity_id": "a1",
                "activity_type": "content-creation",
                "data": {"description": "Plain text without HTML"},
            },
        )
    )
    assert "HTML markup" in downgrade_err

    # Catches wrong activity_type mismatch
    mismatch_err = error(
        call(
            "update_activity",
            {
                "activity_id": "a1",
                "activity_type": "stories",
                "data": {"description": "<p>HTML</p>"},
            },
        )
    )
    assert "does not match" in mismatch_err

    allowed = data(
        call(
            "update_activity",
            {
                "activity_id": "a1",
                "activity_type": "content-creation",
                "data": {"description": "Plain text without HTML"},
                "allow_html_downgrade": True,
                "dry_run": True,
            },
        )
    )
    assert allowed["body"] == {"data": {"description": "Plain text without HTML"}}

    # Read-only activities are refused
    ro_err = error(call("update_activity", {"activity_id": "gh-1", "data": {"title": "No"}}))
    assert "read-only" in ro_err


def test_mcp_warnings_are_isolated_across_concurrent_calls(adv):
    async def run():
        async with Client(mcp_server.server) as client:
            r1, r2 = await asyncio.gather(
                client.call_tool(
                    "create_activity_draft",
                    {
                        "activity_type": "content-creation",
                        "data": {"title": "Draft One", "tags": ["Tag Alpha Unknown"]},
                        "dry_run": True,
                    },
                ),
                client.call_tool(
                    "create_activity_draft",
                    {
                        "activity_type": "content-creation",
                        "data": {"title": "Draft Two", "tags": ["AI"]},
                        "dry_run": True,
                    },
                ),
            )
            return data(r1), data(r2)

    d1, d2 = asyncio.run(run())
    assert any("Tag Alpha Unknown" in w for w in d1["warnings"])
    assert d2["warnings"] == []


def test_mcp_clients_share_module_rate_limiter(monkeypatch, tmp_path):
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "tok")
    c1 = mcp_server.client()
    c2 = mcp_server.client()
    assert c1._settings.rate_limiter is mcp_server._RATE_LIMITER
    assert c2._settings.rate_limiter is mcp_server._RATE_LIMITER


def test_mcp_error_translation(adv):
    adv.activities.side_effect = AdvocuAuthenticationError("unauthorized")
    assert "Personal API token" in error(call("list_activities"))

    adv.activity.side_effect = AdvocuNotFoundError("no such id")
    assert "Not found" in error(call("get_activity", {"activity_id": "nope"}))

    adv.activities.side_effect = AdvocuRateLimitError("slow down", retry_after=12)
    assert "12 seconds" in error(call("list_activities"))

    # Local Pydantic validation error
    msg = error(
        call(
            "create_activity_draft",
            {"activity_type": "public-speaking", "data": {"eventFormat": "Virtual", "city": "Paris"}},
        )
    )
    assert "In-Person" in msg
