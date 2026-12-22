"""MCP server tests through an in-process MCP client with mocked Advocu calls."""

import asyncio
import json
import warnings
from typing import Any
from unittest import mock

import httpx
import pytest
import respx
from mcp import Client

from advocu import ActivityPage
from advocu import AdvocuAuthenticationError
from advocu import AdvocuHTTPError
from advocu import AdvocuNotFoundError
from advocu import AdvocuRateLimitError
from advocu import AsyncAdvocuClient
from advocu import DraftCreated
from advocu import WritableActivityType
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
    sample_items = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
    ]
    fake.activities.return_value = sample_items
    fake.activities_page.return_value = ActivityPage(content=sample_items, page=0, size=100)
    fake.activity.return_value = sample_activity("content-creation", "a1")
    real_local = AsyncAdvocuClient(token="secret-mcp-token")
    fake.prepare_draft = mock.Mock(side_effect=real_local.prepare_draft)
    fake.prepare_update = mock.AsyncMock(side_effect=real_local.prepare_update)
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
        "find_duplicate_activities",
        "get_activity",
        "activity_stats",
        "create_activity_draft",
        "update_activity",
    }
    for name, t in tools.items():
        assert t.description and len(t.description) > 40, name
    assert tools["list_activities"].annotations.read_only_hint is True
    assert tools["find_duplicate_activities"].annotations.read_only_hint is True
    assert tools["create_activity_draft"].annotations.read_only_hint is False
    assert tools["create_activity_draft"].annotations.destructive_hint is False
    assert tools["create_activity_draft"].annotations.idempotent_hint is False
    assert tools["update_activity"].annotations.read_only_hint is False
    assert tools["update_activity"].annotations.destructive_hint is True
    assert tools["update_activity"].annotations.idempotent_hint is True

    # MCP tool schemas preserve GDE enum options while still accepting custom non-GDE slugs
    draft_type_schema = tools["create_activity_draft"].input_schema["properties"]["activity_type"]
    assert any(
        set(branch.get("enum", [])) == {t.value for t in WritableActivityType}
        for branch in draft_type_schema.get("anyOf", [])
    )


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
    page = data(call("list_activities", {"from_date": "2026-01-01"}))
    assert [i["id"] for i in page["activities"]] == ["a1", "a2"]
    assert page["count"] == 2
    assert page["pages_fetched"] == 1
    assert page["truncated"] is False
    assert page["next_page"] is None

    # Keyword search filters client-side
    searched = data(call("list_activities", {"query": "firestore"}))
    assert [i["id"] for i in searched["activities"]] == ["a1"]

    # Duplicate check matches submitted activities by URL (ignoring tracking params) and bounds by date window
    dups = data(
        call(
            "find_duplicate_activities",
            {
                "activity_url": "https://medium.com/@example/post/?utm_source=x&fbclid=123",
                "activity_date": "2026-12-01",
            },
        )
    )
    assert dups["count"] == 1
    assert dups["matches"][0]["id"] == "a1"
    assert dups["scanned_from"] == "2026-09-02"
    adv.activities.assert_called_with(from_date="2026-09-02", to_date=None)
    assert "submitted activities only" in dups["note"]
    assert "Provide at least one" in error(call("find_duplicate_activities", {}))

    detail = data(call("get_activity", {"activity_id": "a1"}))
    assert detail["id"] == "a1"
    assert detail["rich_text_fields"] == ["description"]
    assert detail["data"]["description"] == "<p>How to type Firestore models.</p>"
    assert detail["data"]["description_plain_text"] == "How to type Firestore models."

    stats = data(call("activity_stats"))
    assert stats["total"] == 2
    assert stats["metrics"]["readers"] == 250


def test_list_activities_truncation_and_partial_failure_recovery(adv):
    p0 = ActivityPage(content=[sample_activity("content-creation", "a1")], page=0, size=1)
    p1 = ActivityPage(content=[sample_activity("public-speaking", "a2")], page=1, size=1)

    # Bad activity_type fails before issuing any API request
    with pytest.raises(mcp_server.ToolError, match="Unknown activity type"):
        asyncio.run(mcp_server.list_activities(activity_type="not-a-type"))  # type: ignore[arg-type]
    adv.activities_page.assert_not_called()

    # Truncated at max_pages
    adv.activities_page.side_effect = [p0, p1]
    res = data(call("list_activities", {"size": 1, "max_pages": 2}))
    assert [a["id"] for a in res["activities"]] == ["a1", "a2"]
    assert res["pages_fetched"] == 2
    assert res["truncated"] is True
    assert res["next_page"] == 2

    # Mid-pagination failure after page 0 returns partial results + error + next_page
    adv.activities_page.side_effect = [p0, AdvocuHTTPError("HTTP 502 with secret-mcp-token", status_code=502)]
    partial = data(call("list_activities", {"size": 1, "max_pages": 5}))
    assert [a["id"] for a in partial["activities"]] == ["a1"]
    assert partial["truncated"] is True
    assert partial["next_page"] == 1
    assert "502" in partial["error"]
    assert "secret-mcp-token" not in partial["error"]


def test_create_draft_drops_empty_strings(adv):
    dry = data(
        call(
            "create_activity_draft",
            {
                "activity_type": "content-creation",
                "data": {
                    "title": "Clean Draft",
                    "activityUrl": "   ",
                    "description": "",
                    "metrics": {"readers": None},
                },
                "dry_run": True,
            },
        )
    )
    assert dry["submitted"] is False
    assert dry["payload"] == {"title": "Clean Draft"}


def test_resources_and_prompts():
    async def run():
        async with Client(mcp_server.server) as client:
            resources = await client.list_resources()
            templates = await client.list_resource_templates()
            guide = await client.read_resource("advocu://guide")
            enums = await client.read_resource("advocu://enums")
            draft_tags = await client.read_resource("advocu://tags/draft")
            all_tags = await client.read_resource("advocu://tags/all")
            schema = await client.read_resource("advocu://schemas/public-speaking")
            prompts = await client.list_prompts()
            log_prompt = await client.get_prompt("log_activity", {"activity_type": "workshop", "notes": "Cloud Run"})
            q_prompt = await client.get_prompt("quarterly_summary", {"from_date": "2026-01-01"})
            batch_prompt = await client.get_prompt("batch_draft_activities", {"notes": "Gave 2 talks at DevFest"})
            update_prompt = await client.get_prompt(
                "update_activity_guided", {"query": "Firestore", "changes": "Update readers to 500"}
            )
            return (
                resources,
                templates,
                guide,
                enums,
                draft_tags,
                all_tags,
                schema,
                prompts,
                log_prompt,
                q_prompt,
                batch_prompt,
                update_prompt,
            )

    (
        resources,
        templates,
        guide,
        enums,
        draft_tags,
        all_tags,
        schema,
        prompts,
        log_prompt,
        q_prompt,
        batch_prompt,
        update_prompt,
    ) = asyncio.run(run())
    assert {str(r.uri) for r in resources.resources} == {
        "advocu://guide",
        "advocu://enums",
        "advocu://tags/draft",
        "advocu://tags/all",
        "advocu://activities/recent",
    }
    template_uris = {t.uri_template for t in templates.resource_templates}
    assert "advocu://schemas/{activity_type}" in template_uris
    assert "advocu://activities/{activity_id}" in template_uris
    assert "Advocu MCP Workflow Guide" in guide.contents[0].text

    enums_data = json.loads(enums.contents[0].text)
    assert enums_data["community"] == "gde"
    assert "GDE" in enums_data["note"]
    assert "eventFormat" in enums_data["enums"]
    assert "country" not in enums_data["enums"]

    assert len(json.loads(draft_tags.contents[0].text)) == 86
    assert len(json.loads(all_tags.contents[0].text)) == 331
    assert "public-speaking" in schema.contents[0].text
    assert {p.name for p in prompts.prompts} == {
        "log_activity",
        "quarterly_summary",
        "batch_draft_activities",
        "update_activity_guided",
    }
    assert "workshop" in log_prompt.messages[0].content.text
    assert "2026-01-01" in q_prompt.messages[0].content.text

    batch_text = batch_prompt.messages[0].content.text
    assert "dry_run=true" in batch_text
    assert "NEVER write to Advocu on your own" in batch_text
    assert "DevFest" in batch_text

    update_text = update_prompt.messages[0].content.text
    assert "dry_run=true" in update_text
    assert "NEVER write to Advocu on your own" in update_text
    assert "Firestore" in update_text


def test_activity_resources_bounded_paging_fallback_and_id_validation(monkeypatch, tmp_path):
    base = "https://api.advocu.com/personal-api/v1/gde"
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "secret-res-tok")
    monkeypatch.setattr(mcp_server, "client", lambda: AsyncAdvocuClient(token="secret-res-tok", rate_limit=None))

    async def read_res(uri: str):
        async with Client(mcp_server.server) as client:
            return await client.read_resource(uri)

    async def read_res_error(uri: str) -> str:
        async with Client(mcp_server.server) as client:
            try:
                await client.read_resource(uri)
            except Exception as err:
                return str(err)
            raise AssertionError(f"Expected resource error for {uri}")

    # 1. advocu://activities/recent caps pages at RECENT_MAX_PAGES (3) and sorts newest-first (max 20)
    with respx.mock:

        def full_page(request: httpx.Request) -> httpx.Response:
            page = int(request.url.params.get("page", "0"))
            items = [
                sample_activity_payload(
                    "content-creation",
                    f"p{page}-{i}",
                    data={"title": f"Post p{page}-{i}", "activityDate": f"2026-12-{(i % 28) + 1:02d}"},
                )
                for i in range(100)
            ]
            return httpx.Response(200, json={"content": items})

        route = respx.get(f"{base}/activities").mock(side_effect=full_page)
        recent = json.loads(asyncio.run(read_res("advocu://activities/recent")).contents[0].text)
        assert route.call_count == mcp_server.RECENT_MAX_PAGES
        assert recent["pages_fetched"] == mcp_server.RECENT_MAX_PAGES
        assert recent["truncated"] is True
        assert recent["fallback_used"] is False
        assert recent["count"] == mcp_server.RECENT_LIMIT
        assert recent["activities"][0]["date"] >= recent["activities"][-1]["date"]

    # 2a. Fallback with >300 old activities (content-only responses, oldest-first) uses widening windows (90d -> 1y)
    with respx.mock:
        import datetime as _dt

        today = _dt.date.today()
        # 310 very old activities (4+ years ago) + 40 activities submitted 150-189 days ago
        old_350: list[dict] = []
        for i in range(310):
            day = today - _dt.timedelta(days=1800 - i)
            old_350.append(
                sample_activity_payload(
                    "public-speaking",
                    f"ancient-{i}",
                    submissionDate=f"{day.isoformat()}T12:00:00Z",
                    data={"title": f"Old Talk {i}", "activityDate": day.isoformat()},
                )
            )
        for i in range(40):
            day = today - _dt.timedelta(days=189 - i)
            old_350.append(
                sample_activity_payload(
                    "public-speaking",
                    f"year-{i}",
                    submissionDate=f"{day.isoformat()}T12:00:00Z",
                    data={"title": f"Last Year Talk {i}", "activityDate": day.isoformat()},
                )
            )
        old_350.sort(key=lambda item: item["submissionDate"])

        def content_only_handler(items_pool: list[dict]):
            def _handle(request: httpx.Request) -> httpx.Response:
                from_param = request.url.params.get("from")
                page = int(request.url.params.get("page", "0"))
                size = int(request.url.params.get("size", "100"))
                filtered = [item for item in items_pool if from_param is None or item["submissionDate"] >= from_param]
                return httpx.Response(200, json={"content": filtered[page * size : (page + 1) * size]})

            return _handle

        fb_route = respx.get(f"{base}/activities").mock(side_effect=content_only_handler(old_350))
        recent_fb = json.loads(asyncio.run(read_res("advocu://activities/recent")).contents[0].text)
        assert fb_route.call_count == 2  # empty 90d + 1y window (drops 310 older items server-side)
        assert recent_fb["fallback_used"] is True
        assert recent_fb["from_date"] == (today - _dt.timedelta(days=365)).isoformat()
        assert recent_fb["count"] == mcp_server.RECENT_LIMIT
        assert recent_fb["activities"][0]["id"] == "year-39"
        assert recent_fb["activities"][0]["date"] == (today - _dt.timedelta(days=150)).isoformat()

    # 2b. Fallback widens across 90d -> 1y -> 3y -> all-time (content-only, >300 old activities, <= 4 requests)
    with respx.mock:
        import datetime as _dt

        today = _dt.date.today()
        # 310 activities 4+ years ago + 30 activities ~2 years ago (nothing in last 1 year)
        older_340: list[dict] = []
        for i in range(310):
            day = today - _dt.timedelta(days=2000 - i)
            older_340.append(
                sample_activity_payload(
                    "stories",
                    f"legacy-{i}",
                    submissionDate=f"{day.isoformat()}T12:00:00Z",
                    data={"title": f"Legacy {i}", "activityDate": day.isoformat()},
                )
            )
        for i in range(30):
            day = today - _dt.timedelta(days=750 - i)
            older_340.append(
                sample_activity_payload(
                    "stories",
                    f"mid-{i}",
                    submissionDate=f"{day.isoformat()}T12:00:00Z",
                    data={"title": f"Two Years Ago {i}", "activityDate": day.isoformat()},
                )
            )
        older_340.sort(key=lambda item: item["submissionDate"])

        fb3_route = respx.get(f"{base}/activities").mock(side_effect=content_only_handler(older_340))
        recent_3y = json.loads(asyncio.run(read_res("advocu://activities/recent")).contents[0].text)
        assert fb3_route.call_count == 3  # empty 90d + empty 1y + 3y window
        assert recent_3y["fallback_used"] is True
        assert recent_3y["from_date"] == (today - _dt.timedelta(days=365 * 3)).isoformat()
        assert recent_3y["count"] == mcp_server.RECENT_LIMIT
        assert recent_3y["activities"][0]["id"] == "mid-29"

    # 2c. All activities older than 3 years (>100 items) hits 4-request cap and flags truncated + caveat in note
    with respx.mock:
        import datetime as _dt

        today = _dt.date.today()
        ancient_only = [
            sample_activity_payload(
                "stories",
                f"old-{i}",
                submissionDate=f"{(today - _dt.timedelta(days=1500 - i)).isoformat()}T12:00:00Z",
                data={"title": f"Ancient {i}", "activityDate": (today - _dt.timedelta(days=1500 - i)).isoformat()},
            )
            for i in range(120)
        ]
        all_time_route = respx.get(f"{base}/activities").mock(side_effect=content_only_handler(ancient_only))
        recent_all = json.loads(asyncio.run(read_res("advocu://activities/recent")).contents[0].text)
        assert all_time_route.call_count == 4  # 90d, 1y, 3y, all-time (page 0)
        assert recent_all["fallback_used"] is True
        assert recent_all["truncated"] is True
        assert recent_all["from_date"] is None
        assert recent_all["count"] == mcp_server.RECENT_LIMIT
        assert "may not contain the newest activities" in recent_all["note"]

    # 3. advocu://activities/{activity_id} validates ID before sending any HTTP request
    with respx.mock:
        detail_route = respx.get(f"{base}/activities").mock(
            return_value=httpx.Response(200, json={"content": [sample_activity_payload("content-creation", "a1")]})
        )
        bad_err = asyncio.run(read_res_error("advocu://activities/bad%20id"))
        assert "Invalid activity ID" in bad_err
        assert detail_route.call_count == 0

        # Valid ID fetches and returns full detail including rich_text_fields
        detail = json.loads(asyncio.run(read_res("advocu://activities/a1")).contents[0].text)
        assert detail_route.call_count == 1
        assert detail["id"] == "a1"
        assert detail["rich_text_fields"] == ["description"]
        assert detail["data"]["description"] == "<p>How to type Firestore models.</p>"

        # Missing activity returns clean ResourceError without leaking token
        not_found_err = asyncio.run(read_res_error("advocu://activities/does-not-exist"))
        assert "Not found" in not_found_err
        assert "secret-res-tok" not in not_found_err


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

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        created = data(
            call(
                "create_activity_draft",
                {
                    "activity_type": "content-creation",
                    "data": {"title": "MCP Draft", "tags": ["Unknown Live Draft Tag"], "metrics": {"readers": 120}},
                },
            )
        )
    assert created["id"] == "draft-99"
    assert any("Unknown Live Draft Tag" in w for w in created["warnings"])
    assert caught == []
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


@respx.mock
def test_mcp_non_gde_community_raw_passthrough(monkeypatch, tmp_path):
    base = "https://api.advocu.com/personal-api/v1/dockercaptains"
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "tok")
    monkeypatch.setenv("ADVOCU_COMMUNITY", "dockercaptains")
    monkeypatch.setattr(
        mcp_server, "client", lambda: AsyncAdvocuClient(token="tok", community="dockercaptains", rate_limit=None)
    )

    dry = data(
        call(
            "create_activity_draft",
            {
                "activity_type": "resources",
                "data": {"title": "Docker Captains Guide", "customFlag": True},
                "dry_run": True,
            },
        )
    )
    assert dry["type"] == "resources"
    assert dry["payload"] == {"title": "Docker Captains Guide", "customFlag": True}
    assert any("unvalidated" in w for w in dry["warnings"])

    # Live-mocked non-GDE draft creation does not emit duplicate UserWarnings
    post_route = respx.post(f"{base}/activity-drafts/resources").mock(
        return_value=httpx.Response(201, json={"id": "docker-draft-1"})
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        created = data(
            call(
                "create_activity_draft",
                {
                    "activity_type": "resources",
                    "data": {"title": "Docker Captains Guide", "tags": ["Docker Desktop"]},
                    "strict_tags": True,
                },
            )
        )
    assert post_route.call_count == 1
    assert created["id"] == "docker-draft-1"
    assert any("unvalidated" in w for w in created["warnings"])
    assert caught == []

    # Non-GDE update with strict_tags=True must NOT fail after PATCH succeeds
    patch_route = respx.patch(f"{base}/activities/doc-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "activityId": "doc-1",
                "type": "resources",
                "submissionDate": "2026-12-01T00:00:00Z",
                "updatedDate": "2026-12-02T00:00:00Z",
                "draft": False,
                "archived": False,
                "data": {"title": "Docker Captains Guide", "tags": ["Docker Desktop"]},
            },
        )
    )
    updated = data(
        call(
            "update_activity",
            {
                "activity_id": "doc-1",
                "activity_type": "resources",
                "data": {"tags": ["Docker Desktop"]},
                "strict_tags": True,
            },
        )
    )
    assert patch_route.call_count == 1
    assert updated["id"] == "doc-1"
    assert updated["data"]["tags"] == ["Docker Desktop"]
    assert any("unvalidated" in w for w in updated["warnings"])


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
    adv.activities_page.side_effect = AdvocuAuthenticationError("unauthorized")
    assert "Personal API token" in error(call("list_activities"))

    adv.activity.side_effect = AdvocuNotFoundError("no such id")
    assert "Not found" in error(call("get_activity", {"activity_id": "nope"}))

    adv.activities_page.side_effect = AdvocuRateLimitError("slow down", retry_after=12)
    assert "12 seconds" in error(call("list_activities"))

    # Local Pydantic validation error
    msg = error(
        call(
            "create_activity_draft",
            {"activity_type": "public-speaking", "data": {"eventFormat": "Virtual", "city": "Paris"}},
        )
    )
    assert "In-Person" in msg


def _parse_mcp_http_payload(response) -> dict:
    """Decode a JSON-RPC response from Streamable HTTP (JSON or SSE)."""
    ctype = response.headers.get("content-type", "")
    if "application/json" in ctype:
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            raw = line[len("data:") :].strip()
            if raw:
                return json.loads(raw)
    raise AssertionError(f"No JSON-RPC payload in Streamable HTTP response: {response.text!r}")


def _mcp_tool_call_body(tool_name: str, arguments: dict | None = None, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments or {}},
    }


_TEST_BASE_URL = "https://advocu-mcp.example.com"
_TEST_SIGNING_KEY = "test-signing-key-with-at-least-32-bytes-of-entropy-0123456789"
_TEST_ADVOCU_TOKEN = "server-side-advocu-secret-token"
_TEST_GOOGLE_SECRET = "google-oauth-client-secret-value"


def _set_google_env(monkeypatch, tmp_path, *, allowed_emails: str = "owner@example.com", extra_prefixes: str = ""):
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", _TEST_ADVOCU_TOKEN)
    monkeypatch.setenv("ADVOCU_COMMUNITY", "gde")
    monkeypatch.setenv("ADVOCU_MCP_BASE_URL", _TEST_BASE_URL)
    monkeypatch.setenv("ADVOCU_MCP_GOOGLE_CLIENT_ID", "google-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("ADVOCU_MCP_GOOGLE_CLIENT_SECRET", _TEST_GOOGLE_SECRET)
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEY", _TEST_SIGNING_KEY)
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_EMAILS", allowed_emails)
    if extra_prefixes:
        monkeypatch.setenv("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES", extra_prefixes)
    else:
        monkeypatch.delenv("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES", raising=False)


def _pkce_pair(verifier: str = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") -> tuple[str, str]:
    import base64
    import hashlib

    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def test_streamable_http_health_discovery_and_dcr_allowlist(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    from advocu import __version__

    _set_google_env(
        monkeypatch,
        tmp_path,
        extra_prefixes="https://gemini.google.com/mcp/callback",
    )
    app = mcp_server.create_http_app(host="0.0.0.0", auth="google")

    with TestClient(app, base_url=_TEST_BASE_URL) as http:
        # 1. /health (GET & HEAD) is unauthenticated, works on internal probe Host, and never echoes headers
        health = http.get("/health", headers={"Host": "10.0.0.5:8080", "Authorization": "Bearer do-not-echo"})
        assert health.status_code == 200
        assert health.json() == {"ok": True, "name": "advocu", "version": __version__}
        assert "do-not-echo" not in health.text

        health_head = http.head("/health", headers={"Host": "10.0.0.5:8080"})
        assert health_head.status_code == 200
        assert health_head.content == b""

        # 2. Unauthenticated /mcp returns 401 with resource_metadata discovery challenge
        unauth = http.post(
            "/mcp",
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            json=_mcp_tool_call_body("account_status"),
        )
        assert unauth.status_code == 401
        www_auth = unauth.headers.get("www-authenticate", "")
        assert f'resource_metadata="{_TEST_BASE_URL}/.well-known/oauth-protected-resource/mcp"' in www_auth

        # Protected resource metadata & authorization server metadata discovery
        prm = http.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        assert prm.json()["resource"] == f"{_TEST_BASE_URL}/mcp"
        assert prm.json()["authorization_servers"] == [_TEST_BASE_URL]

        asm = http.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        asm_json = asm.json()
        assert asm_json["issuer"] == _TEST_BASE_URL
        assert asm_json["authorization_endpoint"] == f"{_TEST_BASE_URL}/authorize"
        assert asm_json["token_endpoint"] == f"{_TEST_BASE_URL}/token"
        assert asm_json["registration_endpoint"] == f"{_TEST_BASE_URL}/register"
        assert "S256" in asm_json["code_challenge_methods_supported"]

        # 3. Dynamic client registration accepts allowlisted, loopback, and extra-prefix callbacks
        for allowed_uri in (
            "https://claude.ai/api/mcp/auth_callback",
            "https://claude.com/api/mcp/auth_callback",
            "http://localhost:51234/callback",
            "http://127.0.0.1:8080/cb",
            "https://gemini.google.com/mcp/callback",
        ):
            reg = http.post("/register", json={"client_name": "test-client", "redirect_uris": [allowed_uri]})
            assert reg.status_code == 201, (allowed_uri, reg.text)
            reg_data = reg.json()
            assert reg_data["client_id"].count(".") == 2  # stateless signed JWT
            assert reg_data["client_secret"]

        # Rejects non-allowlisted / phishing redirect URIs
        for bad_uri in (
            "https://evil.example.com/callback",
            "https://claude.ai.evil.com/api/mcp/auth_callback",
            "https://gemini.google.com.evil.com/mcp/callback",
            "http://localhost@evil.com/cb",
            "https://claude.ai/api/mcp/auth_callback#frag",
        ):
            bad_reg = http.post("/register", json={"client_name": "phish", "redirect_uris": [bad_uri]})
            assert bad_reg.status_code == 400, (bad_uri, bad_reg.text)
            assert bad_reg.json()["error"] == "invalid_redirect_uri"


def _extract_hidden_input(html_text: str, name: str) -> str:
    import html as html_lib
    import re

    match = re.search(rf'<input[^>]+name="{re.escape(name)}"[^>]+value="([^"]*)"', html_text)
    assert match is not None, f"Missing hidden input {name!r} in consent HTML"
    return html_lib.unescape(match.group(1))


def test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene(monkeypatch, tmp_path, caplog):
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    import jwt
    from starlette.testclient import TestClient

    from advocu.cli.config import Config
    from advocu.mcp_auth import GOOGLE_TOKEN_URL
    from advocu.mcp_auth import GoogleAuthConfig

    # Put a different token in local config.ini to verify HTTP mode NEVER reads config.ini
    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    local_cfg = Config()
    local_cfg.set("default", "token", "local-config-ini-secret-do-not-use")

    id_token_claims: dict = {"email": "Owner@Example.com", "email_verified": True, "sub": "google-sub-owner-123"}

    def stub_verify_id_token(raw_id_token: str, audience: str) -> dict:
        assert raw_id_token == "fake-google-id-token-secret"
        assert audience == "google-client-id.apps.googleusercontent.com"
        return dict(id_token_claims)

    app = mcp_server.create_http_app(host="0.0.0.0", auth="google", verify_google_id_token=stub_verify_id_token)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier, challenge = _pkce_pair()

    with caplog.at_level(logging.DEBUG, logger="advocu"):
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            # 1. Register client (stateless JWT client_id + HMAC client_secret)
            reg = http.post("/register", json={"client_name": "claude.ai", "redirect_uris": [redirect_uri]})
            assert reg.status_code == 201
            client_id = reg.json()["client_id"]
            client_secret = reg.json()["client_secret"]

            # 2. /authorize redirects to this server's per-client consent page (not straight to Google)
            auth_resp = http.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "state": "client-csrf-state-123",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
            )
            assert auth_resp.status_code == 302
            consent_url = urlparse(auth_resp.headers["location"])
            assert consent_url.netloc == "advocu-mcp.example.com"
            assert consent_url.path == "/oauth/consent"
            consent_state = parse_qs(consent_url.query)["state"][0]

            # Consent state cannot bypass the consent screen by being sent straight to Google callback
            bypass_cb = http.get("/oauth/google/callback", params={"code": "x", "state": consent_state})
            assert bypass_cb.status_code == 400

            # GET /oauth/consent renders the consent page with framing/cache headers and __Host- CSRF cookie
            consent_page = http.get("/oauth/consent", params={"state": consent_state})
            assert consent_page.status_code == 200
            assert "claude.ai" in consent_page.text
            assert "frame-ancestors 'none'" in consent_page.headers.get("content-security-policy", "")
            assert "unsafe-inline" not in consent_page.headers.get("content-security-policy", "")
            assert consent_page.headers.get("x-frame-options") == "DENY"
            assert consent_page.headers.get("x-content-type-options") == "nosniff"
            assert consent_page.headers.get("cache-control") == "no-store"

            set_cookie_header = consent_page.headers.get("set-cookie", "")
            assert "__Host-advocu_consent=" in set_cookie_header
            assert "HttpOnly" in set_cookie_header
            assert "Secure" in set_cookie_header
            assert "SameSite=lax" in set_cookie_header
            assert "Path=/" in set_cookie_header
            assert "Domain=" not in set_cookie_header

            consent_cookie_val = consent_page.cookies.get("__Host-advocu_consent")
            assert consent_cookie_val
            form_state = _extract_hidden_input(consent_page.text, "state")
            form_csrf_hash = _extract_hidden_input(consent_page.text, "csrf_hash")
            assert form_state == consent_state

            # POST /oauth/consent without CSRF cookie (simulates cross-site form auto-submit) is rejected
            http.cookies.clear()
            missing_cookie = http.post(
                "/oauth/consent",
                data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "approve"},
            )
            assert missing_cookie.status_code == 403

            http.cookies.set("__Host-advocu_consent", "wrong-csrf-cookie-value")
            mismatched_cookie = http.post(
                "/oauth/consent",
                data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "approve"},
            )
            assert mismatched_cookie.status_code == 403

            # Restore the legitimate cookie; approving redirects to Google with a fresh Google-scoped state JWT
            http.cookies.set("__Host-advocu_consent", consent_cookie_val)
            approve_resp = http.post(
                "/oauth/consent",
                data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "approve"},
            )
            assert approve_resp.status_code == 302
            google_url = urlparse(approve_resp.headers["location"])
            assert google_url.netloc == "accounts.google.com"
            google_params = parse_qs(google_url.query)
            assert google_params["redirect_uri"] == [f"{_TEST_BASE_URL}/oauth/google/callback"]
            signed_state = google_params["state"][0]
            assert signed_state != consent_state
            signin_cookie_val = http.cookies.get("__Host-advocu_signin")
            assert signin_cookie_val

            # The approved Google sign-in link is bound to this browser: replaying it from a
            # browser without (or with a different) sign-in cookie is rejected before any redirect.
            http.cookies.delete("__Host-advocu_signin")
            with respx.mock:
                google_token_route = respx.post(GOOGLE_TOKEN_URL).mock(
                    return_value=httpx.Response(200, json={"id_token": "fake-google-id-token-secret"})
                )
                unbound_cb = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
                http.cookies.set("__Host-advocu_signin", "someone-elses-nonce")
                wrong_bound_cb = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
            for resp in (unbound_cb, wrong_bound_cb):
                assert resp.status_code == 400
                assert "location" not in resp.headers
            assert not google_token_route.called
            http.cookies.set("__Host-advocu_signin", signin_cookie_val)

            # 3. Non-allowlisted email is denied with OAuth access_denied
            id_token_claims = {"email": "intruder@evil.com", "email_verified": True, "sub": "google-sub-intruder-999"}
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(
                    return_value=httpx.Response(200, json={"id_token": "fake-google-id-token-secret"})
                )
                denied_resp = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
            assert denied_resp.status_code == 302
            denied_qs = parse_qs(urlparse(denied_resp.headers["location"]).query)
            assert denied_qs["error"] == ["access_denied"]
            assert denied_qs["state"] == ["client-csrf-state-123"]
            assert "code" not in denied_qs

            # Unverified email is also denied even if email matches allowlist
            id_token_claims = {"email": "owner@example.com", "email_verified": False, "sub": "google-sub-owner-123"}
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(
                    return_value=httpx.Response(200, json={"id_token": "fake-google-id-token-secret"})
                )
                unverified_resp = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
            assert unverified_resp.status_code == 302
            assert parse_qs(urlparse(unverified_resp.headers["location"]).query)["error"] == ["access_denied"]

            # Tampered state on callback is rejected with 400
            bad_state = http.get("/oauth/google/callback", params={"code": "x", "state": signed_state[:-2] + "aa"})
            assert bad_state.status_code == 400

            # 4. Allowlisted verified email succeeds and redirects back with signed authorization code
            id_token_claims = {"email": "Owner@Example.com", "email_verified": True, "sub": "google-sub-owner-123"}
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(
                    return_value=httpx.Response(200, json={"id_token": "fake-google-id-token-secret"})
                )
                ok_cb = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
            assert ok_cb.status_code == 302
            cb_qs = parse_qs(urlparse(ok_cb.headers["location"]).query)
            assert cb_qs["state"] == ["client-csrf-state-123"]
            auth_code = cb_qs["code"][0]

            # 5. PKCE failure (wrong code_verifier) is rejected at /token
            bad_pkce = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": "wrong-verifier-value-that-does-not-match-challenge",
                },
            )
            assert bad_pkce.status_code == 400
            assert bad_pkce.json()["error"] == "invalid_grant"

            # 6. Valid PKCE exchange returns 1h access_token + 30d refresh_token
            tok_resp = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": verifier,
                },
            )
            assert tok_resp.status_code == 200, tok_resp.text
            tok_json = tok_resp.json()
            access_token = tok_json["access_token"]
            refresh_token = tok_json["refresh_token"]
            assert tok_json["expires_in"] == 3600

            mcp_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            }

            # 7. Tampered, expired, and wrong-type JWTs are rejected with 401
            tampered = access_token[:-4] + ("AAAA" if not access_token.endswith("AAAA") else "BBBB")
            assert (
                http.post(
                    "/mcp",
                    headers={**mcp_headers, "Authorization": f"Bearer {tampered}"},
                    json=_mcp_tool_call_body("account_status"),
                ).status_code
                == 401
            )

            expired_jwt = jwt.encode(
                {
                    "iss": _TEST_BASE_URL,
                    "typ": "advocu_access",
                    "iat": 1000,
                    "exp": 1001,
                    "aud": f"{_TEST_BASE_URL}/mcp",
                    "client_id": client_id,
                    "sub": "owner@example.com",
                    "scopes": [],
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
                _TEST_SIGNING_KEY,
                algorithm="HS256",
            )
            assert (
                http.post(
                    "/mcp",
                    headers={**mcp_headers, "Authorization": f"Bearer {expired_jwt}"},
                    json=_mcp_tool_call_body("account_status"),
                ).status_code
                == 401
            )

            # A valid access token for an email no longer on the allowlist is rejected immediately
            import time as _time

            removed_user_jwt = jwt.encode(
                {
                    "iss": _TEST_BASE_URL,
                    "typ": "advocu_access",
                    "iat": int(_time.time()),
                    "exp": int(_time.time()) + 3600,
                    "aud": f"{_TEST_BASE_URL}/mcp",
                    "client_id": client_id,
                    "sub": "removed@example.com",
                    "scopes": [],
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
                _TEST_SIGNING_KEY,
                algorithm="HS256",
            )
            assert (
                http.post(
                    "/mcp",
                    headers={**mcp_headers, "Authorization": f"Bearer {removed_user_jwt}"},
                    json=_mcp_tool_call_body("account_status"),
                ).status_code
                == 401
            )

            # Presenting refresh_token as Bearer access token must fail
            assert (
                http.post(
                    "/mcp",
                    headers={**mcp_headers, "Authorization": f"Bearer {refresh_token}"},
                    json=_mcp_tool_call_body("account_status"),
                ).status_code
                == 401
            )

            # DNS-rebinding protection rejects unrelated Host headers even with a valid Bearer token
            assert (
                http.post(
                    "/mcp",
                    headers={
                        **mcp_headers,
                        "Host": "other-service.run.app",
                        "Authorization": f"Bearer {access_token}",
                    },
                    json=_mcp_tool_call_body("account_status"),
                ).status_code
                == 421
            )

            # 8. Authorized tool call reaches mocked Advocu API using SERVER-SIDE ADVOCU_TOKEN
            with respx.mock:
                adv_route = respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                    return_value=httpx.Response(
                        200,
                        json={"content": [sample_activity_payload("content-creation", "a1")]},
                    )
                )
                tool_resp = http.post(
                    "/mcp",
                    headers={**mcp_headers, "Authorization": f"Bearer {access_token}"},
                    json=_mcp_tool_call_body("list_activities", {"from_date": "2026-01-01"}, req_id=1),
                )
                assert tool_resp.status_code == 200, tool_resp.text
                assert _TEST_ADVOCU_TOKEN not in tool_resp.text
                assert "local-config-ini-secret-do-not-use" not in tool_resp.text
                assert adv_route.call_count == 1
                assert adv_route.calls[0].request.headers["authorization"] == f"Bearer {_TEST_ADVOCU_TOKEN}"
                result_data = _parse_mcp_http_payload(tool_resp)["result"]["structuredContent"]
                assert result_data["count"] == 1
                assert result_data["activities"][0]["id"] == "a1"

            # 9. Refresh succeeds while owner is still allowlisted
            refreshed = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert refreshed.status_code == 200, refreshed.text
            new_refresh = refreshed.json()["refresh_token"]

        # 10. Refresh re-checks allowlist: removing owner's email denies refresh on a stateless instance
        narrowed_cfg = GoogleAuthConfig(
            base_url=_TEST_BASE_URL,
            google_client_id="google-client-id.apps.googleusercontent.com",
            google_client_secret=_TEST_GOOGLE_SECRET,
            signing_key=_TEST_SIGNING_KEY,
            allowed_emails=frozenset({"other-owner@example.com"}),
        )
        app2 = mcp_server.create_http_app(host="0.0.0.0", auth="google", google_auth_config=narrowed_cfg)
        with TestClient(app2, base_url=_TEST_BASE_URL) as http2:
            denied_refresh = http2.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": new_refresh,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert denied_refresh.status_code == 400
            assert denied_refresh.json()["error"] == "invalid_grant"

    # 11. Privacy (#25): logs use keyed email hashes (never raw emails or secrets/codes/tokens).
    # Unpinned deployments log the approved owner's google_sub once on sign-in, never an intruder's.
    log_text = caplog.text
    assert "email_hash=" in log_text
    assert "google_sub=google-sub-owner-123" in log_text
    for sensitive_val in (
        "owner@example.com",
        "Owner@Example.com",
        "intruder@evil.com",
        "google-sub-intruder-999",
        _TEST_ADVOCU_TOKEN,
        _TEST_GOOGLE_SECRET,
        _TEST_SIGNING_KEY,
        "google-auth-code-secret",
        "fake-google-id-token-secret",
        access_token,
        refresh_token,
        client_secret,
        auth_code,
        consent_cookie_val,
        signin_cookie_val,
    ):
        assert sensitive_val not in log_text


def test_streamable_http_consent_deny_xss_escaping_and_localhost_cookie(monkeypatch, tmp_path):
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    app = mcp_server.create_http_app(host="0.0.0.0", auth="google")
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    _, challenge = _pkce_pair()

    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        xss_name = '<script>alert("xss")</script>'
        reg = http.post("/register", json={"client_name": xss_name, "redirect_uris": [redirect_uri]})
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]

        auth_resp = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "deny-state-xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
        )
        assert auth_resp.status_code == 302
        consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]

        page = http.get("/oauth/consent", params={"state": consent_state})
        assert page.status_code == 200
        assert "<script>" not in page.text
        assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in page.text
        assert "claude.ai" in page.text
        assert "frame-ancestors 'none'" in page.headers.get("content-security-policy", "")
        assert page.headers.get("x-frame-options") == "DENY"
        assert page.headers.get("cache-control") == "no-store"

        form_state = _extract_hidden_input(page.text, "state")
        form_csrf_hash = _extract_hidden_input(page.text, "csrf_hash")

        # Unknown decision fails closed with 400
        bad_decision = http.post(
            "/oauth/consent",
            data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "maybe"},
        )
        assert bad_decision.status_code == 400

        # Deny returns access_denied to client's redirect_uri with its state
        deny_resp = http.post(
            "/oauth/consent",
            data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "deny"},
        )
        assert deny_resp.status_code == 302
        deny_loc = urlparse(deny_resp.headers["location"])
        assert f"{deny_loc.scheme}://{deny_loc.netloc}{deny_loc.path}" == redirect_uri
        deny_qs = parse_qs(deny_loc.query)
        assert deny_qs["error"] == ["access_denied"]
        assert deny_qs["state"] == ["deny-state-xyz"]
        assert "code" not in deny_qs

    # Plain http://localhost uses non-__Host- cookie without Secure so browsers accept it locally
    local_base = "http://localhost:8765"
    monkeypatch.setenv("ADVOCU_MCP_BASE_URL", local_base)
    local_app = mcp_server.create_http_app(host="127.0.0.1", auth="google")
    with TestClient(local_app, base_url=local_base, follow_redirects=False) as local_http:
        local_cb = "http://localhost:51234/cb"
        reg = local_http.post("/register", json={"client_name": "Local CLI", "redirect_uris": [local_cb]})
        assert reg.status_code == 201
        auth_resp = local_http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": reg.json()["client_id"],
                "redirect_uri": local_cb,
                "state": "local-state",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{local_base}/mcp",
            },
        )
        assert auth_resp.status_code == 302
        local_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
        local_page = local_http.get("/oauth/consent", params={"state": local_state})
        assert local_page.status_code == 200
        sc = local_page.headers.get("set-cookie", "")
        assert "advocu_consent=" in sc
        assert "__Host-advocu_consent=" not in sc
        assert "Secure" not in sc
        assert "HttpOnly" in sc
        assert "SameSite=lax" in sc

        approve_local = local_http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(local_page.text, "state"),
                "csrf_hash": _extract_hidden_input(local_page.text, "csrf_hash"),
                "decision": "approve",
            },
        )
        assert approve_local.status_code == 302
        assert urlparse(approve_local.headers["location"]).netloc == "accounts.google.com"


def test_streamable_http_startup_validation_loopback_none_and_cli_dispatch(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    from advocu.cli.config import Config

    # Missing ADVOCU_TOKEN fails fast even if local config.ini has a token
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    Config().set("default", "token", "local-profile-token")
    monkeypatch.delenv("ADVOCU_TOKEN", raising=False)
    with pytest.raises(ValueError, match="ADVOCU_TOKEN must be set"):
        mcp_server.create_http_app(host="127.0.0.1", auth="none")

    # --auth none refused on non-loopback hosts
    monkeypatch.setenv("ADVOCU_TOKEN", _TEST_ADVOCU_TOKEN)
    for non_loopback in ("0.0.0.0", "192.168.1.10", "::"):
        with pytest.raises(ValueError, match="loopback"):
            mcp_server.create_http_app(host=non_loopback, auth="none")

    # --auth google fails fast if required OAuth env vars are missing or signing key is too short
    for var in (
        "ADVOCU_MCP_BASE_URL",
        "ADVOCU_MCP_GOOGLE_CLIENT_ID",
        "ADVOCU_MCP_GOOGLE_CLIENT_SECRET",
        "ADVOCU_MCP_SIGNING_KEY",
        "ADVOCU_MCP_ALLOWED_EMAILS",
    ):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValueError, match="ADVOCU_MCP_ALLOWED_EMAILS"):
        mcp_server.create_http_app(host="0.0.0.0", auth="google")

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEY", "too-short")
    with pytest.raises(ValueError, match="at least 32 bytes"):
        mcp_server.create_http_app(host="0.0.0.0", auth="google")

    # --auth none works on loopback for local testing and uses env ADVOCU_TOKEN
    monkeypatch.delenv("ADVOCU_MCP_BASE_URL", raising=False)
    local_app = mcp_server.create_http_app(host="127.0.0.1", auth="none")
    with TestClient(local_app, base_url="http://127.0.0.1:8080") as http:
        assert http.get("/health").status_code == 200
        with respx.mock:
            route = respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                return_value=httpx.Response(200, json={"content": []})
            )
            res = http.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1:8080",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body("account_status", {"verify": True}),
            )
            assert res.status_code == 200, res.text
            assert route.calls[0].request.headers["authorization"] == f"Bearer {_TEST_ADVOCU_TOKEN}"

    # CLI main() dispatches stdio by default and uvicorn for streamable-http
    ran: list[tuple] = []
    monkeypatch.setattr(mcp_server.server, "run", lambda transport: ran.append(("stdio", transport)))
    mcp_server.main([])
    assert ran == [("stdio", "stdio")]

    monkeypatch.setenv("PORT", "9091")
    fake_uvicorn = mock.MagicMock()
    with mock.patch.dict("sys.modules", {"uvicorn": fake_uvicorn}):
        mcp_server.main(["--transport", "streamable-http", "--host", "127.0.0.1", "--auth", "none"])
    fake_uvicorn.run.assert_called_once()
    _, kwargs = fake_uvicorn.run.call_args
    assert kwargs == {"host": "127.0.0.1", "port": 9091, "access_log": False}


def test_streamable_http_mixed_callbacks_exact_and_boundary_matching(monkeypatch, tmp_path, caplog):
    import logging

    from starlette.testclient import TestClient

    gemini_exact = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-owner123"
    gemini_other_a = "https://oauth-redirect.googleusercontent.com/a/user_bound_custom-mcp-owner123"
    gemini_other_user = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-other999"

    _set_google_env(
        monkeypatch,
        tmp_path,
        extra_prefixes="https://custom.example.com/cb",
    )
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_REDIRECT_URIS", gemini_exact)
    app = mcp_server.create_http_app(host="0.0.0.0", auth="google")

    with caplog.at_level(logging.INFO, logger="advocu.mcp_auth"):
        with TestClient(app, base_url=_TEST_BASE_URL) as http:
            # 1. Mixed callback list (Gemini OpenAuth sending /r/, /a/, and sandbox URL) drops disallowed
            #    callbacks, registers the allowed exact URL, returns reduced redirect_uris, and logs dropped URLs.
            mixed = http.post(
                "/register",
                headers={"User-Agent": "OpenAuth"},
                json={
                    "client_name": "Gemini",
                    "redirect_uris": [gemini_exact, gemini_other_a, "https://sandbox.example.com/cb"],
                    "token_endpoint_auth_method": "client_secret_basic",
                },
            )
            assert mixed.status_code == 201, mixed.text
            mixed_data = mixed.json()
            assert mixed_data["redirect_uris"] == [gemini_exact]
            assert mixed_data["client_secret"]
            assert "OpenAuth" in caplog.text
            assert gemini_other_a in caplog.text
            assert "https://sandbox.example.com/cb" in caplog.text
            assert mixed_data["client_secret"] not in caplog.text

            # 2. All-disallowed list returns 400 and logs rejected URLs + User-Agent
            caplog.clear()
            all_bad = http.post(
                "/register",
                headers={"User-Agent": "EvilClient/1.0"},
                json={"client_name": "Bad", "redirect_uris": [gemini_other_user, "https://evil.example.com/cb"]},
            )
            assert all_bad.status_code == 400
            assert all_bad.json()["error"] == "invalid_redirect_uri"
            assert "EvilClient/1.0" in caplog.text
            assert gemini_other_user in caplog.text

            # 3. Exact matching rejects path/suffix/query extensions of the per-user Gemini URL
            for extended_uri in (
                f"{gemini_exact}/extra",
                f"{gemini_exact}4",
                f"{gemini_exact}?extra=1",
                gemini_other_a,
                gemini_other_user,
            ):
                resp = http.post("/register", json={"client_name": "Ext", "redirect_uris": [extended_uri]})
                assert resp.status_code == 400, (extended_uri, resp.text)

            # 4. Prefix matching respects strict path boundaries (/, ?, or end of path; no dot traversal)
            #    and built-in ChatGPT & Antigravity callbacks register cleanly out of the box.
            for ok_prefix_uri in (
                "https://custom.example.com/cb",
                "https://custom.example.com/cb/nested",
                "https://custom.example.com/cb?step=1",
                "https://chatgpt.com/connector_platform_oauth_redirect",
                "https://chatgpt.com/connector/oauth/conn-abc-123",
                "https://antigravity.google/oauth-callback",
                "https://antigravity.google.com/oauth/callback",
            ):
                resp = http.post(
                    "/register",
                    headers={"User-Agent": "antigravity-client/2.42.0"},
                    json={"client_name": "PrefixOK", "redirect_uris": [ok_prefix_uri]},
                )
                assert resp.status_code == 201, (ok_prefix_uri, resp.text)

            for bad_prefix_uri in (
                "https://custom.example.com/cb2",
                "https://custom.example.com/cb/../other",
                "https://chatgpt.com/connector-evil",
                "https://chatgpt.com/other",
                "https://antigravity.google/other",
                "https://antigravity.google/oauth-callback/extra",
                "https://antigravity.google.evil.com/oauth-callback",
            ):
                resp = http.post("/register", json={"client_name": "PrefixBad", "redirect_uris": [bad_prefix_uri]})
                assert resp.status_code == 400, (bad_prefix_uri, resp.text)


def test_streamable_http_token_auth_methods_dual_secret_and_logging(monkeypatch, tmp_path, caplog):
    import base64
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import quote
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.mcp_auth import GOOGLE_TOKEN_URL

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    monkeypatch.delenv("ADVOCU_MCP_ALLOWED_REDIRECT_URIS", raising=False)

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return {"email": "owner@example.com", "email_verified": True}

    app = mcp_server.create_http_app(host="0.0.0.0", auth="google", verify_google_id_token=stub_verify)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier, challenge = _pkce_pair()

    def basic_header(cid: str, csec: str) -> str:
        raw = f"{quote(cid, safe='')}:{quote(csec, safe='')}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    def mint_auth_code(http: TestClient, client_id: str) -> str:
        auth_resp = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "st-1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
        )
        assert auth_resp.status_code == 302
        consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
        page = http.get("/oauth/consent", params={"state": consent_state})
        assert page.status_code == 200
        approve = http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(page.text, "state"),
                "csrf_hash": _extract_hidden_input(page.text, "csrf_hash"),
                "decision": "approve",
            },
        )
        assert approve.status_code == 302
        google_state = parse_qs(urlparse(approve.headers["location"]).query)["state"][0]
        with respx.mock:
            respx.post(GOOGLE_TOKEN_URL).mock(
                return_value=httpx.Response(200, json={"id_token": "fake-google-id-token"})
            )
            cb = http.get("/oauth/google/callback", params={"code": "g-code", "state": google_state})
        assert cb.status_code == 302
        return parse_qs(urlparse(cb.headers["location"]).query)["code"][0]

    with caplog.at_level(logging.WARNING, logger="advocu.mcp_auth"):
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            # Register 3 clients: client_secret_basic, client_secret_post, and public none
            reg_basic = http.post(
                "/register",
                json={
                    "client_name": "BasicClient",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "client_secret_basic",
                },
            ).json()
            reg_post = http.post(
                "/register",
                json={
                    "client_name": "PostClient",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "client_secret_post",
                },
            ).json()
            reg_none = http.post(
                "/register",
                json={
                    "client_name": "PublicClient",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "none",
                },
            ).json()

            # A. client_secret_basic + Basic header -> 200
            code = mint_auth_code(http, reg_basic["client_id"])
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_basic["client_id"], reg_basic["client_secret"])},
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # B. client_secret_basic + form body secret (Gemini pattern) -> 200
            code = mint_auth_code(http, reg_basic["client_id"])
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": reg_basic["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # C. client_secret_post + form body -> 200
            code = mint_auth_code(http, reg_post["client_id"])
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_post["client_id"],
                    "client_secret": reg_post["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # D. client_secret_post + Basic header -> 200
            code = mint_auth_code(http, reg_post["client_id"])
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_post["client_id"], reg_post["client_secret"])},
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # E. Public client (none) with PKCE only -> 200
            code = mint_auth_code(http, reg_none["client_id"])
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_none["client_id"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # F. Wrong secret in body for client_secret_basic -> 401 + clear log, zero secrets logged
            caplog.clear()
            wrong_body_secret = "super-wrong-body-secret-do-not-log"
            r = http.post(
                "/token",
                headers={"User-Agent": "OpenAuth"},
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": wrong_body_secret,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401
            assert "registered_auth_method=client_secret_basic" in caplog.text
            assert "secret_arrival=body" in caplog.text
            assert wrong_body_secret not in caplog.text
            assert reg_basic["client_secret"] not in caplog.text

            # G. Missing secret for client_secret_post -> 401 + secret_arrival=missing
            caplog.clear()
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_post["client_id"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401
            assert "registered_auth_method=client_secret_post" in caplog.text
            assert "secret_arrival=missing" in caplog.text

            # H. Conflicting secrets in header and body -> 401 + secret_arrival=both_mismatch
            caplog.clear()
            wrong_hdr_secret = "wrong-header-secret-do-not-log"
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_basic["client_id"], wrong_hdr_secret)},
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": reg_basic["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401
            assert "secret_arrival=both_mismatch" in caplog.text
            assert wrong_hdr_secret not in caplog.text
            assert reg_basic["client_secret"] not in caplog.text


def test_redirect_uri_normalization_rejects_encoded_dots_and_backslashes():
    """#23: is_allowed_redirect_uri rejects percent-encoded dot segments and backslashes directly."""
    from advocu.mcp_auth import is_allowed_redirect_uri

    # Valid callbacks (including dots inside a segment name) remain allowed
    assert is_allowed_redirect_uri("https://chatgpt.com/connector/oauth/conn-abc.123") is True
    assert (
        is_allowed_redirect_uri(
            "https://custom.example.com/cb/nested.v1",
            extra_prefixes=("https://custom.example.com/cb",),
        )
        is True
    )

    for bad_uri in (
        "https://chatgpt.com/connector/oauth/%2e%2e/%2e%2e/x",
        "https://chatgpt.com/connector/oauth/%2E%2E/x",
        "https://chatgpt.com/connector/oauth/%2e/x",
        "https://chatgpt.com/connector/oauth/.%2e/x",
        "https://chatgpt.com/connector/oauth/%252e%252e/x",
        "https://chatgpt.com/connector/oauth/%2e%2e%2fx",
        "https://chatgpt.com/connector/oauth/foo%2f..%2f..%2fx",
        r"https://chatgpt.com/connector/oauth/\..\x",
        "https://chatgpt.com/connector/oauth/%5c..%5cx",
        "https://chatgpt.com/connector/oauth/%5C..%5Cx",
        "https://chatgpt.com/connector/oauth/a%2eb",
        r"https://chatgpt.com\@evil.com/connector/oauth/x",
    ):
        assert is_allowed_redirect_uri(bad_uri) is False, bad_uri


def test_streamable_http_google_sub_pinning(monkeypatch, tmp_path, caplog):
    """#24: ADVOCU_MCP_ALLOWED_SUBS pins sign-in, access tokens, and refreshes to Google account IDs."""
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.mcp_auth import GOOGLE_TOKEN_URL
    from advocu.mcp_auth import GoogleAuthConfig

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_SUBS", "100000000000000000001")

    id_token_claims: dict = {"email": "owner@example.com", "email_verified": True, "sub": "100000000000000000001"}

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return dict(id_token_claims)

    app = mcp_server.create_http_app(host="0.0.0.0", auth="google", verify_google_id_token=stub_verify)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier, challenge = _pkce_pair()

    def start_google_flow(http: TestClient, client_id: str) -> str:
        auth_resp = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "sub-state",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
        )
        assert auth_resp.status_code == 302
        consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
        page = http.get("/oauth/consent", params={"state": consent_state})
        assert page.status_code == 200
        approve = http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(page.text, "state"),
                "csrf_hash": _extract_hidden_input(page.text, "csrf_hash"),
                "decision": "approve",
            },
        )
        assert approve.status_code == 302
        return parse_qs(urlparse(approve.headers["location"]).query)["state"][0]

    with caplog.at_level(logging.DEBUG, logger="advocu"):
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            reg = http.post("/register", json={"client_name": "Claude", "redirect_uris": [redirect_uri]}).json()
            client_id = reg["client_id"]
            client_secret = reg["client_secret"]

            # Same email but wrong sub (e.g. reclaimed domain) is denied
            id_token_claims = {"email": "owner@example.com", "email_verified": True, "sub": "999999999999999999999"}
            g_state = start_google_flow(http, client_id)
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(return_value=httpx.Response(200, json={"id_token": "fake-id-token"}))
                wrong_sub_cb = http.get("/oauth/google/callback", params={"code": "gc", "state": g_state})
            assert wrong_sub_cb.status_code == 302
            assert parse_qs(urlparse(wrong_sub_cb.headers["location"]).query)["error"] == ["access_denied"]

            # Missing sub is also denied when pinning is enabled
            id_token_claims = {"email": "owner@example.com", "email_verified": True}
            g_state2 = start_google_flow(http, client_id)
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(return_value=httpx.Response(200, json={"id_token": "fake-id-token"}))
                missing_sub_cb = http.get("/oauth/google/callback", params={"code": "gc", "state": g_state2})
            assert missing_sub_cb.status_code == 302
            assert parse_qs(urlparse(missing_sub_cb.headers["location"]).query)["error"] == ["access_denied"]

            # Matching email and sub succeeds
            id_token_claims = {"email": "owner@example.com", "email_verified": True, "sub": "100000000000000000001"}
            g_state3 = start_google_flow(http, client_id)
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(return_value=httpx.Response(200, json={"id_token": "fake-id-token"}))
                ok_cb = http.get("/oauth/google/callback", params={"code": "gc", "state": g_state3})
            assert ok_cb.status_code == 302
            auth_code = parse_qs(urlparse(ok_cb.headers["location"]).query)["code"][0]

            tok_resp = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": verifier,
                },
            )
            assert tok_resp.status_code == 200
            access_token = tok_resp.json()["access_token"]
            refresh_token = tok_resp.json()["refresh_token"]

            # When pinning is already configured, google_sub is not logged
            assert "100000000000000000001" not in caplog.text
            assert "999999999999999999999" not in caplog.text
            assert "owner@example.com" not in caplog.text

            # Access token works while sub matches
            mcp_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            }
            ok_call = http.post(
                "/mcp", headers=mcp_headers, json=_mcp_tool_call_body("account_status", {"verify": False})
            )
            assert ok_call.status_code == 200

        # Changing ADVOCU_MCP_ALLOWED_SUBS immediately rejects both existing access and refresh tokens
        other_sub_cfg = GoogleAuthConfig(
            base_url=_TEST_BASE_URL,
            google_client_id="google-client-id.apps.googleusercontent.com",
            google_client_secret=_TEST_GOOGLE_SECRET,
            signing_key=_TEST_SIGNING_KEY,
            allowed_emails=frozenset({"owner@example.com"}),
            allowed_subs=frozenset({"200000000000000000002"}),
        )
        app2 = mcp_server.create_http_app(host="0.0.0.0", auth="google", google_auth_config=other_sub_cfg)
        with TestClient(app2, base_url=_TEST_BASE_URL) as http2:
            assert (
                http2.post(
                    "/mcp",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "Authorization": f"Bearer {access_token}",
                    },
                    json=_mcp_tool_call_body("account_status", {"verify": False}),
                ).status_code
                == 401
            )
            denied_refresh = http2.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert denied_refresh.status_code == 400
            assert denied_refresh.json()["error"] == "invalid_grant"


def test_streamable_http_max_session_lifetime_caps_refresh(monkeypatch, tmp_path):
    """#22: auth_time is preserved across refreshes and enforces a stateless max session lifetime."""
    import time as _time
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    import jwt
    from starlette.testclient import TestClient

    from advocu.mcp_auth import GOOGLE_TOKEN_URL
    from advocu.mcp_auth import GoogleAuthConfig

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")

    # Invalid ADVOCU_MCP_MAX_SESSION_DAYS fails fast
    for bad_days in ("0", "-5", "abc"):
        monkeypatch.setenv("ADVOCU_MCP_MAX_SESSION_DAYS", bad_days)
        with pytest.raises(ValueError, match="ADVOCU_MCP_MAX_SESSION_DAYS"):
            GoogleAuthConfig.from_env()
    monkeypatch.setenv("ADVOCU_MCP_MAX_SESSION_DAYS", "10")

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return {"email": "owner@example.com", "email_verified": True, "sub": "sub-1"}

    app = mcp_server.create_http_app(host="0.0.0.0", auth="google", verify_google_id_token=stub_verify)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier, challenge = _pkce_pair()

    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        reg = http.post("/register", json={"client_name": "Claude", "redirect_uris": [redirect_uri]}).json()
        client_id = reg["client_id"]
        client_secret = reg["client_secret"]

        auth_resp = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "st",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
        )
        consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
        page = http.get("/oauth/consent", params={"state": consent_state})
        approve = http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(page.text, "state"),
                "csrf_hash": _extract_hidden_input(page.text, "csrf_hash"),
                "decision": "approve",
            },
        )
        google_state = parse_qs(urlparse(approve.headers["location"]).query)["state"][0]
        with respx.mock:
            respx.post(GOOGLE_TOKEN_URL).mock(return_value=httpx.Response(200, json={"id_token": "fake-id-token"}))
            cb = http.get("/oauth/google/callback", params={"code": "gc", "state": google_state})
        auth_code = parse_qs(urlparse(cb.headers["location"]).query)["code"][0]

        tok1 = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
        ).json()
        refresh1_claims = jwt.decode(tok1["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])
        assert "auth_time" in refresh1_claims
        # With ADVOCU_MCP_MAX_SESSION_DAYS=10 (< 30d refresh TTL), exp is clamped to auth_time + 10d
        assert refresh1_claims["exp"] == refresh1_claims["auth_time"] + 10 * 24 * 3600

        # Refreshing preserves the original auth_time (never resets it)
        tok2 = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tok1["refresh_token"],
                "client_id": client_id,
                "client_secret": client_secret,
            },
        ).json()
        refresh2_claims = jwt.decode(tok2["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])
        assert refresh2_claims["auth_time"] == refresh1_claims["auth_time"]
        assert refresh2_claims["exp"] == refresh1_claims["auth_time"] + 10 * 24 * 3600

        # A refresh token whose auth_time is older than max_session_ttl_seconds is rejected even if exp is future
        now = int(_time.time())
        expired_session_refresh = jwt.encode(
            {
                "iss": _TEST_BASE_URL,
                "typ": "advocu_refresh",
                "iat": now,
                "exp": now + 3600,
                "auth_time": now - (11 * 24 * 3600),
                "client_id": client_id,
                "sub": "owner@example.com",
                "google_sub": "sub-1",
                "scopes": [],
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
            _TEST_SIGNING_KEY,
            algorithm="HS256",
        )
        denied = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": expired_session_refresh,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert denied.status_code == 400
        assert denied.json()["error"] == "invalid_grant"

        # Legacy refresh token without auth_time, issued recently, survives deploy:
        # refreshes cleanly, seeds auth_time from legacy iat, and clamps exp to iat + cap.
        legacy_recent_iat = now - 3600
        legacy_recent_refresh = jwt.encode(
            {
                "iss": _TEST_BASE_URL,
                "typ": "advocu_refresh",
                "iat": legacy_recent_iat,
                "exp": now + (29 * 24 * 3600),
                "client_id": client_id,
                "sub": "owner@example.com",
                "scopes": [],
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
            _TEST_SIGNING_KEY,
            algorithm="HS256",
        )
        upgraded = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": legacy_recent_refresh,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert upgraded.status_code == 200, upgraded.text
        upgraded_json = upgraded.json()
        upgraded_refresh_claims = jwt.decode(upgraded_json["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])
        assert upgraded_refresh_claims["auth_time"] == legacy_recent_iat
        assert upgraded_refresh_claims["exp"] == legacy_recent_iat + 10 * 24 * 3600
        assert (
            http.post(
                "/mcp",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {upgraded_json['access_token']}",
                },
                json=_mcp_tool_call_body("account_status", {"verify": False}),
            ).status_code
            == 200
        )

        # Legacy refresh token without auth_time falls back to iat and is rejected past max session lifetime
        legacy_expired_refresh = jwt.encode(
            {
                "iss": _TEST_BASE_URL,
                "typ": "advocu_refresh",
                "iat": now - (11 * 24 * 3600),
                "exp": now + 3600,
                "client_id": client_id,
                "sub": "owner@example.com",
                "scopes": [],
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
            _TEST_SIGNING_KEY,
            algorithm="HS256",
        )
        denied_legacy = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": legacy_expired_refresh,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert denied_legacy.status_code == 400
        assert denied_legacy.json()["error"] == "invalid_grant"

        # Access token whose auth_time exceeds max_session_ttl_seconds is also rejected immediately
        expired_session_access = jwt.encode(
            {
                "iss": _TEST_BASE_URL,
                "typ": "advocu_access",
                "iat": now,
                "exp": now + 3600,
                "aud": f"{_TEST_BASE_URL}/mcp",
                "auth_time": now - (11 * 24 * 3600),
                "client_id": client_id,
                "sub": "owner@example.com",
                "google_sub": "sub-1",
                "scopes": [],
                "resource": f"{_TEST_BASE_URL}/mcp",
            },
            _TEST_SIGNING_KEY,
            algorithm="HS256",
        )
        assert (
            http.post(
                "/mcp",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {expired_session_access}",
                },
                json=_mcp_tool_call_body("account_status", {"verify": False}),
            ).status_code
            == 401
        )


_CLAUDE_CODE_CIMD_URL = "https://claude.ai/oauth/claude-code-client-metadata"
_CLAUDE_CODE_CIMD_DOC = {
    "client_id": _CLAUDE_CODE_CIMD_URL,
    "client_name": "Claude Code",
    "client_uri": "https://claude.ai",
    "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "application_type": "native",
    "token_endpoint_auth_method": "none",
}


def test_streamable_http_cimd_discovery_and_feature_flags(monkeypatch, tmp_path):
    """#16: CIMD feature flags, metadata advertising, DCR toggle, and fail-fast when both are off."""
    from starlette.testclient import TestClient

    from advocu.mcp_auth import GoogleAuthConfig

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.delenv("ADVOCU_MCP_CIMD", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_DCR", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_CIMD_ALLOWED_HOSTS", raising=False)

    fetch_count = 0

    def cimd_transport(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, json=_CLAUDE_CODE_CIMD_DOC, headers={"Content-Type": "application/json"})

    # Default settings: CIMD on, DCR on; advertises CIMD and fetches/accepts URL client IDs
    app_default = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        cimd_resolver=lambda host: ["93.184.216.34"],
        cimd_transport=httpx.MockTransport(cimd_transport),
    )
    with TestClient(app_default, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        asm = http.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        asm_json = asm.json()
        assert asm_json["client_id_metadata_document_supported"] is True
        assert asm_json["registration_endpoint"] == f"{_TEST_BASE_URL}/register"
        assert "none" in asm_json["token_endpoint_auth_methods_supported"]

        _, challenge = _pkce_pair()
        auth_default = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": _CLAUDE_CODE_CIMD_URL,
                "redirect_uri": "http://localhost:3118/callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert auth_default.status_code == 302
        assert fetch_count == 1

        # Mint a DCR client JWT while DCR is enabled so we can verify it stays valid when DCR is disabled
        reg = http.post(
            "/register",
            json={"client_name": "existing-dcr", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
        )
        assert reg.status_code == 201
        existing_dcr_id = reg.json()["client_id"]

    # Explicit CIMD off, DCR on: omits CIMD metadata field and rejects URL client IDs without fetching
    fetch_count = 0
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "false")
    monkeypatch.setenv("ADVOCU_MCP_DCR", "true")
    app_cimd_off = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        cimd_resolver=lambda host: ["93.184.216.34"],
        cimd_transport=httpx.MockTransport(cimd_transport),
    )
    with TestClient(app_cimd_off, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        asm_off = http.get("/.well-known/oauth-authorization-server").json()
        assert "client_id_metadata_document_supported" not in asm_off
        assert asm_off["registration_endpoint"] == f"{_TEST_BASE_URL}/register"
        assert "none" in asm_off["token_endpoint_auth_methods_supported"]

        _, challenge = _pkce_pair()
        auth_off = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": _CLAUDE_CODE_CIMD_URL,
                "redirect_uri": "http://localhost:3118/callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert auth_off.status_code == 400
        assert fetch_count == 0

    # CIMD on, DCR off: removes /register and registration_endpoint, but existing DCR JWTs still resolve
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.setenv("ADVOCU_MCP_DCR", "false")
    app_cimd_only = mcp_server.create_http_app(host="0.0.0.0", auth="google")
    with TestClient(app_cimd_only, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        asm_cimd = http.get("/.well-known/oauth-authorization-server").json()
        assert asm_cimd["client_id_metadata_document_supported"] is True
        assert "registration_endpoint" not in asm_cimd
        assert "none" in asm_cimd["token_endpoint_auth_methods_supported"]

        reg_disabled = http.post(
            "/register",
            json={"client_name": "x", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
        )
        assert reg_disabled.status_code == 404

        _, challenge = _pkce_pair()
        dcr_still_works = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": existing_dcr_id,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert dcr_still_works.status_code == 302

    # Both off: startup fails fast
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "false")
    monkeypatch.setenv("ADVOCU_MCP_DCR", "false")
    with pytest.raises(ValueError, match="ADVOCU_MCP_CIMD"):
        GoogleAuthConfig.from_env()


def test_streamable_http_cimd_full_flow_claude_code_and_log_hygiene(monkeypatch, tmp_path, caplog):
    """#16: End-to-end CIMD flow with Claude Code metadata, loopback consent warning, no refetch, and log hygiene."""
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.mcp_auth import GOOGLE_TOKEN_URL

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.setenv("ADVOCU_MCP_DCR", "true")
    monkeypatch.delenv("ADVOCU_MCP_CIMD_ALLOWED_HOSTS", raising=False)

    body_secret_marker = "CIMD_DOC_BODY_SHOULD_NEVER_BE_LOGGED_987654"
    doc_with_marker = {**_CLAUDE_CODE_CIMD_DOC, "x_test_marker": body_secret_marker}
    captured_requests: list[httpx.Request] = []

    def cimd_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json=doc_with_marker,
            headers={"Content-Type": "application/json", "Cache-Control": "public, max-age=300"},
        )

    def stub_verify_id_token(raw_id_token: str, audience: str) -> dict:
        assert raw_id_token == "fake-google-id-token-secret"
        assert audience == "google-client-id.apps.googleusercontent.com"
        return {"email": "Owner@Example.com", "email_verified": True, "sub": "google-sub-owner-123"}

    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub_verify_id_token,
        cimd_resolver=lambda host: ["93.184.216.34"] if host == "claude.ai" else [],
        cimd_transport=httpx.MockTransport(cimd_handler),
    )

    redirect_uri = "http://localhost:3118/callback"
    verifier, challenge = _pkce_pair()

    with caplog.at_level(logging.DEBUG, logger="advocu"):
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            auth_resp = http.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": _CLAUDE_CODE_CIMD_URL,
                    "redirect_uri": redirect_uri,
                    "state": "cimd-state-123",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
            )
            assert auth_resp.status_code == 302, auth_resp.text
            assert len(captured_requests) == 1
            assert captured_requests[0].url.host == "93.184.216.34"
            assert captured_requests[0].headers["host"] == "claude.ai"
            assert captured_requests[0].extensions.get("sni_hostname") == "claude.ai"

            consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
            consent_page = http.get("/oauth/consent", params={"state": consent_state})
            assert consent_page.status_code == 200
            assert "Claude Code" in consent_page.text
            assert "Verified client ID host:" in consent_page.text
            assert "claude.ai" in consent_page.text
            assert "localhost:3118" in consent_page.text
            assert "Any app on this computer can use this callback" in consent_page.text
            assert "frame-ancestors 'none'" in consent_page.headers.get("content-security-policy", "")
            assert consent_page.headers.get("x-frame-options") == "DENY"
            assert consent_page.headers.get("cache-control") == "no-store"
            # Consent rendering reads the host from signed consent state without refetching the document.
            assert len(captured_requests) == 1

            form_state = _extract_hidden_input(consent_page.text, "state")
            form_csrf_hash = _extract_hidden_input(consent_page.text, "csrf_hash")
            approve_resp = http.post(
                "/oauth/consent",
                data={"state": form_state, "csrf_hash": form_csrf_hash, "decision": "approve"},
            )
            assert approve_resp.status_code == 302
            assert len(captured_requests) == 1

            signed_state = parse_qs(urlparse(approve_resp.headers["location"]).query)["state"][0]
            with respx.mock:
                respx.post(GOOGLE_TOKEN_URL).mock(
                    return_value=httpx.Response(200, json={"id_token": "fake-google-id-token-secret"})
                )
                cb_resp = http.get(
                    "/oauth/google/callback",
                    params={"code": "google-auth-code-secret", "state": signed_state},
                )
            assert cb_resp.status_code == 302
            cb_loc = urlparse(cb_resp.headers["location"])
            assert f"{cb_loc.scheme}://{cb_loc.netloc}{cb_loc.path}" == redirect_uri
            cb_qs = parse_qs(cb_loc.query)
            assert cb_qs["state"] == ["cimd-state-123"]
            auth_code = cb_qs["code"][0]

            # Public client token exchange: PKCE verifier, no client_secret
            tok_resp = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": redirect_uri,
                    "client_id": _CLAUDE_CODE_CIMD_URL,
                    "code_verifier": verifier,
                },
            )
            assert tok_resp.status_code == 200, tok_resp.text
            tok_json = tok_resp.json()
            access_token = tok_json["access_token"]
            refresh_token = tok_json["refresh_token"]

            mcp_call = http.post(
                "/mcp",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {access_token}",
                },
                json=_mcp_tool_call_body("account_status", {"verify": False}),
            )
            assert mcp_call.status_code == 200

            # Refresh without client_secret
            refreshed = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": _CLAUDE_CODE_CIMD_URL,
                },
            )
            assert refreshed.status_code == 200, refreshed.text
            new_access_token = refreshed.json()["access_token"]

            # Loopback consent warning also renders for DCR loopback clients
            dcr_reg = http.post(
                "/register",
                json={"client_name": "Local DCR CLI", "redirect_uris": ["http://127.0.0.1:43210/cb"]},
            )
            assert dcr_reg.status_code == 201
            dcr_auth = http.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": dcr_reg.json()["client_id"],
                    "redirect_uri": "http://127.0.0.1:43210/cb",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                },
            )
            assert dcr_auth.status_code == 302
            dcr_consent_state = parse_qs(urlparse(dcr_auth.headers["location"]).query)["state"][0]
            dcr_consent = http.get("/oauth/consent", params={"state": dcr_consent_state})
            assert dcr_consent.status_code == 200
            assert "Any app on this computer can use this callback" in dcr_consent.text
            assert "Verified client ID host:" not in dcr_consent.text

    logs = caplog.text
    for forbidden in (
        _TEST_ADVOCU_TOKEN,
        _TEST_GOOGLE_SECRET,
        _TEST_SIGNING_KEY,
        "fake-google-id-token-secret",
        "google-auth-code-secret",
        auth_code,
        access_token,
        refresh_token,
        new_access_token,
        "owner@example.com",
        "Owner@Example.com",
        body_secret_marker,
    ):
        assert forbidden not in logs


def test_streamable_http_cimd_redirect_matching_and_allowlist(monkeypatch, tmp_path):
    """#16: RFC 8252 §7.3 loopback matching, literal host enforcement, and document redirect filtering."""
    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.delenv("ADVOCU_MCP_CIMD_ALLOWED_HOSTS", raising=False)

    docs = {
        "https://clients.example/localhost-only": {
            "client_id": "https://clients.example/localhost-only",
            "client_name": "Localhost Only",
            "redirect_uris": ["http://localhost/callback"],
            "token_endpoint_auth_method": "none",
        },
        "https://clients.example/mixed": {
            "client_id": "https://clients.example/mixed",
            "client_name": "Mixed Redirects",
            "redirect_uris": [
                "https://evil.example/steal",
                "https://claude.ai/api/mcp/auth_callback",
            ],
            "token_endpoint_auth_method": "none",
        },
        "https://clients.example/all-disallowed": {
            "client_id": "https://clients.example/all-disallowed",
            "client_name": "Bad Redirects",
            "redirect_uris": ["https://evil.example/steal"],
            "token_endpoint_auth_method": "none",
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        full_url = f"https://{request.headers['host']}{request.url.raw_path.decode('ascii')}"
        return httpx.Response(200, json=docs[full_url], headers={"Content-Type": "application/json"})

    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        cimd_resolver=lambda host: ["93.184.216.34"],
        cimd_transport=httpx.MockTransport(handler),
    )
    _, challenge = _pkce_pair()

    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        # Port-ignored loopback match works
        ok_loopback = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/localhost-only",
                "redirect_uri": "http://localhost:54321/callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert ok_loopback.status_code == 302

        # localhost vs 127.0.0.1 cross-match is refused
        cross_host = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/localhost-only",
                "redirect_uri": "http://127.0.0.1:54321/callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert cross_host.status_code == 400

        # Path mismatch is refused
        bad_path = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/localhost-only",
                "redirect_uri": "http://localhost:54321/other",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert bad_path.status_code == 400

        # Mixed redirects: allowed URI works, disallowed URI dropped and refused
        ok_mixed = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/mixed",
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert ok_mixed.status_code == 302

        bad_mixed = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/mixed",
                "redirect_uri": "https://evil.example/steal",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert bad_mixed.status_code == 400

        # All redirects disallowed: get_client returns None and /authorize gives 400
        all_bad = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": "https://clients.example/all-disallowed",
                "redirect_uri": "https://evil.example/steal",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert all_bad.status_code == 400


def test_cimd_document_validation_and_fetch_limits(monkeypatch, caplog):
    """#16: Reject malformed CIMD documents, deep JSON, confidential auth, 3xx, non-JSON, >64 KiB, and timeouts."""
    import logging

    from advocu.mcp_auth import CIMDMetadataFetcher

    base_url = "https://meta.example/client.json"
    valid_doc = {
        "client_id": base_url,
        "client_name": "Valid Client",
        "redirect_uris": ["http://localhost/callback"],
        "token_endpoint_auth_method": "none",
    }

    cases: list[tuple[str, httpx.MockTransport]] = [
        (
            "mismatched client_id",
            httpx.MockTransport(
                lambda req: httpx.Response(200, json={**valid_doc, "client_id": "https://meta.example/other.json"})
            ),
        ),
        (
            "missing client_name",
            httpx.MockTransport(
                lambda req: httpx.Response(200, json={k: v for k, v in valid_doc.items() if k != "client_name"})
            ),
        ),
        (
            "missing redirect_uris",
            httpx.MockTransport(
                lambda req: httpx.Response(200, json={k: v for k, v in valid_doc.items() if k != "redirect_uris"})
            ),
        ),
        (
            "private_key_jwt",
            httpx.MockTransport(
                lambda req: httpx.Response(200, json={**valid_doc, "token_endpoint_auth_method": "private_key_jwt"})
            ),
        ),
        (
            "client_secret_post",
            httpx.MockTransport(
                lambda req: httpx.Response(200, json={**valid_doc, "token_endpoint_auth_method": "client_secret_post"})
            ),
        ),
        (
            "non-object JSON",
            httpx.MockTransport(lambda req: httpx.Response(200, json=["not", "an", "object"])),
        ),
        (
            "over 64 KiB body",
            httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    content=b'{"client_id":"' + b"a" * 70000 + b'"}',
                    headers={"Content-Type": "application/json"},
                )
            ),
        ),
        (
            "non-JSON content type",
            httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    content=json.dumps(valid_doc).encode("utf-8"),
                    headers={"Content-Type": "text/plain"},
                )
            ),
        ),
        (
            "3xx redirect",
            httpx.MockTransport(
                lambda req: httpx.Response(302, headers={"Location": "https://other.example/redirected"})
            ),
        ),
    ]

    def timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=req)

    cases.append(("timeout", httpx.MockTransport(timeout_handler)))

    for label, transport in cases:
        fetcher = CIMDMetadataFetcher(
            resolver=lambda host: ["93.184.216.34"],
            transport=transport,
        )
        assert asyncio.run(fetcher.fetch(base_url)) is None, f"Expected rejection for {label}"

    # Deeply nested JSON under 64 KiB raises RecursionError on Python <=3.13 and parses as a list on 3.14+.
    nested_body = b"[" * 30000 + b"]" * 30000
    assert len(nested_body) < 64 * 1024
    nested_fetcher = CIMDMetadataFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, content=nested_body, headers={"Content-Type": "application/json"})
        ),
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="advocu.mcp_auth"):
        assert asyncio.run(nested_fetcher.fetch(base_url)) is None
    assert "reason=invalid_json" in caplog.text or "reason=not_json_object" in caplog.text

    # Directly verify RecursionError from json.loads maps to invalid_json on all Python versions.
    def raise_recursion(_text: str):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("advocu.mcp_auth.json.loads", raise_recursion)
    rec_fetcher = CIMDMetadataFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, content=b"{}", headers={"Content-Type": "application/json"})
        ),
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="advocu.mcp_auth"):
        assert asyncio.run(rec_fetcher.fetch(base_url)) is None
    assert "reason=invalid_json" in caplog.text


_CLAUDE_AI_CIMD_URL = "https://claude.ai/oauth/mcp-oauth-client-metadata"
_CLAUDE_AI_CIMD_DOC = {
    "client_id": _CLAUDE_AI_CIMD_URL,
    "client_name": "Claude",
    "client_uri": "https://claude.ai",
    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
    "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"],
    "response_types": ["code"],
    "token_endpoint_auth_method": "none",
}


def test_streamable_http_cimd_ignores_unsupported_grant_and_response_types(monkeypatch, tmp_path):
    """#16: claude.ai's document lists jwt-bearer; unsupported types are dropped, not fatal."""
    from starlette.testclient import TestClient

    from advocu.mcp_auth import CIMDMetadataFetcher

    def fetch_doc(doc: dict):
        fetcher = CIMDMetadataFetcher(
            resolver=lambda host: ["93.184.216.34"],
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json=doc, headers={"Content-Type": "application/json"})
            ),
        )
        return asyncio.run(fetcher.fetch(doc["client_id"]))

    doc = fetch_doc(_CLAUDE_AI_CIMD_DOC)
    assert doc is not None
    assert doc.grant_types == ("authorization_code", "refresh_token")
    assert doc.response_types == ("code",)

    extra_response = fetch_doc({**_CLAUDE_AI_CIMD_DOC, "response_types": ["code", "token"]})
    assert extra_response is not None
    assert extra_response.response_types == ("code",)

    for rejected in (
        {"grant_types": ["refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"]},
        {"grant_types": []},
        {"grant_types": "authorization_code"},
        {"grant_types": ["authorization_code", 7]},
        {"response_types": ["token"]},
        {"response_types": []},
    ):
        assert fetch_doc({**_CLAUDE_AI_CIMD_DOC, **rejected}) is None, rejected

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.delenv("ADVOCU_MCP_CIMD_ALLOWED_HOSTS", raising=False)
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        cimd_resolver=lambda host: ["93.184.216.34"],
        cimd_transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json=_CLAUDE_AI_CIMD_DOC, headers={"Content-Type": "application/json"})
        ),
    )
    _, challenge = _pkce_pair()
    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        resp = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": _CLAUDE_AI_CIMD_URL,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "s",
            },
        )
        assert resp.status_code == 302
        assert "/oauth/consent" in resp.headers["location"]


def test_cimd_ssrf_guards_and_dns_pinning(monkeypatch):
    """#16: SSRF URL/IP rejections make zero HTTP calls; public IPs are pinned with Host, SNI, and trust_env=False."""
    from advocu.mcp_auth import CIMDMetadataFetcher

    http_calls = 0

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={})

    bad_urls = (
        "http://claude.ai/oauth/meta",
        "https://[x/a",
        "https://93.184.216.34/oauth/meta",
        "https://[2606:2800:220:1:248:1893:25c8:1946]/oauth/meta",
        "https://claude.ai:8443/oauth/meta",
        "https://claude.ai:443/oauth/meta",
        "https://user:pass@claude.ai/oauth/meta",
        "https://claude.ai/oauth/meta#frag",
        "https://claude.ai/",
        "https://claude.ai",
        "https://claude.ai/" + "a" * 600,
    )
    for bad_url in bad_urls:
        fetcher = CIMDMetadataFetcher(
            resolver=lambda host: ["93.184.216.34"],
            transport=httpx.MockTransport(fail_if_called),
        )
        assert asyncio.run(fetcher.fetch(bad_url)) is None, bad_url
    assert http_calls == 0

    blocked_ip_sets = (
        ["127.0.0.1"],
        ["10.0.0.5"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["224.0.0.1"],
        ["::1"],
        ["::ffff:127.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],
    )
    for idx, ip_list in enumerate(blocked_ip_sets):
        fetcher = CIMDMetadataFetcher(
            resolver=lambda host, ips=ip_list: ips,
            transport=httpx.MockTransport(fail_if_called),
        )
        assert asyncio.run(fetcher.fetch(f"https://ssrf-{idx}.example/meta")) is None, ip_list
    assert http_calls == 0

    # Valid public IPv4 and IPv6 addresses: connection targets pinned IP with Host + SNI set to hostname
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        cid = f"https://{request.headers['host']}{request.url.raw_path.decode('ascii')}"
        return httpx.Response(
            200,
            json={
                "client_id": cid,
                "client_name": "Pinned Client",
                "redirect_uris": ["http://localhost/callback"],
                "token_endpoint_auth_method": "none",
            },
        )

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    client_trust_env_values: list[bool] = []
    real_async_client = httpx.AsyncClient

    def recording_async_client(*args, **kwargs):
        client_trust_env_values.append(bool(kwargs.get("trust_env", True)))
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("advocu.mcp_auth.httpx.AsyncClient", recording_async_client)

    v4_fetcher = CIMDMetadataFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(ok_handler),
    )
    v4_doc = asyncio.run(v4_fetcher.fetch("https://app.example/meta.json"))
    assert v4_doc is not None
    assert client_trust_env_values == [False]
    assert seen[-1].url.host == "93.184.216.34"
    assert seen[-1].headers["host"] == "app.example"
    assert seen[-1].extensions.get("sni_hostname") == "app.example"

    v6_fetcher = CIMDMetadataFetcher(
        resolver=lambda host: ["2606:2800:220:1:248:1893:25c8:1946"],
        transport=httpx.MockTransport(ok_handler),
    )
    v6_doc = asyncio.run(v6_fetcher.fetch("https://v6.example/meta.json"))
    assert v6_doc is not None
    assert seen[-1].url.host == "2606:2800:220:1:248:1893:25c8:1946"
    assert seen[-1].headers["host"] == "v6.example"
    assert seen[-1].extensions.get("sni_hostname") == "v6.example"


def test_cimd_cache_ttl_clamping_failure_cache_eviction_and_host_allowlist():
    """#16: Cache-Control clamping, failure caching, bounded eviction, and host allowlist."""
    from advocu.mcp_auth import CIMDMetadataFetcher

    now = [1000.0]
    fetch_calls: list[str] = []
    next_response: dict[str, httpx.Response] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        cid = f"https://{request.headers['host']}{request.url.raw_path.decode('ascii')}"
        fetch_calls.append(cid)
        return next_response[cid]

    def make_ok(cid: str, cache_control: str | None = None) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if cache_control is not None:
            headers["Cache-Control"] = cache_control
        return httpx.Response(
            200,
            json={
                "client_id": cid,
                "client_name": "Cached",
                "redirect_uris": ["http://localhost/cb"],
                "token_endpoint_auth_method": "none",
            },
            headers=headers,
        )

    fetcher = CIMDMetadataFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
        clock=lambda: now[0],
        max_cache_entries=3,
    )

    # max-age=10 clamps up to 60s
    u_min = "https://c1.example/m"
    next_response[u_min] = make_ok(u_min, "public, max-age=10")
    assert asyncio.run(fetcher.fetch(u_min)) is not None
    now[0] += 59
    assert asyncio.run(fetcher.fetch(u_min)) is not None
    assert fetch_calls.count(u_min) == 1
    now[0] += 2
    assert asyncio.run(fetcher.fetch(u_min)) is not None
    assert fetch_calls.count(u_min) == 2

    # max-age=99999 clamps down to 3600s
    u_max = "https://c2.example/m"
    next_response[u_max] = make_ok(u_max, "public, max-age=99999")
    assert asyncio.run(fetcher.fetch(u_max)) is not None
    now[0] += 3599
    assert asyncio.run(fetcher.fetch(u_max)) is not None
    assert fetch_calls.count(u_max) == 1
    now[0] += 2
    assert asyncio.run(fetcher.fetch(u_max)) is not None
    assert fetch_calls.count(u_max) == 2

    # Failure cached for 60s
    u_fail = "https://fail.example/m"
    next_response[u_fail] = httpx.Response(500)
    assert asyncio.run(fetcher.fetch(u_fail)) is None
    assert fetch_calls.count(u_fail) == 1
    now[0] += 30
    assert asyncio.run(fetcher.fetch(u_fail)) is None
    assert fetch_calls.count(u_fail) == 1
    now[0] += 31
    next_response[u_fail] = make_ok(u_fail, "no-store")
    assert asyncio.run(fetcher.fetch(u_fail)) is not None
    assert fetch_calls.count(u_fail) == 2
    # no-store uses the 60s cache floor
    now[0] += 59
    assert asyncio.run(fetcher.fetch(u_fail)) is not None
    assert fetch_calls.count(u_fail) == 2
    now[0] += 2
    assert asyncio.run(fetcher.fetch(u_fail)) is not None
    assert fetch_calls.count(u_fail) == 3

    # Bounded eviction: cache currently holds u_min (expired), u_max, u_fail; add 3 fresh entries to force eviction
    fetch_calls.clear()
    for i in range(1, 5):
        u = f"https://evict-{i}.example/m"
        next_response[u] = make_ok(u, "max-age=600")
        assert asyncio.run(fetcher.fetch(u)) is not None
    assert len(fetcher._cache) == 3
    # evict-1 was evicted (oldest), so fetching it again hits the network; evict-4 is still cached
    assert asyncio.run(fetcher.fetch("https://evict-4.example/m")) is not None
    assert fetch_calls.count("https://evict-4.example/m") == 1
    assert asyncio.run(fetcher.fetch("https://evict-1.example/m")) is not None
    assert fetch_calls.count("https://evict-1.example/m") == 2

    # Host allowlist rejects unlisted host with zero resolver or HTTP calls
    resolver_calls = 0

    def counting_resolver(host: str) -> list[str]:
        nonlocal resolver_calls
        resolver_calls += 1
        return ["93.184.216.34"]

    restricted = CIMDMetadataFetcher(
        allowed_hosts=frozenset({"claude.ai"}),
        resolver=counting_resolver,
        transport=httpx.MockTransport(handler),
    )
    assert asyncio.run(restricted.fetch("https://unlisted.example/m")) is None
    assert resolver_calls == 0

    next_response[_CLAUDE_CODE_CIMD_URL] = make_ok(_CLAUDE_CODE_CIMD_URL)
    assert asyncio.run(restricted.fetch(_CLAUDE_CODE_CIMD_URL)) is not None
    assert resolver_calls == 1


def _complete_google_login(
    http: Any,
    *,
    client_id: str,
    redirect_uri: str,
    challenge: str,
    state: str = "rot-state",
) -> str:
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from advocu.mcp_auth import GOOGLE_TOKEN_URL

    auth_resp = http.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{_TEST_BASE_URL}/mcp",
        },
    )
    assert auth_resp.status_code == 302, auth_resp.text
    consent_state = parse_qs(urlparse(auth_resp.headers["location"]).query)["state"][0]
    page = http.get("/oauth/consent", params={"state": consent_state})
    assert page.status_code == 200
    approve = http.post(
        "/oauth/consent",
        data={
            "state": _extract_hidden_input(page.text, "state"),
            "csrf_hash": _extract_hidden_input(page.text, "csrf_hash"),
            "decision": "approve",
        },
    )
    assert approve.status_code == 302
    google_state = parse_qs(urlparse(approve.headers["location"]).query)["state"][0]
    with respx.mock:
        respx.post(GOOGLE_TOKEN_URL).mock(return_value=httpx.Response(200, json={"id_token": "fake-id-token"}))
        cb = http.get("/oauth/google/callback", params={"code": "gc", "state": google_state})
    assert cb.status_code == 302
    return parse_qs(urlparse(cb.headers["location"]).query)["code"][0]


def test_streamable_http_public_client_refresh_rotation_and_reuse_detection(monkeypatch, tmp_path, caplog):
    """#42: Public clients (DCR auth=none and CIMD) rotate refresh tokens and revoke the family on reuse."""
    import logging
    import time as _time

    import jwt
    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.setenv("ADVOCU_MCP_DCR", "true")

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return {"email": "owner@example.com", "email_verified": True, "sub": "sub-rot-1"}

    def cimd_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_CLAUDE_CODE_CIMD_DOC, headers={"Content-Type": "application/json"})

    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub_verify,
        cimd_resolver=lambda host: ["93.184.216.34"],
        cimd_transport=httpx.MockTransport(cimd_handler),
    )

    secret_tokens: list[str] = []
    secret_jtis: list[str] = []
    full_families: list[str] = []

    with caplog.at_level(logging.DEBUG, logger="advocu"):
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            pub_reg = http.post(
                "/register",
                json={
                    "client_name": "Public DCR",
                    "redirect_uris": ["http://127.0.0.1:41234/cb"],
                    "token_endpoint_auth_method": "none",
                },
            )
            assert pub_reg.status_code == 201
            pub_dcr_id = pub_reg.json()["client_id"]

            for client_id, redirect_uri in (
                (pub_dcr_id, "http://127.0.0.1:41234/cb"),
                (_CLAUDE_CODE_CIMD_URL, "http://localhost:3118/callback"),
            ):
                verifier, challenge = _pkce_pair()
                code = _complete_google_login(
                    http,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    challenge=challenge,
                )
                tok1 = http.post(
                    "/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "client_id": client_id,
                        "code_verifier": verifier,
                    },
                )
                assert tok1.status_code == 200, tok1.text
                rt1 = tok1.json()["refresh_token"]
                c1 = jwt.decode(rt1, _TEST_SIGNING_KEY, algorithms=["HS256"])
                assert "fam" in c1 and isinstance(c1["fam"], str)
                assert "jti" in c1 and isinstance(c1["jti"], str)
                full_families.append(c1["fam"])
                secret_tokens.append(rt1)
                secret_jtis.append(c1["jti"])

                # Refresh #1 rotates to a new jti in the same family
                tok2 = http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": client_id},
                )
                assert tok2.status_code == 200, tok2.text
                rt2 = tok2.json()["refresh_token"]
                c2 = jwt.decode(rt2, _TEST_SIGNING_KEY, algorithms=["HS256"])
                assert c2["fam"] == c1["fam"]
                assert c2["jti"] != c1["jti"]
                secret_tokens.append(rt2)
                secret_jtis.append(c2["jti"])

                # Refresh #2 succeeds with the newly rotated token
                tok3 = http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt2, "client_id": client_id},
                )
                assert tok3.status_code == 200, tok3.text
                rt3 = tok3.json()["refresh_token"]
                c3 = jwt.decode(rt3, _TEST_SIGNING_KEY, algorithms=["HS256"])
                assert c3["fam"] == c1["fam"]
                assert c3["jti"] not in (c1["jti"], c2["jti"])
                secret_tokens.append(rt3)
                secret_jtis.append(c3["jti"])

                # Replaying stale rt1 (two rotations old) triggers reuse detection and revokes the whole family
                replay = http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": client_id},
                )
                assert replay.status_code == 400
                assert replay.json()["error"] == "invalid_grant"

                # Even the latest valid rt3 is now rejected because the family is revoked
                after_revoke = http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt3, "client_id": client_id},
                )
                assert after_revoke.status_code == 400
                assert after_revoke.json()["error"] == "invalid_grant"

            # Legacy public-client refresh token without 'fam' fails closed
            now = int(_time.time())
            legacy_public_rt = jwt.encode(
                {
                    "iss": _TEST_BASE_URL,
                    "typ": "advocu_refresh",
                    "iat": now,
                    "exp": now + 3600,
                    "jti": "legacy-jti-without-fam",
                    "auth_time": now,
                    "client_id": pub_dcr_id,
                    "sub": "owner@example.com",
                    "scopes": [],
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
                _TEST_SIGNING_KEY,
                algorithm="HS256",
            )
            no_fam = http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": legacy_public_rt, "client_id": pub_dcr_id},
            )
            assert no_fam.status_code == 400
            assert no_fam.json()["error"] == "invalid_grant"

            # Unknown family ID fails closed
            unknown_fam_rt = jwt.encode(
                {
                    "iss": _TEST_BASE_URL,
                    "typ": "advocu_refresh",
                    "iat": now,
                    "exp": now + 3600,
                    "jti": "some-jti-value-1234",
                    "fam": "unknown_family_id_1234567890",
                    "auth_time": now,
                    "client_id": pub_dcr_id,
                    "sub": "owner@example.com",
                    "scopes": [],
                    "resource": f"{_TEST_BASE_URL}/mcp",
                },
                _TEST_SIGNING_KEY,
                algorithm="HS256",
            )
            unknown_resp = http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": unknown_fam_rt, "client_id": pub_dcr_id},
            )
            assert unknown_resp.status_code == 400
            assert unknown_resp.json()["error"] == "invalid_grant"

    logs = caplog.text
    assert "Refresh token reuse detected" in logs
    for forbidden in (*secret_tokens, *secret_jtis, *full_families, "owner@example.com"):
        assert forbidden not in logs


def test_streamable_http_public_client_concurrent_refresh_grace_window(monkeypatch, tmp_path):
    """#42: Concurrent refreshes within the 60s grace window share current_jti; stale retries after it revoke."""
    import time as _time

    import jwt
    from starlette.testclient import TestClient

    from advocu.mcp_auth import REFRESH_REUSE_GRACE_SECONDS
    from advocu.mcp_auth import InMemoryRefreshTokenStore

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return {"email": "owner@example.com", "email_verified": True, "sub": "sub-grace"}

    now = [float(int(_time.time()))]
    store = InMemoryRefreshTokenStore(clock=lambda: now[0])
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub_verify,
        refresh_store=store,
    )

    redirect_uri = "http://127.0.0.1:41235/cb"
    verifier, challenge = _pkce_pair()

    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        reg = http.post(
            "/register",
            json={
                "client_name": "Concurrent Public",
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "none",
            },
        ).json()
        client_id = reg["client_id"]
        code = _complete_google_login(http, client_id=client_id, redirect_uri=redirect_uri, challenge=challenge)
        tok1 = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        ).json()
        rt1 = tok1["refresh_token"]

    async def run_concurrent() -> tuple[
        list[httpx.Response], httpx.Response, httpx.Response, httpx.Response, httpx.Response
    ]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=_TEST_BASE_URL,
        ) as async_http:
            r1, r2 = await asyncio.gather(
                async_http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": client_id},
                ),
                async_http.post(
                    "/token",
                    data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": client_id},
                ),
            )
            responses = [r1, r2]
            rt_a = r1.json()["refresh_token"]
            rt_b = r2.json()["refresh_token"]

            # Both racers' tokens work afterward: first advances current_jti, second succeeds within grace window
            next_a = await async_http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": rt_a, "client_id": client_id},
            )
            next_b = await async_http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": rt_b, "client_id": client_id},
            )
            rt_c = next_a.json()["refresh_token"]

            # Presenting previous_jti (rt_a) after the 60s grace window revokes the whole family
            now[0] += REFRESH_REUSE_GRACE_SECONDS + 1
            after_window = await async_http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": rt_a, "client_id": client_id},
            )
            revoked_current = await async_http.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": rt_c, "client_id": client_id},
            )
            return responses, next_a, next_b, after_window, revoked_current

    responses, next_a, next_b, after_window, revoked_current = asyncio.run(run_concurrent())
    assert [r.status_code for r in responses] == [200, 200]
    jti_a = jwt.decode(responses[0].json()["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])["jti"]
    jti_b = jwt.decode(responses[1].json()["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])["jti"]
    assert jti_a == jti_b

    assert next_a.status_code == 200
    assert next_b.status_code == 200
    jti_next_a = jwt.decode(next_a.json()["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])["jti"]
    jti_next_b = jwt.decode(next_b.json()["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])["jti"]
    assert jti_next_a == jti_next_b
    assert jti_next_a != jti_a

    assert after_window.status_code == 400
    assert after_window.json()["error"] == "invalid_grant"
    assert revoked_current.status_code == 400
    assert revoked_current.json()["error"] == "invalid_grant"


def test_streamable_http_confidential_dcr_client_stays_stateless(monkeypatch, tmp_path):
    """#42: Confidential DCR clients remain stateless and never touch the RefreshTokenStore."""
    import jwt
    from starlette.testclient import TestClient

    from advocu.mcp_auth import RefreshRotateResult

    _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")

    class SpyStore:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def create_family(self, **kwargs: Any) -> None:
            self.calls.append("create")

        async def rotate_family(self, **kwargs: Any) -> RefreshRotateResult:
            self.calls.append("rotate")
            return RefreshRotateResult("ok", active_jti="unused")

        async def revoke_family(self, **kwargs: Any) -> None:
            self.calls.append("revoke")

    spy = SpyStore()

    def stub_verify(raw_id_token: str, audience: str) -> dict:
        return {"email": "owner@example.com", "email_verified": True, "sub": "sub-conf"}

    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub_verify,
        refresh_store=spy,
    )

    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier, challenge = _pkce_pair()

    with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
        reg = http.post(
            "/register",
            json={
                "client_name": "Confidential DCR",
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "client_secret_post",
            },
        ).json()
        client_id = reg["client_id"]
        client_secret = reg["client_secret"]

        code = _complete_google_login(http, client_id=client_id, redirect_uri=redirect_uri, challenge=challenge)
        tok1 = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
        ).json()
        rt1 = tok1["refresh_token"]
        claims1 = jwt.decode(rt1, _TEST_SIGNING_KEY, algorithms=["HS256"])
        assert "fam" not in claims1

        # Refreshing twice with rt1 stays stateless
        for _ in range(2):
            ref = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": rt1,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert ref.status_code == 200
            assert "fam" not in jwt.decode(ref.json()["refresh_token"], _TEST_SIGNING_KEY, algorithms=["HS256"])

    assert spy.calls == []


def test_firestore_refresh_token_store_rest_protocol_contention_and_errors(monkeypatch, tmp_path, caplog):
    """#42: FirestoreRefreshTokenStore uses atomic REST transactions, retries 409 contention, and fails closed."""
    import logging

    from starlette.testclient import TestClient

    from advocu.mcp_auth import REFRESH_REUSE_GRACE_SECONDS
    from advocu.mcp_auth import FirestoreRefreshTokenStore
    from advocu.mcp_auth import RefreshRotateResult
    from advocu.mcp_auth import RefreshTokenStoreError

    fake_adc_token = "ya29.fake-gcp-adc-bearer-secret-999"
    now = [1_800_000_000.0]

    docs: dict[str, tuple[int, dict[str, Any]]] = {}
    tx_counter = 0
    tx_snapshots: dict[str, dict[str, int]] = {}
    rollbacks: list[str] = []
    aborted_commits = 0
    race_reads = 0
    both_read_event: asyncio.Event | None = None
    force_error_status: list[int] = []
    expected_auth_header = f"Bearer {fake_adc_token}"

    async def firestore_handler(request: httpx.Request) -> httpx.Response:
        nonlocal tx_counter, aborted_commits, race_reads
        assert request.headers.get("authorization") == expected_auth_header
        if force_error_status:
            return httpx.Response(force_error_status.pop(0), json={"error": {"message": "SENSITIVE_UPSTREAM_BODY"}})

        path = request.url.path
        if request.method == "POST" and path.endswith(":beginTransaction"):
            tx_counter += 1
            tx_id = f"tx-{tx_counter}"
            tx_snapshots[tx_id] = {name: ver for name, (ver, _) in docs.items()}
            return httpx.Response(200, json={"transaction": tx_id})

        if request.method == "POST" and path.endswith(":rollback"):
            body = json.loads(request.content.decode("utf-8"))
            rollbacks.append(body["transaction"])
            tx_snapshots.pop(body["transaction"], None)
            return httpx.Response(200, json={})

        if request.method == "GET":
            doc_name = path.removeprefix("/v1/")
            tx_id = request.url.params.get("transaction")
            assert tx_id in tx_snapshots
            if doc_name not in docs:
                return httpx.Response(404, json={"error": {"code": 404}})
            ver, fields = docs[doc_name]
            tx_snapshots[tx_id][doc_name] = ver
            if both_read_event is not None and doc_name.endswith("/family_race_33333333") and race_reads < 2:
                race_reads += 1
                if race_reads == 2:
                    both_read_event.set()
                await both_read_event.wait()
            return httpx.Response(200, json={"name": doc_name, "fields": fields})

        if request.method == "POST" and path.endswith(":commit"):
            body = json.loads(request.content.decode("utf-8"))
            tx_id = body.get("transaction")
            writes = body["writes"]
            for write in writes:
                update = write["update"]
                name = update["name"]
                precond = write.get("currentDocument", {})
                if precond.get("exists") is False and name in docs:
                    return httpx.Response(409, json={"error": {"status": "ALREADY_EXISTS"}})
                if precond.get("exists") is True and name not in docs:
                    return httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})
                if tx_id is not None:
                    snap_ver = tx_snapshots.get(tx_id, {}).get(name)
                    cur_ver = docs[name][0] if name in docs else None
                    if snap_ver != cur_ver:
                        tx_snapshots.pop(tx_id, None)
                        aborted_commits += 1
                        return httpx.Response(409, json={"error": {"status": "ABORTED"}})
                next_ver = (docs[name][0] + 1) if name in docs else 1
                docs[name] = (next_ver, update["fields"])
            if tx_id is not None:
                tx_snapshots.pop(tx_id, None)
            return httpx.Response(200, json={"writeResults": [{}]})

        if request.method == "PATCH":
            doc_name = path.removeprefix("/v1/")
            if doc_name not in docs:
                return httpx.Response(404, json={"error": {"code": 404}})
            ver, fields = docs[doc_name]
            body = json.loads(request.content.decode("utf-8"))
            merged = {**fields, **body["fields"]}
            docs[doc_name] = (ver + 1, merged)
            return httpx.Response(200, json={"name": doc_name, "fields": merged})

        raise AssertionError(f"Unexpected Firestore request: {request.method} {request.url}")

    store = FirestoreRefreshTokenStore(
        project_id="my-gcp-project",
        database="(default)",
        collection="advocu_refresh_families",
        token_provider=lambda: fake_adc_token,
        transport=httpx.MockTransport(firestore_handler),
        clock=lambda: now[0],
    )

    fam_1 = "family_firestore_11111111"
    exp_1 = int(now[0]) + 3600
    exp_2 = int(now[0]) + 7200

    # Create + normal rotate + expireAt timestamp
    asyncio.run(store.create_family(family_id=fam_1, client_id="https://c.example/m", jti="jti-1", expires_at=exp_1))
    doc_key = f"projects/my-gcp-project/databases/(default)/documents/advocu_refresh_families/{fam_1}"
    assert doc_key in docs
    assert docs[doc_key][1]["expireAt"]["timestampValue"].endswith("Z")
    assert docs[doc_key][1]["expires_at"]["integerValue"] == str(exp_1)

    res_rot = asyncio.run(
        store.rotate_family(
            family_id=fam_1,
            client_id="https://c.example/m",
            presented_jti="jti-1",
            new_jti="jti-2",
            expires_at=exp_2,
        )
    )
    assert res_rot == RefreshRotateResult("ok", active_jti="jti-2")
    assert docs[doc_key][1]["current_jti"]["stringValue"] == "jti-2"
    assert docs[doc_key][1]["previous_jti"]["stringValue"] == "jti-1"
    assert docs[doc_key][1]["rotated_at"]["integerValue"] == str(int(now[0]))
    assert docs[doc_key][1]["revoked"]["booleanValue"] is False

    # Replaying previous_jti within the 60s grace window succeeds without rotating again
    now[0] += REFRESH_REUSE_GRACE_SECONDS
    res_grace = asyncio.run(
        store.rotate_family(
            family_id=fam_1,
            client_id="https://c.example/m",
            presented_jti="jti-1",
            new_jti="jti-should-not-replace",
            expires_at=exp_2,
        )
    )
    assert res_grace == RefreshRotateResult("ok", active_jti="jti-2")
    assert docs[doc_key][1]["current_jti"]["stringValue"] == "jti-2"
    assert docs[doc_key][1]["revoked"]["booleanValue"] is False

    # Replaying previous_jti after the grace window revokes the entire family
    now[0] += 1
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_1,
            client_id="https://c.example/m",
            presented_jti="jti-1",
            new_jti="jti-3",
            expires_at=exp_2,
        )
    ) == RefreshRotateResult("reused")
    assert docs[doc_key][1]["revoked"]["booleanValue"] is True
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_1,
            client_id="https://c.example/m",
            presented_jti="jti-2",
            new_jti="jti-4",
            expires_at=exp_2,
        )
    ) == RefreshRotateResult("reused")

    # Token two rotations old revokes immediately even within the 60s grace window
    fam_two = "family_two_old_77777777"
    asyncio.run(
        store.create_family(
            family_id=fam_two,
            client_id="https://c.example/m",
            jti="jti-old-1",
            expires_at=int(now[0]) + 3600,
        )
    )
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_two,
            client_id="https://c.example/m",
            presented_jti="jti-old-1",
            new_jti="jti-old-2",
            expires_at=int(now[0]) + 7200,
        )
    ) == RefreshRotateResult("ok", active_jti="jti-old-2")
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_two,
            client_id="https://c.example/m",
            presented_jti="jti-old-2",
            new_jti="jti-old-3",
            expires_at=int(now[0]) + 7200,
        )
    ) == RefreshRotateResult("ok", active_jti="jti-old-3")
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_two,
            client_id="https://c.example/m",
            presented_jti="jti-old-1",
            new_jti="jti-old-4",
            expires_at=int(now[0]) + 7200,
        )
    ) == RefreshRotateResult("reused")
    two_doc_key = f"projects/my-gcp-project/databases/(default)/documents/advocu_refresh_families/{fam_two}"
    assert docs[two_doc_key][1]["revoked"]["booleanValue"] is True

    # Unknown family returns "unknown" and rolls back transaction
    rollbacks.clear()
    assert asyncio.run(
        store.rotate_family(
            family_id="family_missing_99999999",
            client_id="https://c.example/m",
            presented_jti="jti-x",
            new_jti="jti-y",
            expires_at=exp_2,
        )
    ) == RefreshRotateResult("unknown")
    assert len(rollbacks) == 1

    # Expired family returns "unknown"
    fam_exp = "family_expired_22222222"
    asyncio.run(
        store.create_family(
            family_id=fam_exp,
            client_id="https://c.example/m",
            jti="jti-exp-1",
            expires_at=int(now[0]) + 10,
        )
    )
    now[0] += 11
    assert asyncio.run(
        store.rotate_family(
            family_id=fam_exp,
            client_id="https://c.example/m",
            presented_jti="jti-exp-1",
            new_jti="jti-exp-2",
            expires_at=int(now[0]) + 3600,
        )
    ) == RefreshRotateResult("unknown")

    # Concurrent 409 ABORTED contention: winner rotates, retried loser hits 60s grace window with same current_jti
    fam_race = "family_race_33333333"
    asyncio.run(
        store.create_family(
            family_id=fam_race,
            client_id="https://c.example/m",
            jti="jti-race-1",
            expires_at=int(now[0]) + 3600,
        )
    )

    async def run_firestore_race() -> list[RefreshRotateResult]:
        nonlocal both_read_event
        both_read_event = asyncio.Event()
        try:
            r1, r2 = await asyncio.gather(
                store.rotate_family(
                    family_id=fam_race,
                    client_id="https://c.example/m",
                    presented_jti="jti-race-1",
                    new_jti="jti-race-win-a",
                    expires_at=int(now[0]) + 7200,
                ),
                store.rotate_family(
                    family_id=fam_race,
                    client_id="https://c.example/m",
                    presented_jti="jti-race-1",
                    new_jti="jti-race-win-b",
                    expires_at=int(now[0]) + 7200,
                ),
            )
            return [r1, r2]
        finally:
            both_read_event = None

    race_results = asyncio.run(run_firestore_race())
    assert [r.outcome for r in race_results] == ["ok", "ok"]
    assert race_results[0].active_jti == race_results[1].active_jti
    assert race_results[0].active_jti in ("jti-race-win-a", "jti-race-win-b")
    assert aborted_commits >= 1
    race_doc_key = f"projects/my-gcp-project/databases/(default)/documents/advocu_refresh_families/{fam_race}"
    assert docs[race_doc_key][1]["revoked"]["booleanValue"] is False

    # revoke_family patches existing doc and tolerates 404
    fam_rev = "family_revoke_44444444"
    asyncio.run(
        store.create_family(
            family_id=fam_rev,
            client_id="https://c.example/m",
            jti="jti-rev-1",
            expires_at=int(now[0]) + 3600,
        )
    )
    asyncio.run(store.revoke_family(family_id=fam_rev))
    rev_doc_key = f"projects/my-gcp-project/databases/(default)/documents/advocu_refresh_families/{fam_rev}"
    assert docs[rev_doc_key][1]["revoked"]["booleanValue"] is True
    asyncio.run(store.revoke_family(family_id="family_nonexistent_555"))

    # Upstream 500 raises RefreshTokenStoreError and returns HTTP 503 on /token without leaking secrets
    with caplog.at_level(logging.DEBUG, logger="advocu"):
        force_error_status.append(500)
        with pytest.raises(RefreshTokenStoreError):
            asyncio.run(
                store.create_family(
                    family_id="family_fail_66666666",
                    client_id="https://c.example/m",
                    jti="jti-fail",
                    expires_at=int(now[0]) + 3600,
                )
            )

        _set_google_env(monkeypatch, tmp_path, allowed_emails="owner@example.com")
        app = mcp_server.create_http_app(
            host="0.0.0.0",
            auth="google",
            verify_google_id_token=lambda tok, aud: {"email": "owner@example.com", "email_verified": True, "sub": "s1"},
            refresh_store=store,
        )
        redirect_uri = "http://127.0.0.1:41236/cb"
        verifier, challenge = _pkce_pair()
        with TestClient(app, base_url=_TEST_BASE_URL, follow_redirects=False) as http:
            reg = http.post(
                "/register",
                json={
                    "client_name": "FS Fail",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "none",
                },
            ).json()
            code = _complete_google_login(
                http,
                client_id=reg["client_id"],
                redirect_uri=redirect_uri,
                challenge=challenge,
            )
            force_error_status.append(500)
            outage = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg["client_id"],
                    "code_verifier": verifier,
                },
            )
            assert outage.status_code == 503
            assert outage.json()["error"] == "temporarily_unavailable"

    assert fake_adc_token not in caplog.text
    assert "SENSITIVE_UPSTREAM_BODY" not in caplog.text


def test_refresh_store_config_validation_and_memory_bounds(monkeypatch, tmp_path, caplog):
    """#42: Startup config validates refresh store settings, warns on Cloud Run memory store, and bounds memory."""
    import logging

    from advocu.mcp_auth import FirestoreRefreshTokenStore
    from advocu.mcp_auth import GoogleAuthConfig
    from advocu.mcp_auth import GoogleOAuthProvider
    from advocu.mcp_auth import InMemoryRefreshTokenStore
    from advocu.mcp_auth import RefreshRotateResult

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_REFRESH_STORE", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_FIRESTORE_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_FIRESTORE_DATABASE", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_FIRESTORE_COLLECTION", raising=False)

    with caplog.at_level(logging.WARNING, logger="advocu"):
        default_cfg = GoogleAuthConfig.from_env()
        assert default_cfg.refresh_store_backend == "memory"
        assert isinstance(GoogleOAuthProvider(default_cfg)._refresh_store, InMemoryRefreshTokenStore)
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" not in caplog.text

        # On Cloud Run (K_SERVICE set), in-memory store logs one startup warning pointing to Firestore
        monkeypatch.setenv("K_SERVICE", "advocu-mcp")
        GoogleOAuthProvider(default_cfg)
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" in caplog.text

        caplog.clear()
        monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "firestore")
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fallback-project-123")
        fs_cfg = GoogleAuthConfig.from_env()
        assert isinstance(GoogleOAuthProvider(fs_cfg)._refresh_store, FirestoreRefreshTokenStore)
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" not in caplog.text

    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)

    monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "redis")
    with pytest.raises(ValueError, match="ADVOCU_MCP_REFRESH_STORE"):
        GoogleAuthConfig.from_env()

    # Firestore requires project ID (from ADVOCU_MCP_FIRESTORE_PROJECT or GOOGLE_CLOUD_PROJECT)
    monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "firestore")
    with pytest.raises(ValueError, match="ADVOCU_MCP_FIRESTORE_PROJECT"):
        GoogleAuthConfig.from_env()

    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fallback-project-123")
    fs_cfg = GoogleAuthConfig.from_env()
    assert fs_cfg.refresh_store_backend == "firestore"
    assert fs_cfg.firestore_project == "fallback-project-123"
    assert fs_cfg.firestore_database == "(default)"
    assert fs_cfg.firestore_collection == "advocu_refresh_families"
    assert isinstance(GoogleOAuthProvider(fs_cfg)._refresh_store, FirestoreRefreshTokenStore)

    # Path-injection or invalid Firestore identifiers fail fast
    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_COLLECTION", "bad/collection")
    with pytest.raises(ValueError, match="ADVOCU_MCP_FIRESTORE_COLLECTION"):
        GoogleAuthConfig.from_env()
    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_COLLECTION", "advocu_refresh_families")

    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_DATABASE", "../other")
    with pytest.raises(ValueError, match="ADVOCU_MCP_FIRESTORE_DATABASE"):
        GoogleAuthConfig.from_env()
    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_DATABASE", "(default)")

    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_PROJECT", "bad/project")
    with pytest.raises(ValueError, match="ADVOCU_MCP_FIRESTORE_PROJECT"):
        GoogleAuthConfig.from_env()

    # InMemoryRefreshTokenStore bounds capacity and expires old entries
    now = [1000.0]
    mem = InMemoryRefreshTokenStore(max_entries=2, clock=lambda: now[0])
    asyncio.run(mem.create_family(family_id="fam_bound_1111", client_id="c1", jti="j1", expires_at=1050))
    asyncio.run(mem.create_family(family_id="fam_bound_2222", client_id="c1", jti="j2", expires_at=1100))
    asyncio.run(mem.create_family(family_id="fam_bound_3333", client_id="c1", jti="j3", expires_at=1100))
    # fam_bound_1111 evicted due to max_entries=2
    assert asyncio.run(
        mem.rotate_family(
            family_id="fam_bound_1111",
            client_id="c1",
            presented_jti="j1",
            new_jti="j1b",
            expires_at=1200,
        )
    ) == RefreshRotateResult("unknown")
    # Client mismatch revokes family
    assert asyncio.run(
        mem.rotate_family(
            family_id="fam_bound_2222",
            client_id="wrong-client",
            presented_jti="j2",
            new_jti="j2b",
            expires_at=1200,
        )
    ) == RefreshRotateResult("reused")
    assert asyncio.run(
        mem.rotate_family(
            family_id="fam_bound_2222",
            client_id="c1",
            presented_jti="j2",
            new_jti="j2c",
            expires_at=1200,
        )
    ) == RefreshRotateResult("reused")
    # Expiry removes entry
    now[0] = 1101.0
    assert asyncio.run(
        mem.rotate_family(
            family_id="fam_bound_3333",
            client_id="c1",
            presented_jti="j3",
            new_jti="j3b",
            expires_at=1200,
        )
    ) == RefreshRotateResult("unknown")
