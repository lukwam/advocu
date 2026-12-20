"""MCP server tests through an in-process MCP client with mocked Advocu calls."""

import asyncio
import json
import warnings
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


def test_streamable_http_health_and_byo_bearer_auth(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    from advocu import __version__
    from advocu.cli.config import Config

    # Save a local config.ini token to prove HTTP BYO bearer mode NEVER falls back to config.ini
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = Config()
    cfg.set("default", "token", "saved-local-profile-secret")
    monkeypatch.delenv("ADVOCU_TOKEN", raising=False)
    monkeypatch.delenv("ADVOCU_COMMUNITY", raising=False)

    app = mcp_server.create_http_app(host="127.0.0.1", auth_mode="auto", stateless_http=True)
    assert app.auth_mode == "bearer"

    mcp_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Host": "127.0.0.1:8080",
    }

    with TestClient(app, base_url="http://127.0.0.1:8080") as http:
        # 1. GET /health and HEAD /health are unauthenticated and never echo headers
        health = http.get("/health", headers={"Authorization": "Bearer should-not-echo"})
        assert health.status_code == 200
        assert health.json() == {"ok": True, "name": "advocu", "version": __version__}
        assert "should-not-echo" not in health.text

        health_head = http.head("/health")
        assert health_head.status_code == 200
        assert health_head.content == b""

        # 2. Missing or malformed Bearer token is rejected with 401 (no config.ini fallback)
        no_auth = http.post("/mcp", headers=mcp_headers, json=_mcp_tool_call_body("account_status"))
        assert no_auth.status_code == 401
        assert no_auth.headers.get("www-authenticate") == "Bearer"
        assert "Authorization: Bearer" in no_auth.json()["error"]

        bad_scheme = http.post(
            "/mcp",
            headers={**mcp_headers, "Authorization": "Basic abc123"},
            json=_mcp_tool_call_body("account_status"),
        )
        assert bad_scheme.status_code == 401

        bad_whitespace = http.post(
            "/mcp",
            headers={**mcp_headers, "Authorization": "Bearer token with spaces"},
            json=_mcp_tool_call_body("account_status"),
        )
        assert bad_whitespace.status_code == 401

        # 3. Invalid X-Advocu-Community header is rejected with 400
        bad_comm = http.post(
            "/mcp",
            headers={**mcp_headers, "Authorization": "Bearer req-tok-1", "X-Advocu-Community": "../admin"},
            json=_mcp_tool_call_body("account_status"),
        )
        assert bad_comm.status_code == 400
        assert "Invalid community slug" in bad_comm.json()["error"]

        # 4. Valid per-request Bearer token + X-Advocu-Community override forwards strictly to Advocu
        with respx.mock:
            docker_route = respx.get("https://api.advocu.com/personal-api/v1/dockercaptains/activities").mock(
                return_value=httpx.Response(200, json={"content": []})
            )
            gde_route = respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                return_value=httpx.Response(200, json={"content": []})
            )

            res1 = http.post(
                "/mcp",
                headers={
                    **mcp_headers,
                    "Authorization": "Bearer per-request-secret-1",
                    "X-Advocu-Community": "dockercaptains",
                },
                json=_mcp_tool_call_body("account_status", {"verify": True}, req_id=1),
            )
            assert res1.status_code == 200, res1.text
            assert "per-request-secret-1" not in res1.text
            assert "saved-local-profile-secret" not in res1.text
            payload1 = _parse_mcp_http_payload(res1)
            structured1 = payload1["result"]["structuredContent"]
            assert structured1["authenticated"] is True
            assert structured1["token_source"] == "Authorization header"
            assert structured1["community"] == "dockercaptains"
            assert structured1["community_source"] == "X-Advocu-Community header"
            assert docker_route.call_count == 1
            assert docker_route.calls[0].request.headers["authorization"] == "Bearer per-request-secret-1"

            # Second independent stateless request with a different token & default community
            res2 = http.post(
                "/mcp",
                headers={**mcp_headers, "Authorization": "Bearer per-request-secret-2"},
                json=_mcp_tool_call_body("account_status", {"verify": True}, req_id=2),
            )
            assert res2.status_code == 200, res2.text
            assert "per-request-secret-2" not in res2.text
            structured2 = _parse_mcp_http_payload(res2)["result"]["structuredContent"]
            assert structured2["authenticated"] is True
            assert structured2["community"] == "gde"
            assert gde_route.call_count == 1
            assert gde_route.calls[0].request.headers["authorization"] == "Bearer per-request-secret-2"

            # Per-request token is scrubbed from tool errors
            respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                return_value=httpx.Response(404, json={"message": "Missing per-request-secret-3"})
            )
            res3 = http.post(
                "/mcp",
                headers={**mcp_headers, "Authorization": "Bearer per-request-secret-3"},
                json=_mcp_tool_call_body("get_activity", {"activity_id": "missing-id"}, req_id=3),
            )
            assert res3.status_code == 200
            assert "per-request-secret-3" not in res3.text


def test_streamable_http_env_mode_ignores_incoming_authorization(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "server-secret-token")
    monkeypatch.setenv("ADVOCU_COMMUNITY", "gde")

    app = mcp_server.create_http_app(host="127.0.0.1", auth_mode="auto", stateless_http=True)
    assert app.auth_mode == "env"

    with TestClient(app, base_url="http://127.0.0.1:8080") as http:
        with respx.mock:
            route = respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                return_value=httpx.Response(200, json={"content": []})
            )
            # Simulate Cloud Run IAM proxy sending a Google ID token in Authorization
            res = http.post(
                "/mcp",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Host": "127.0.0.1:8080",
                    "Authorization": "Bearer google-cloud-run-id-token",
                    "X-Advocu-Community": "should-be-ignored",
                },
                json=_mcp_tool_call_body("account_status", {"verify": True}),
            )
            assert res.status_code == 200, res.text
            assert "server-secret-token" not in res.text
            assert "google-cloud-run-id-token" not in res.text
            structured = _parse_mcp_http_payload(res)["result"]["structuredContent"]
            assert structured["authenticated"] is True
            assert structured["token_source"] == "ADVOCU_TOKEN"
            assert structured["community"] == "gde"
            assert route.call_count == 1
            assert route.calls[0].request.headers["authorization"] == "Bearer server-secret-token"

    monkeypatch.delenv("ADVOCU_TOKEN", raising=False)
    with pytest.raises(ValueError, match="ADVOCU_TOKEN must be set"):
        mcp_server.create_http_app(auth_mode="env")


def test_streamable_http_allowed_hosts_and_cli_args(monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.delenv("ADVOCU_TOKEN", raising=False)

    # Wildcard *.run.app + port-wildcard custom domain
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth_mode="bearer",
        allowed_hosts=["*.run.app, advocu.example.com:*"],
    )
    with TestClient(app, base_url="http://testserver") as http:
        # Health check works even with internal probe Host header
        assert http.get("/health", headers={"Host": "10.0.0.5:8080"}).status_code == 200

        # Non-matching hosts rejected with 421 before auth
        for bad_host in ("evil.com", "run.app", "evil-run.app", ".run.app"):
            r = http.post(
                "/mcp",
                headers={
                    "Host": bad_host,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body("account_status"),
            )
            assert r.status_code == 421, bad_host

        # Matching hosts pass host check (and reach bearer auth -> 401 when unauthenticated)
        for good_host in ("advocu-123.us-central1.run.app", "advocu.example.com:8443"):
            r = http.post(
                "/mcp",
                headers={
                    "Host": good_host,
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body("account_status"),
            )
            assert r.status_code == 401, good_host

    # CLI main() dispatches stdio by default and uvicorn for streamable-http
    ran: list[tuple] = []
    monkeypatch.setattr(mcp_server.server, "run", lambda transport: ran.append(("stdio", transport)))
    mcp_server.main([])
    assert ran == [("stdio", "stdio")]

    monkeypatch.setenv("PORT", "9091")
    fake_uvicorn = mock.MagicMock()
    with mock.patch.dict("sys.modules", {"uvicorn": fake_uvicorn}):
        mcp_server.main(
            [
                "--transport",
                "streamable-http",
                "--host",
                "0.0.0.0",
                "--auth-mode",
                "bearer",
                "--allowed-hosts",
                "*.run.app",
            ]
        )
    fake_uvicorn.run.assert_called_once()
    _, kwargs = fake_uvicorn.run.call_args
    assert kwargs == {"host": "0.0.0.0", "port": 9091, "access_log": False}
