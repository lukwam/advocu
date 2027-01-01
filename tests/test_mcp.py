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
    sample_payloads = [
        sample_activity_payload("content-creation", "a1"),
        sample_activity_payload("public-speaking", "a2"),
    ]
    sample_items = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
    ]
    fake.activities.return_value = sample_items
    fake.activities_page.return_value = ActivityPage(content=sample_items, page=0, size=100)
    fake.activity.return_value = sample_activity("content-creation", "a1")
    local_transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"content": sample_payloads}))
    real_local = AsyncAdvocuClient(
        token="secret-mcp-token",
        http_client=httpx.AsyncClient(transport=local_transport),
        rate_limit=None,
    )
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
        "prepare_batch_drafts",
        "create_activity_draft",
        "update_activity",
        "app_submit_draft",
        "app_apply_update",
    }
    for name, t in tools.items():
        assert t.description and len(t.description) > 40, name
    assert tools["list_activities"].annotations.read_only_hint is True
    assert tools["list_activities"].meta is None
    assert tools["activity_stats"].annotations.read_only_hint is True
    assert tools["activity_stats"].meta == {
        "ui": {"resourceUri": "ui://advocu/dashboard.html"},
        "com.google.antigravity/ui": {
            "entrypoints": [
                {"type": "aux_pane", "title": "Advocu Explorer"},
                {"type": "global", "title": "Advocu"},
            ]
        },
    }
    assert tools["find_duplicate_activities"].annotations.read_only_hint is True
    assert tools["prepare_batch_drafts"].annotations.read_only_hint is True
    assert tools["prepare_batch_drafts"].meta == {"ui": {"resourceUri": "ui://advocu/batch-triage.html"}}
    assert tools["create_activity_draft"].annotations.read_only_hint is False
    assert tools["create_activity_draft"].annotations.destructive_hint is False
    assert tools["create_activity_draft"].annotations.idempotent_hint is False
    assert tools["create_activity_draft"].meta == {"ui": {"resourceUri": "ui://advocu/draft-editor.html"}}
    assert tools["update_activity"].annotations.read_only_hint is False
    assert tools["update_activity"].annotations.destructive_hint is True
    assert tools["update_activity"].annotations.idempotent_hint is True
    assert tools["update_activity"].meta == {"ui": {"resourceUri": "ui://advocu/draft-editor.html"}}
    assert tools["app_submit_draft"].annotations.read_only_hint is False
    assert tools["app_submit_draft"].annotations.destructive_hint is False
    assert tools["app_submit_draft"].meta == {"ui": {"visibility": ["app"]}}
    assert tools["app_apply_update"].annotations.read_only_hint is False
    assert tools["app_apply_update"].annotations.destructive_hint is True
    assert tools["app_apply_update"].meta == {"ui": {"visibility": ["app"]}}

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
        "ui://advocu/draft-editor.html",
        "ui://advocu/dashboard.html",
        "ui://advocu/batch-triage.html",
    }
    res_by_uri = {str(r.uri): r for r in resources.resources}
    for ui_uri in (
        "ui://advocu/draft-editor.html",
        "ui://advocu/dashboard.html",
        "ui://advocu/batch-triage.html",
    ):
        ui_res = res_by_uri[ui_uri]
        assert ui_res.mime_type == "text/html;profile=mcp-app"
        assert ui_res.meta == {"ui": {"prefersBorder": True}}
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
    assert "prepare_batch_drafts" in batch_text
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

    # Read-only activities are refused even when an explicit writable activity_type is passed without rich text
    patch_gh = respx.patch(f"{base}/activities/gh-1").mock(return_value=httpx.Response(200, json=gh))
    ro_err = error(call("update_activity", {"activity_id": "gh-1", "data": {"title": "No"}}))
    assert "read-only" in ro_err
    ro_explicit_err = error(
        call(
            "update_activity",
            {"activity_id": "gh-1", "activity_type": "content-creation", "data": {"metrics": {"readers": 1}}},
        )
    )
    assert "read-only" in ro_explicit_err
    assert patch_gh.call_count == 0


@respx.mock
def test_create_activity_draft_ambiguous_errors_warn_against_retry(monkeypatch, tmp_path):
    base = "https://api.advocu.com/personal-api/v1/gde"
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "secret-retry-tok")
    monkeypatch.delenv("ADVOCU_COMMUNITY", raising=False)
    monkeypatch.setattr(
        mcp_server,
        "client",
        lambda: AsyncAdvocuClient(token="secret-retry-tok", retries=0, rate_limit=None),
    )

    payload = {"activity_type": "content-creation", "data": {"title": "Ambiguous Write"}}

    # 502 Bad Gateway -> uncertain outcome warning + portal URL + no-retry instruction
    respx.post(f"{base}/activity-drafts/content-creation").mock(return_value=httpx.Response(502, text="Bad Gateway"))
    err_502 = error(call("create_activity_draft", payload))
    assert "HTTP 502" in err_502
    assert "may have been created" in err_502
    assert "Do not retry create_activity_draft automatically" in err_502
    assert "https://app.advocu.com/activities?communityslug=gde" in err_502
    assert "secret-retry-tok" not in err_502

    # 408 Request Timeout -> uncertain outcome
    respx.post(f"{base}/activity-drafts/content-creation").mock(return_value=httpx.Response(408, text="Timeout"))
    err_408 = error(call("create_activity_draft", payload))
    assert "HTTP 408" in err_408
    assert "may have been created" in err_408

    # Unparseable 201 response -> uncertain outcome
    respx.post(f"{base}/activity-drafts/content-creation").mock(
        return_value=httpx.Response(201, text="<html>not json</html>")
    )
    err_parse = error(call("create_activity_draft", payload))
    assert "could not be parsed" in err_parse
    assert "may have been created" in err_parse

    # Transport timeout and decoding errors -> uncertain outcome (caught, redacted, not raw httpx error)
    respx.post(f"{base}/activity-drafts/content-creation").mock(side_effect=httpx.ReadTimeout("timed out"))
    err_timeout = error(call("create_activity_draft", payload))
    assert "ReadTimeout" in err_timeout
    assert "may have been created" in err_timeout
    assert "Do not retry create_activity_draft automatically" in err_timeout

    respx.post(f"{base}/activity-drafts/content-creation").mock(side_effect=httpx.DecodingError("corrupt gzip"))
    err_decode = error(call("create_activity_draft", payload))
    assert "DecodingError" in err_decode
    assert "may have been created" in err_decode
    assert "Do not retry create_activity_draft automatically" in err_decode

    # Definite 400 validation error -> no uncertain-outcome warning
    respx.post(f"{base}/activity-drafts/content-creation").mock(
        return_value=httpx.Response(400, json={"message": "title required"})
    )
    err_400 = error(call("create_activity_draft", payload))
    assert "Advocu rejected the request payload" in err_400
    assert "may have been created" not in err_400

    # Read tools and resources also turn httpx.RequestError into clean redacted MCP errors
    respx.get(f"{base}/activities").mock(side_effect=httpx.ConnectError("secret-retry-tok unreachable"))
    err_read = error(call("list_activities", {}))
    assert "Connection error while talking to Advocu (ConnectError)" in err_read
    assert "secret-retry-tok" not in err_read

    async def read_recent_error() -> str:
        async with Client(mcp_server.server) as c:
            try:
                await c.read_resource("advocu://activities/recent")
            except Exception as err:
                return str(err)
            raise AssertionError("Expected ResourceError")

    err_resource = asyncio.run(read_recent_error())
    assert "Connection error while talking to Advocu (ConnectError)" in err_resource
    assert "secret-retry-tok" not in err_resource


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
    doc_item = {
        "activityId": "doc-1",
        "type": "resources",
        "submissionDate": "2026-12-01T00:00:00Z",
        "updatedDate": "2026-12-02T00:00:00Z",
        "draft": False,
        "archived": False,
        "data": {"title": "Docker Captains Guide", "tags": ["Docker Desktop"]},
    }
    respx.get(f"{base}/activities").mock(return_value=httpx.Response(200, json={"content": [doc_item]}))
    patch_route = respx.patch(f"{base}/activities/doc-1").mock(return_value=httpx.Response(200, json=doc_item))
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


def test_mcp_app_draft_editor_resource_and_app_only_tools(monkeypatch, tmp_path):
    """#53: ui://advocu/draft-editor.html resource and app-only write tools work over stdio and HTTP."""
    from starlette.testclient import TestClient

    async def read_ui() -> tuple[str | None, str]:
        async with Client(mcp_server.server) as client:
            res = await client.read_resource("ui://advocu/draft-editor.html")
            item = res.contents[0]
            return item.mime_type, item.text

    mime_type, html_text = asyncio.run(read_ui())
    assert mime_type == "text/html;profile=mcp-app"
    assert html_text.startswith("<!doctype html>")
    assert len(html_text.encode("utf-8")) < 10 * 1024 * 1024
    assert '<meta name="color-scheme" content="light dark">' in html_text
    assert "<script src=" not in html_text
    assert '<link rel="stylesheet"' not in html_text

    override_file = tmp_path / "custom-editor.html"
    override_file.write_text("<!doctype html><html><body>override</body></html>", encoding="utf-8")
    monkeypatch.setenv("ADVOCU_MCP_DRAFT_EDITOR_HTML", str(override_file))
    _, overridden_html = asyncio.run(read_ui())
    assert "override" in overridden_html
    monkeypatch.delenv("ADVOCU_MCP_DRAFT_EDITOR_HTML", raising=False)

    base = "https://api.advocu.com/personal-api/v1/gde"
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", "app-test-tok")
    monkeypatch.delenv("ADVOCU_COMMUNITY", raising=False)
    monkeypatch.setattr(
        mcp_server,
        "client",
        lambda: AsyncAdvocuClient(token="app-test-tok", rate_limit=None, retries=0),
    )

    with respx.mock:
        post_route = respx.post(f"{base}/activity-drafts/content-creation").mock(
            return_value=httpx.Response(201, json={"id": "draft-app-1"})
        )
        created = data(
            call(
                "app_submit_draft",
                {
                    "activity_type": "content-creation",
                    "data": {"title": "MCP Apps Launch", "tags": ["Cloud - BigQuery"]},
                },
            )
        )
        assert post_route.call_count == 1
        assert created["outcome"] == "created"
        assert created["id"] == "draft-app-1"
        assert created["submitted"] is False
        assert created["community"] == "gde"
        assert created["portal_url"] == "https://app.advocu.com/activities?communityslug=gde"
        assert created["payload"]["tags"] == ["Cloud - BigQuery "]

        # app_submit_draft classifies definite rejections as "failed" and ambiguous errors as "unknown"
        local_bad = data(call("app_submit_draft", {"activity_type": "workshop", "data": {"title": "Hi"}}))
        assert local_bad["outcome"] == "failed"
        assert "Invalid payload" in local_bad["error"]

        respx.post(f"{base}/activity-drafts/stories").mock(
            side_effect=[
                httpx.Response(422, json={"message": "Bad field"}),
                httpx.Response(429, headers={"Retry-After": "9"}, text="Slow down"),
                httpx.Response(408, text="Request Timeout"),
                httpx.Response(502, text="Bad Gateway"),
                httpx.Response(201, text="not-json"),
                httpx.ReadTimeout("timed out"),
            ]
        )
        r422 = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story 422"}}))
        assert r422["outcome"] == "failed"

        r429 = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story 429"}}))
        assert r429["outcome"] == "failed"
        assert r429["retry_after"] == 9.0

        r408 = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story 408"}}))
        assert r408["outcome"] == "unknown"
        assert "408" in r408["error"]

        r502 = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story 502"}}))
        assert r502["outcome"] == "unknown"
        assert "502" in r502["error"]

        r_parse = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story Parse"}}))
        assert r_parse["outcome"] == "unknown"
        assert "parsed" in r_parse["error"]

        r_timeout = data(call("app_submit_draft", {"activity_type": "stories", "data": {"title": "Story Timeout"}}))
        assert r_timeout["outcome"] == "unknown"
        assert "ReadTimeout" in r_timeout["error"]

        existing = sample_activity_payload("content-creation", "a1")
        respx.get(f"{base}/activities").mock(return_value=httpx.Response(200, json={"content": [existing]}))
        downgrade_err = error(
            call(
                "app_apply_update",
                {
                    "activity_id": "a1",
                    "activity_type": "content-creation",
                    "data": {"description": "Plain text"},
                },
            )
        )
        assert "HTML markup" in downgrade_err

        patch_route = respx.patch(f"{base}/activities/a1").mock(
            return_value=httpx.Response(
                200,
                json=sample_activity_payload("content-creation", "a1", data={"title": "Updated via App"}),
            )
        )
        updated = data(
            call(
                "app_apply_update",
                {
                    "activity_id": "a1",
                    "activity_type": "content-creation",
                    "data": {"title": "Updated via App"},
                },
            )
        )
        assert patch_route.call_count == 1
        assert updated["data"]["title"] == "Updated via App"
        assert updated["portal_url"] == "https://app.advocu.com/activities?communityslug=gde"

    assert (
        mcp_server._portal_activities_url("dockercaptains")
        == "https://app.advocu.com/activities?communityslug=dockercaptains"
    )
    assert mcp_server._portal_activities_url("bad/slug!") == "https://app.advocu.com/activities"

    # App-only submit tool works over OAuth-protected Streamable HTTP too
    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setattr(mcp_server, "client", lambda: AsyncAdvocuClient(token=_TEST_ADVOCU_TOKEN, rate_limit=None))
    stub = _StubGoogle()
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
    )
    verifier, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    with TestClient(app, base_url=_TEST_BASE_URL) as http:
        from urllib.parse import parse_qs
        from urllib.parse import urlparse

        reg = http.post(
            "/register",
            json={"client_name": "AppHost", "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none"},
        ).json()
        _, _, cb, _ = stub.approve_and_callback(
            http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        tok = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb.headers["location"]).query)["code"][0],
                "redirect_uri": redirect_uri,
                "client_id": reg["client_id"],
                "code_verifier": verifier,
            },
        ).json()
        with respx.mock:
            respx.post(f"{base}/activity-drafts/stories").mock(
                return_value=httpx.Response(201, json={"id": "draft-http-app-1"})
            )
            mcp_res = http.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {tok['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body(
                    "app_submit_draft",
                    {"activity_type": "stories", "data": {"title": "OAuth App Draft"}},
                ),
            )
            assert mcp_res.status_code == 200, mcp_res.text
            payload = _parse_mcp_http_payload(mcp_res)
            assert payload["result"]["structuredContent"]["id"] == "draft-http-app-1"


def test_mcp_app_dashboard_resource_and_empty_entrypoint_launch(adv, monkeypatch, tmp_path):
    """#53: ui://advocu/dashboard.html resource and empty-argument entrypoint calls work cleanly."""

    async def read_dashboard() -> tuple[str | None, str]:
        async with Client(mcp_server.server) as client:
            res = await client.read_resource("ui://advocu/dashboard.html")
            item = res.contents[0]
            return item.mime_type, item.text

    mime_type, html_text = asyncio.run(read_dashboard())
    assert mime_type == "text/html;profile=mcp-app"
    assert html_text.startswith("<!doctype html>")
    assert len(html_text.encode("utf-8")) < 10 * 1024 * 1024
    assert '<meta name="color-scheme" content="light dark">' in html_text
    assert "<script src=" not in html_text
    assert '<link rel="stylesheet"' not in html_text

    override_file = tmp_path / "custom-dashboard.html"
    override_file.write_text("<!doctype html><html><body>dashboard-override</body></html>", encoding="utf-8")
    monkeypatch.setenv("ADVOCU_MCP_DASHBOARD_HTML", str(override_file))
    _, overridden_html = asyncio.run(read_dashboard())
    assert "dashboard-override" in overridden_html
    monkeypatch.delenv("ADVOCU_MCP_DASHBOARD_HTML", raising=False)

    # Antigravity aux_pane and global entrypoints invoke activity_stats with {}
    stats = data(call("activity_stats", {}))
    assert stats["total"] == 2
    assert stats["community"] == "gde"
    assert stats["portal_url"] == "https://app.advocu.com/activities?communityslug=gde"

    listed = data(call("list_activities", {}))
    assert listed["count"] == 2
    assert listed["community"] == "gde"
    assert listed["portal_url"] == "https://app.advocu.com/activities?communityslug=gde"


def test_mcp_app_batch_triage_resource_and_prepare_batch_drafts(adv, monkeypatch, tmp_path):
    """#53: ui://advocu/batch-triage.html resource and prepare_batch_drafts validate and deduplicate in one pass."""

    async def read_batch_ui() -> tuple[str | None, str]:
        async with Client(mcp_server.server) as client:
            res = await client.read_resource("ui://advocu/batch-triage.html")
            item = res.contents[0]
            return item.mime_type, item.text

    mime_type, html_text = asyncio.run(read_batch_ui())
    assert mime_type == "text/html;profile=mcp-app"
    assert html_text.startswith("<!doctype html>")
    assert len(html_text.encode("utf-8")) < 10 * 1024 * 1024
    assert '<meta name="color-scheme" content="light dark">' in html_text
    assert "<script src=" not in html_text
    assert '<link rel="stylesheet"' not in html_text

    override_file = tmp_path / "custom-batch-triage.html"
    override_file.write_text("<!doctype html><html><body>batch-override</body></html>", encoding="utf-8")
    monkeypatch.setenv("ADVOCU_MCP_BATCH_TRIAGE_HTML", str(override_file))
    _, overridden_html = asyncio.run(read_batch_ui())
    assert "batch-override" in overridden_html
    monkeypatch.delenv("ADVOCU_MCP_BATCH_TRIAGE_HTML", raising=False)

    # Validates valid + duplicate + invalid candidates in one pass without sending any POSTs
    res = data(
        call(
            "prepare_batch_drafts",
            {
                "drafts": [
                    {
                        "activity_type": "public-speaking",
                        "data": {
                            "title": "New GDE Summit Talk",
                            "activityDate": "2026-04-10",
                            "eventFormat": "Virtual",
                            "tags": ["Cloud", "Unknown Custom Tag"],
                            "metrics": {"attendees": 80},
                        },
                    },
                    {
                        "activity_type": "content-creation",
                        "data": {
                            "title": "Typed Firestore models with firedantic",
                            "activityDate": "2026-12-01",
                            "activityUrl": "https://medium.com/@example/post?utm_source=x",
                            "contentType": "Articles",
                        },
                    },
                    {
                        "activity_type": "workshop",
                        "data": {"title": "Hi"},
                    },
                ]
            },
        )
    )
    assert res["batch"] is True
    assert res["submitted"] is False
    assert res["total"] == 3
    assert res["valid_count"] == 2
    assert res["invalid_count"] == 1
    assert res["duplicate_count"] == 1
    assert res["duplicates_checked"] is True
    assert res["duplicate_check_error"] is None
    assert res["community"] == "gde"
    assert res["portal_url"] == "https://app.advocu.com/activities?communityslug=gde"

    assert res["items"][0]["valid"] is True
    assert res["items"][0]["duplicates"] == []
    assert any("Unknown Custom Tag" in w for w in res["items"][0]["warnings"])

    assert res["items"][1]["valid"] is True
    assert len(res["items"][1]["duplicates"]) == 1
    assert "matching_url" in res["items"][1]["duplicates"][0]["reasons"]

    assert res["items"][2]["valid"] is False
    assert res["items"][2]["error"] is not None

    # Only one GET /activities scan was called for duplicate checking; never POST
    assert adv.activities_page.await_count == 1
    assert adv.create_draft.await_count == 0

    # check_duplicates=False performs local validation with zero API calls
    local_only = data(
        call(
            "prepare_batch_drafts",
            {
                "drafts": [{"activity_type": "stories", "data": {"title": "Community impact story"}}],
                "check_duplicates": False,
            },
        )
    )
    assert adv.activities_page.await_count == 1
    assert local_only["duplicates_checked"] is False
    assert local_only["valid_count"] == 1

    # Duplicate-check API failures degrade gracefully while preserving local validation results
    adv.activities_page.side_effect = AdvocuAuthenticationError("Unauthorized", status_code=401)
    degraded = data(
        call(
            "prepare_batch_drafts",
            {"drafts": [{"activity_type": "stories", "data": {"title": "Offline validated story"}}]},
        )
    )
    assert degraded["valid_count"] == 1
    assert degraded["duplicates_checked"] is False
    assert degraded["duplicate_check_error"] is not None
    assert "missing or invalid" in degraded["duplicate_check_error"]

    adv.activities_page.side_effect = AdvocuRateLimitError("Too many requests", status_code=429, retry_after=15.0)
    rate_limited = data(
        call(
            "prepare_batch_drafts",
            {"drafts": [{"activity_type": "stories", "data": {"title": "Rate-limited story"}}]},
        )
    )
    assert rate_limited["valid_count"] == 1
    assert rate_limited["duplicates_checked"] is False
    assert "15 seconds" in rate_limited["duplicate_check_error"]

    adv.activities_page.side_effect = httpx.ConnectTimeout("connect timed out")
    timed_out = data(
        call(
            "prepare_batch_drafts",
            {"drafts": [{"activity_type": "stories", "data": {"title": "Timed-out dup scan story"}}]},
        )
    )
    assert timed_out["valid_count"] == 1
    assert timed_out["duplicates_checked"] is False
    assert "Duplicate check skipped" in timed_out["duplicate_check_error"]
    adv.activities_page.side_effect = None

    # Empty batch and oversized batch raise ToolError
    assert call("prepare_batch_drafts", {"drafts": []}).is_error is True
    too_many = [{"activity_type": "stories", "data": {"title": f"Story {i}"}} for i in range(26)]
    assert call("prepare_batch_drafts", {"drafts": too_many}).is_error is True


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


def _set_google_env(
    monkeypatch,
    tmp_path,
    *,
    allowed_emails: str = "owner@example.com",
    extra_prefixes: str = "",
    allowed_uris: str = "",
):
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ADVOCU_TOKEN", _TEST_ADVOCU_TOKEN)
    monkeypatch.setenv("ADVOCU_COMMUNITY", "gde")
    monkeypatch.setenv("ADVOCU_MCP_BASE_URL", _TEST_BASE_URL)
    monkeypatch.setenv("ADVOCU_MCP_GOOGLE_CLIENT_ID", "google-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("ADVOCU_MCP_GOOGLE_CLIENT_SECRET", _TEST_GOOGLE_SECRET)
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEY", _TEST_SIGNING_KEY)
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_EMAILS", allowed_emails)
    for var in (
        "ADVOCU_MCP_SIGNING_KEYS",
        "ADVOCU_MCP_ALLOWED_SUBS",
        "ADVOCU_MCP_CIMD",
        "ADVOCU_MCP_DCR",
        "ADVOCU_MCP_CIMD_ALLOWED_HOSTS",
        "ADVOCU_MCP_REFRESH_STORE",
        "ADVOCU_MCP_FIRESTORE_PROJECT",
        "ADVOCU_MCP_FIRESTORE_DATABASE",
        "ADVOCU_MCP_FIRESTORE_COLLECTION",
        "ADVOCU_MCP_MAX_SESSION_DAYS",
        "GOOGLE_CLOUD_PROJECT",
        "K_SERVICE",
    ):
        monkeypatch.delenv(var, raising=False)
    if extra_prefixes:
        monkeypatch.setenv("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES", extra_prefixes)
    else:
        monkeypatch.delenv("ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES", raising=False)
    if allowed_uris:
        monkeypatch.setenv("ADVOCU_MCP_ALLOWED_REDIRECT_URIS", allowed_uris)
    else:
        monkeypatch.delenv("ADVOCU_MCP_ALLOWED_REDIRECT_URIS", raising=False)


def _pkce_pair(verifier: str = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") -> tuple[str, str]:
    import base64
    import hashlib

    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _extract_hidden_input(html_text: str, name: str) -> str:
    import html as html_lib
    import re

    match = re.search(rf'<input[^>]+name="{re.escape(name)}"[^>]+value="([^"]*)"', html_text)
    assert match is not None, f"Missing hidden input {name!r} in consent HTML"
    return html_lib.unescape(match.group(1))


class _StubGoogle:
    """Offline Google token endpoint + ID-token verifier with automatic nonce capture."""

    def __init__(self, *, email: str = "owner@example.com", sub: str = "google-sub-123", email_verified: bool = True):
        self.email = email
        self.sub = sub
        self.email_verified = email_verified
        self.last_nonce: str | None = None
        self.last_code_challenge: str | None = None
        self.token_requests: list[dict[str, str]] = []

    def transport(self) -> httpx.MockTransport:
        from urllib.parse import parse_qs

        def _handler(request: httpx.Request) -> httpx.Response:
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            self.token_requests.append(form)
            return httpx.Response(200, json={"id_token": f"fake-google-id-token-{len(self.token_requests)}"})

        return httpx.MockTransport(_handler)

    def verify_id_token(self, token: str, audience: str) -> dict[str, Any]:
        assert token.startswith("fake-google-id-token-")
        assert audience == "google-client-id.apps.googleusercontent.com"
        claims: dict[str, Any] = {
            "iss": "https://accounts.google.com",
            "aud": audience,
            "sub": self.sub,
            "email": self.email,
            "email_verified": self.email_verified,
            "name": "Test Owner",
        }
        if self.last_nonce is not None:
            claims["nonce"] = self.last_nonce
        return claims

    def approve_and_callback(
        self,
        http,
        *,
        client_id: str,
        redirect_uri: str,
        challenge: str,
        state: str = "client-state-1",
        resource: str = f"{_TEST_BASE_URL}/mcp",
        google_code: str = "google-upstream-code",
    ) -> tuple[Any, Any, Any, str]:
        """Run GET /authorize -> POST /oauth/consent -> GET /oauth/google/callback."""
        from urllib.parse import parse_qs
        from urllib.parse import urlparse

        auth_res = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "resource": resource,
            },
            follow_redirects=False,
        )
        assert auth_res.status_code == 302, auth_res.text
        consent_page = http.get(auth_res.headers["location"], follow_redirects=False)
        assert consent_page.status_code == 200, consent_page.text

        state_val = _extract_hidden_input(consent_page.text, "state")
        csrf_value = _extract_hidden_input(consent_page.text, "csrf_hash")
        approve = http.post(
            "/oauth/consent",
            data={"state": state_val, "csrf_hash": csrf_value, "decision": "approve"},
            follow_redirects=False,
        )
        assert approve.status_code == 302, approve.text
        google_redirect = urlparse(approve.headers["location"])
        assert google_redirect.netloc == "accounts.google.com"
        google_qs = parse_qs(google_redirect.query)
        self.last_nonce = google_qs.get("nonce", [None])[0]
        self.last_code_challenge = google_qs.get("code_challenge", [None])[0]
        google_state = google_qs["state"][0]

        callback = http.get(
            "/oauth/google/callback",
            params={"code": google_code, "state": google_state},
            follow_redirects=False,
        )
        return consent_page, approve, callback, google_state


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
        health = http.get("/health", headers={"Host": "10.0.0.5:8080", "Authorization": "Bearer do-not-echo"})
        assert health.status_code == 200
        assert health.json() == {"ok": True, "name": "advocu", "version": __version__}
        assert "do-not-echo" not in health.text

        health_head = http.head("/health", headers={"Host": "10.0.0.5:8080"})
        assert health_head.status_code == 200
        assert health_head.content == b""

        unauth = http.post(
            "/mcp",
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            json=_mcp_tool_call_body("account_status"),
        )
        assert unauth.status_code == 401
        www_auth = unauth.headers.get("www-authenticate", "")
        assert f'resource_metadata="{_TEST_BASE_URL}/.well-known/oauth-protected-resource/mcp"' in www_auth

        # Both path-scoped and root Protected Resource Metadata endpoints are served
        for prm_path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            prm = http.get(prm_path)
            assert prm.status_code == 200, prm_path
            assert prm.json()["resource"] == f"{_TEST_BASE_URL}/mcp"
            assert prm.json()["authorization_servers"] == [_TEST_BASE_URL]

        asm = http.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        asm_json = asm.json()
        assert asm_json["issuer"] == _TEST_BASE_URL
        assert asm_json["authorization_endpoint"] == f"{_TEST_BASE_URL}/authorize"
        assert asm_json["token_endpoint"] == f"{_TEST_BASE_URL}/token"
        assert asm_json["registration_endpoint"] == f"{_TEST_BASE_URL}/register"
        assert asm_json["revocation_endpoint"] == f"{_TEST_BASE_URL}/revoke"
        assert asm_json["client_id_metadata_document_supported"] is True
        assert asm_json["authorization_response_iss_parameter_supported"] is True
        assert "S256" in asm_json["code_challenge_methods_supported"]

        for allowed_uri in (
            "https://claude.ai/api/mcp/auth_callback",
            "https://claude.com/api/mcp/auth_callback",
            "https://chatgpt.com/connector/oauth/conn-123",
            "https://antigravity.google/oauth-callback",
            "http://localhost:51234/callback",
            "http://127.0.0.1:8080/cb",
            "https://gemini.google.com/mcp/callback",
        ):
            reg = http.post("/register", json={"client_name": "test-client", "redirect_uris": [allowed_uri]})
            assert reg.status_code == 201, (allowed_uri, reg.text)
            reg_data = reg.json()
            assert reg_data["client_id"].count(".") == 2
            assert reg_data["client_secret"]

        for bad_uri in (
            "https://evil.example.com/callback",
            "https://claude.ai.evil.com/api/mcp/auth_callback",
            "https://gemini.google.com.evil.com/mcp/callback",
            "http://localhost@evil.com/cb",
            "https://claude.ai/api/mcp/auth_callback#frag",
            "https://chatgpt.com/connector/oauth/%2e%2e/x",
            "https://chatgpt.com/connector/oauth/foo%5cbar",
        ):
            bad_reg = http.post("/register", json={"client_name": "phish", "redirect_uris": [bad_uri]})
            assert bad_reg.status_code == 400, (bad_uri, bad_reg.text)
            assert bad_reg.json()["error"] == "invalid_redirect_uri"


def test_streamable_http_full_google_oauth_flow_pkce_refresh_and_log_hygiene(monkeypatch, tmp_path, caplog):
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.cli.config import Config
    from advocu.mcp_auth import email_log_id

    _set_google_env(monkeypatch, tmp_path)
    # Seed a local config.ini token to prove HTTP mode never reads it
    Config().set("default", "token", "local-config-ini-token-must-be-ignored")

    stub = _StubGoogle(email="owner@example.com", sub="sub-owner-123")
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
    )

    verifier, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    with caplog.at_level(logging.INFO):
        with TestClient(app, base_url=_TEST_BASE_URL) as http:
            reg = http.post(
                "/register",
                json={
                    "client_name": "Claude",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "client_secret_post",
                },
            )
            assert reg.status_code == 201, reg.text
            client_id = reg.json()["client_id"]
            client_secret = reg.json()["client_secret"]

            consent_page, approve, callback, _ = stub.approve_and_callback(
                http,
                client_id=client_id,
                redirect_uri=redirect_uri,
                challenge=challenge,
                state="client-state-xyz",
            )
            csp = consent_page.headers.get("content-security-policy", "")
            assert "frame-ancestors 'none'" in csp
            assert "script-src 'none'" in csp
            assert consent_page.headers.get("x-frame-options") == "DENY"
            assert "no-store" in consent_page.headers.get("cache-control", "")
            assert "Advocu MCP" in consent_page.text
            assert "__Host-advocu_mcp_consent=" in consent_page.headers.get("set-cookie", "")
            assert "__Host-advocu_mcp_signin=" in approve.headers.get("set-cookie", "")
            assert stub.last_nonce is not None
            assert stub.last_code_challenge is not None

            assert callback.status_code == 302, callback.text
            cb_loc = urlparse(callback.headers["location"])
            assert f"{cb_loc.scheme}://{cb_loc.netloc}{cb_loc.path}" == redirect_uri
            cb_qs = parse_qs(cb_loc.query)
            assert cb_qs["state"] == ["client-state-xyz"]
            assert cb_qs["iss"] == [_TEST_BASE_URL]
            auth_code = cb_qs["code"][0]

            # Wrong PKCE verifier is rejected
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

            # Correct exchange succeeds
            tok_res = http.post(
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
            assert tok_res.status_code == 200, tok_res.text
            tokens = tok_res.json()
            access_token = tokens["access_token"]
            refresh_token = tokens["refresh_token"]
            assert tokens["token_type"].lower() == "bearer"

            # Authorized MCP tool call uses server-side ADVOCU_TOKEN, ignoring config.ini
            with respx.mock:
                route = respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                    return_value=httpx.Response(200, json={"content": []})
                )
                mcp_res = http.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=_mcp_tool_call_body("account_status", {"verify": True}),
                )
                assert mcp_res.status_code == 200, mcp_res.text
                payload = _parse_mcp_http_payload(mcp_res)
                assert payload["result"]["structuredContent"]["authenticated"] is True
                assert route.calls[0].request.headers["authorization"] == f"Bearer {_TEST_ADVOCU_TOKEN}"

            # DNS-rebinding Host protection rejects foreign Host headers on authenticated /mcp requests
            wrong_host = http.post(
                "/mcp",
                headers={
                    "Host": "evil.example.com",
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body("account_status"),
            )
            assert wrong_host.status_code == 421

            # Refresh rotates refresh token and yields a valid new access token
            ref_res = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert ref_res.status_code == 200, ref_res.text
            new_tokens = ref_res.json()
            assert new_tokens["refresh_token"] != refresh_token
            assert new_tokens["access_token"] != access_token

            # RFC 7009 /revoke revokes the refresh token family
            rev = http.post(
                "/revoke",
                data={
                    "token": new_tokens["refresh_token"],
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert rev.status_code == 200

            after_rev = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": new_tokens["refresh_token"],
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert after_rev.status_code == 400
            assert after_rev.json()["error"] == "invalid_grant"

            # Replaying an already-used authorization code is rejected and revokes its family
            _, _, cb2, _ = stub.approve_and_callback(
                http,
                client_id=client_id,
                redirect_uri=redirect_uri,
                challenge=challenge,
                state="replay-state",
                google_code="google-code-2",
            )
            code2 = parse_qs(urlparse(cb2.headers["location"]).query)["code"][0]
            first_use = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code2,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": verifier,
                },
            )
            assert first_use.status_code == 200
            second_use = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code2,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": verifier,
                },
            )
            assert second_use.status_code == 400
            after_code_replay = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": first_use.json()["refresh_token"],
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
            assert after_code_replay.status_code == 400

            # Disallowed email is rejected with OAuth access_denied redirect (no code)
            stub.email = "intruder@example.com"
            _, _, denied_cb, _ = stub.approve_and_callback(
                http,
                client_id=client_id,
                redirect_uri=redirect_uri,
                challenge=challenge,
                state="denied-state",
                google_code="google-code-denied",
            )
            assert denied_cb.status_code == 302
            denied_qs = parse_qs(urlparse(denied_cb.headers["location"]).query)
            assert denied_qs["error"] == ["access_denied"]
            assert "code" not in denied_qs

            # Unverified email is rejected with access_denied even if on allowlist
            stub.email = "owner@example.com"
            stub.email_verified = False
            _, _, unverified_cb, _ = stub.approve_and_callback(
                http,
                client_id=client_id,
                redirect_uri=redirect_uri,
                challenge=challenge,
                state="unverified-state",
                google_code="google-code-unverified",
            )
            assert unverified_cb.status_code == 302
            unverified_qs = parse_qs(urlparse(unverified_cb.headers["location"]).query)
            assert unverified_qs["error"] == ["access_denied"]
            assert "code" not in unverified_qs

    # Log hygiene across both advocu and altissimo.mcp_auth loggers
    expected_hash = email_log_id("owner@example.com", _TEST_SIGNING_KEY)
    assert f"email_hash={expected_hash}" in caplog.text
    for secret in (
        "owner@example.com",
        "intruder@example.com",
        _TEST_ADVOCU_TOKEN,
        _TEST_GOOGLE_SECRET,
        _TEST_SIGNING_KEY,
        client_secret,
        auth_code,
        access_token,
        refresh_token,
        new_tokens["refresh_token"],
        "local-config-ini-token-must-be-ignored",
    ):
        assert secret not in caplog.text, f"Secret leaked into logs: {secret[:12]}..."


def test_streamable_http_consent_deny_xss_escaping_and_localhost_cookie(monkeypatch, tmp_path):
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path)
    app = mcp_server.create_http_app(host="0.0.0.0", auth="google")
    _, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    with TestClient(app, base_url=_TEST_BASE_URL) as http:
        reg = http.post(
            "/register",
            json={"client_name": '<script>alert("xss")</script>', "redirect_uris": [redirect_uri]},
        )
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]

        auth_res = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "deny-state-1",
            },
            follow_redirects=False,
        )
        assert auth_res.status_code == 302
        consent_page = http.get(auth_res.headers["location"], follow_redirects=False)
        assert consent_page.status_code == 200
        assert "<script>" not in consent_page.text
        assert "&lt;script&gt;" in consent_page.text

        state_val = _extract_hidden_input(consent_page.text, "state")
        csrf_value = _extract_hidden_input(consent_page.text, "csrf_hash")

        # Missing CSRF cookie is rejected with 403
        saved_cookies = dict(http.cookies)
        http.cookies.clear()
        no_cookie = http.post(
            "/oauth/consent",
            data={"state": state_val, "csrf_hash": csrf_value, "decision": "approve"},
            follow_redirects=False,
        )
        assert no_cookie.status_code == 403
        for k, v in saved_cookies.items():
            http.cookies.set(k, v)

        # Mismatched CSRF value is rejected with 403
        bad_csrf = http.post(
            "/oauth/consent",
            data={"state": state_val, "csrf_hash": "wrong-csrf", "decision": "approve"},
            follow_redirects=False,
        )
        assert bad_csrf.status_code == 403

        # Deny redirects back to the client with error=access_denied and RFC 9207 iss
        deny = http.post(
            "/oauth/consent",
            data={"state": state_val, "csrf_hash": csrf_value, "decision": "deny"},
            follow_redirects=False,
        )
        assert deny.status_code == 302
        deny_qs = parse_qs(urlparse(deny.headers["location"]).query)
        assert deny_qs["error"] == ["access_denied"]
        assert deny_qs["state"] == ["deny-state-1"]
        assert deny_qs["iss"] == [_TEST_BASE_URL]

        # Approve in browser A, then present callback state in unbound browser B -> 400
        auth2 = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "bind-state",
            },
            follow_redirects=False,
        )
        page2 = http.get(auth2.headers["location"], follow_redirects=False)
        approve2 = http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(page2.text, "state"),
                "csrf_hash": _extract_hidden_input(page2.text, "csrf_hash"),
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert approve2.status_code == 302
        google_state = parse_qs(urlparse(approve2.headers["location"]).query)["state"][0]

        http.cookies.clear()
        unbound_cb = http.get(
            "/oauth/google/callback",
            params={"code": "some-code", "state": google_state},
            follow_redirects=False,
        )
        assert unbound_cb.status_code == 400

    # Loopback HTTP uses a non-__Host- cookie without Secure and works end-to-end through approve
    monkeypatch.setenv("ADVOCU_MCP_BASE_URL", "http://127.0.0.1:8080")
    local_app = mcp_server.create_http_app(host="127.0.0.1", auth="google")
    with TestClient(local_app, base_url="http://127.0.0.1:8080") as local_http:
        reg_local = local_http.post(
            "/register",
            json={"client_name": "Local", "redirect_uris": ["http://127.0.0.1:9999/cb"]},
        )
        assert reg_local.status_code == 201
        auth_local = local_http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": reg_local.json()["client_id"],
                "redirect_uri": "http://127.0.0.1:9999/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "local-state",
            },
            follow_redirects=False,
        )
        page_local = local_http.get(auth_local.headers["location"], follow_redirects=False)
        set_cookie = page_local.headers.get("set-cookie", "")
        assert "advocu_mcp_consent=" in set_cookie
        assert "__Host-" not in set_cookie
        assert "; secure" not in set_cookie.lower()
        approve_local = local_http.post(
            "/oauth/consent",
            data={
                "state": _extract_hidden_input(page_local.text, "state"),
                "csrf_hash": _extract_hidden_input(page_local.text, "csrf_hash"),
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert approve_local.status_code == 302
        assert urlparse(approve_local.headers["location"]).netloc == "accounts.google.com"


def test_streamable_http_mixed_callbacks_exact_and_boundary_matching(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    exact_gemini = "https://oauth-redirect.googleusercontent.com/r/user-specific-connector-123"
    _set_google_env(
        monkeypatch,
        tmp_path,
        allowed_uris=exact_gemini,
        extra_prefixes="https://custom.example.com/oauth/cb",
    )
    app = mcp_server.create_http_app(host="0.0.0.0", auth="google")

    with TestClient(app, base_url=_TEST_BASE_URL) as http:
        # Mixed redirect list keeps allowed callbacks and drops disallowed ones (RFC 7591)
        mixed = http.post(
            "/register",
            json={
                "client_name": "Gemini Mixed",
                "redirect_uris": [
                    "https://evil.example.com/steal",
                    exact_gemini,
                    "https://oauth-redirect.googleusercontent.com/r/other-user",
                    "https://custom.example.com/oauth/cb/sub",
                    "https://custom.example.com/oauth/cb-evil",
                ],
            },
        )
        assert mixed.status_code == 201, mixed.text
        assert mixed.json()["redirect_uris"] == [
            exact_gemini,
            "https://custom.example.com/oauth/cb/sub",
        ]

        # Sibling prefix without path boundary is rejected
        sibling = http.post(
            "/register",
            json={
                "client_name": "Sibling",
                "redirect_uris": ["https://custom.example.com/oauth/cb-evil"],
            },
        )
        assert sibling.status_code == 400
        assert sibling.json()["error"] == "invalid_redirect_uri"


def test_streamable_http_token_auth_methods_dual_secret_and_logging(monkeypatch, tmp_path, caplog):
    import base64
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path)
    stub = _StubGoogle()
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
    )

    verifier, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    def basic_header(cid: str, secret: str) -> str:
        raw = base64.b64encode(f"{cid}:{secret}".encode()).decode("ascii")
        return f"Basic {raw}"

    with caplog.at_level(logging.INFO):
        with TestClient(app, base_url=_TEST_BASE_URL) as http:
            reg_basic = http.post(
                "/register",
                json={
                    "client_name": "Basic Client",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "client_secret_basic",
                },
            ).json()
            reg_post = http.post(
                "/register",
                json={
                    "client_name": "Post Client",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "client_secret_post",
                },
            ).json()
            reg_none = http.post(
                "/register",
                json={
                    "client_name": "Public Client",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "none",
                },
            ).json()

            def mint_code(cid: str) -> str:
                _, _, cb, _ = stub.approve_and_callback(
                    http,
                    client_id=cid,
                    redirect_uri=redirect_uri,
                    challenge=challenge,
                    state="s",
                )
                assert cb.status_code == 302
                return parse_qs(urlparse(cb.headers["location"]).query)["code"][0]

            # A. client_secret_basic + Basic header only (no client_id in form body) -> 200
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_basic["client_id"], reg_basic["client_secret"])},
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_basic["client_id"]),
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # B. client_secret_basic + form body -> 200
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_basic["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": reg_basic["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # C. client_secret_post + form body -> 200
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_post["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_post["client_id"],
                    "client_secret": reg_post["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # D. client_secret_post + Basic header -> 200
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_post["client_id"], reg_post["client_secret"])},
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_post["client_id"]),
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # E. Public client (none) with PKCE only -> 200
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_none["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_none["client_id"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 200, r.text

            # F. Wrong secret -> 401 and zero secrets logged
            wrong_body_secret = "super-wrong-body-secret-do-not-log"
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_basic["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": wrong_body_secret,
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401

            # G. Missing secret for confidential client -> 401
            r = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_post["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_post["client_id"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401

            # H. Conflicting secrets in header and body -> 401
            wrong_hdr_secret = "wrong-header-secret-do-not-log"
            r = http.post(
                "/token",
                headers={"Authorization": basic_header(reg_basic["client_id"], wrong_hdr_secret)},
                data={
                    "grant_type": "authorization_code",
                    "code": mint_code(reg_basic["client_id"]),
                    "redirect_uri": redirect_uri,
                    "client_id": reg_basic["client_id"],
                    "client_secret": reg_basic["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert r.status_code == 401

    for secret in (
        wrong_body_secret,
        wrong_hdr_secret,
        reg_basic["client_secret"],
        reg_post["client_secret"],
    ):
        assert secret not in caplog.text


def test_streamable_http_google_sub_pinning_and_max_session_lifetime(monkeypatch, tmp_path, caplog):
    import logging
    import time
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.mcp_auth import InMemoryRefreshTokenStore

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ADVOCU_MCP_MAX_SESSION_DAYS", "7")

    now = [float(int(time.time()))]
    clock = lambda: now[0]  # noqa: E731
    shared_store = InMemoryRefreshTokenStore(clock=clock)
    stub = _StubGoogle(email="owner@example.com", sub="pinned-sub-999")
    verifier, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    # 1. Unpinned sign-in logs subject= so owner can copy it to ADVOCU_MCP_ALLOWED_SUBS
    app_unpinned = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=shared_store,
        clock=clock,
    )
    with caplog.at_level(logging.INFO):
        with TestClient(app_unpinned, base_url=_TEST_BASE_URL) as http:
            reg = http.post("/register", json={"client_name": "C", "redirect_uris": [redirect_uri]}).json()
            _, _, cb, _ = stub.approve_and_callback(
                http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
            )
            assert cb.status_code == 302
            assert "subject=pinned-sub-999" in caplog.text

            code = parse_qs(urlparse(cb.headers["location"]).query)["code"][0]
            tok = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": reg["client_id"],
                    "client_secret": reg["client_secret"],
                    "code_verifier": verifier,
                },
            ).json()

            # Refresh works at day 6, preserves auth_time, and fails after day 7 cap
            now[0] += 6 * 86400
            ref_ok = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tok["refresh_token"],
                    "client_id": reg["client_id"],
                    "client_secret": reg["client_secret"],
                },
            )
            assert ref_ok.status_code == 200, ref_ok.text
            tok2 = ref_ok.json()

            now[0] += 2 * 86400  # day 8 > 7-day cap
            ref_expired = http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tok2["refresh_token"],
                    "client_id": reg["client_id"],
                    "client_secret": reg["client_secret"],
                },
            )
            assert ref_expired.status_code == 400
            assert ref_expired.json()["error"] == "invalid_grant"

    # 2. Pinned ADVOCU_MCP_ALLOWED_SUBS allows matching sub and rejects mismatched sub on sign-in, access, and refresh
    now[0] = float(int(time.time()))
    pinned_store = InMemoryRefreshTokenStore(clock=clock)
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_SUBS", "pinned-sub-999")
    app_pinned = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=pinned_store,
        clock=clock,
    )
    with TestClient(app_pinned, base_url=_TEST_BASE_URL) as http:
        reg = http.post("/register", json={"client_name": "C", "redirect_uris": [redirect_uri]}).json()
        _, _, cb_ok, _ = stub.approve_and_callback(
            http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        assert cb_ok.status_code == 302
        tok_pinned = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb_ok.headers["location"]).query)["code"][0],
                "redirect_uri": redirect_uri,
                "client_id": reg["client_id"],
                "client_secret": reg["client_secret"],
                "code_verifier": verifier,
            },
        ).json()

        # Mismatched sub with matching email is rejected at sign-in with access_denied
        stub.sub = "different-sub-000"
        _, _, cb_bad, _ = stub.approve_and_callback(
            http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        assert cb_bad.status_code == 302
        bad_qs = parse_qs(urlparse(cb_bad.headers["location"]).query)
        assert bad_qs["error"] == ["access_denied"]
        assert "code" not in bad_qs

    # Changing ADVOCU_MCP_ALLOWED_SUBS rejects previously issued access and refresh tokens
    monkeypatch.setenv("ADVOCU_MCP_ALLOWED_SUBS", "other-sub-777")
    app_repinned = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=pinned_store,
        clock=clock,
    )
    with TestClient(app_repinned, base_url=_TEST_BASE_URL) as http:
        denied_mcp = http.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {tok_pinned['access_token']}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json=_mcp_tool_call_body("account_status"),
        )
        assert denied_mcp.status_code == 401

        denied_ref = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tok_pinned["refresh_token"],
                "client_id": reg["client_id"],
                "client_secret": reg["client_secret"],
            },
        )
        assert denied_ref.status_code == 400


def test_streamable_http_cimd_discovery_flow_and_feature_flags(monkeypatch, tmp_path, caplog):
    import logging
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    _set_google_env(monkeypatch, tmp_path)
    cimd_url = "https://claude.ai/oauth/claude-code-client-metadata.json"
    cimd_doc_marker = "CIMD_BODY_DO_NOT_LOG_SENTINEL"
    cimd_doc = {
        "client_id": cimd_url,
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "client_uri": f"https://claude.ai/{cimd_doc_marker}",
    }

    async def cimd_resolver(host: str) -> list[str]:
        assert host == "claude.ai"
        return ["104.18.32.47"]

    cimd_fetches: list[httpx.Request] = []

    def cimd_handler(request: httpx.Request) -> httpx.Response:
        cimd_fetches.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json", "Cache-Control": "max-age=300"},
            json=cimd_doc,
        )

    stub = _StubGoogle()
    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        cimd_resolver=cimd_resolver,
        cimd_transport=httpx.MockTransport(cimd_handler),
    )

    verifier, challenge = _pkce_pair()
    loopback_cb = "http://localhost:54321/callback"

    with caplog.at_level(logging.INFO):
        with TestClient(app, base_url=_TEST_BASE_URL) as http:
            consent_page, _, cb, _ = stub.approve_and_callback(
                http,
                client_id=cimd_url,
                redirect_uri=loopback_cb,
                challenge=challenge,
                state="cimd-state",
            )
            assert "Claude Code" in consent_page.text
            assert "claude.ai" in consent_page.text
            assert "localhost" in consent_page.text.lower() or "loopback" in consent_page.text.lower()
            assert len(cimd_fetches) == 1
            # Connection was DNS-pinned to the validated public IP with Host preserved
            assert cimd_fetches[0].url.host == "104.18.32.47"
            assert cimd_fetches[0].headers["host"] == "claude.ai"

            assert cb.status_code == 302
            code = parse_qs(urlparse(cb.headers["location"]).query)["code"][0]
            tok_res = http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": loopback_cb,
                    "client_id": cimd_url,
                    "code_verifier": verifier,
                },
            )
            assert tok_res.status_code == 200, tok_res.text
            with respx.mock:
                respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                    return_value=httpx.Response(200, json={"content": []})
                )
                mcp_res = http.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {tok_res.json()['access_token']}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=_mcp_tool_call_body("account_status", {"verify": True}),
                )
                assert mcp_res.status_code == 200

            dcr_reg = http.post(
                "/register",
                json={
                    "client_name": "Existing DCR Client",
                    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                    "token_endpoint_auth_method": "client_secret_post",
                },
            )
            assert dcr_reg.status_code == 201
            existing_dcr = dcr_reg.json()

    assert cimd_doc_marker not in caplog.text

    # ADVOCU_MCP_DCR=false closes POST /register while keeping previously issued DCR client JWTs valid
    monkeypatch.setenv("ADVOCU_MCP_DCR", "false")
    app_no_dcr = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
    )
    with TestClient(app_no_dcr, base_url=_TEST_BASE_URL) as http:
        asm = http.get("/.well-known/oauth-authorization-server").json()
        assert "registration_endpoint" not in asm
        assert asm["client_id_metadata_document_supported"] is True
        assert (
            http.post(
                "/register",
                json={"client_name": "New", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
            ).status_code
            == 404
        )
        # Existing signed DCR client JWT still authorizes and exchanges cleanly
        _, _, cb_existing, _ = stub.approve_and_callback(
            http,
            client_id=existing_dcr["client_id"],
            redirect_uri="https://claude.ai/api/mcp/auth_callback",
            challenge=challenge,
            state="existing-dcr",
        )
        assert cb_existing.status_code == 302
        tok_existing = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb_existing.headers["location"]).query)["code"][0],
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "client_id": existing_dcr["client_id"],
                "client_secret": existing_dcr["client_secret"],
                "code_verifier": verifier,
            },
        )
        assert tok_existing.status_code == 200, tok_existing.text

    # Disabling both CIMD and DCR fails fast at startup
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "false")
    with pytest.raises(ValueError, match="registration method"):
        mcp_server.create_http_app(host="0.0.0.0", auth="google")

    # ADVOCU_MCP_CIMD=false with DCR enabled omits CIMD metadata advertisement
    monkeypatch.setenv("ADVOCU_MCP_DCR", "true")
    app_no_cimd = mcp_server.create_http_app(host="0.0.0.0", auth="google")
    with TestClient(app_no_cimd, base_url=_TEST_BASE_URL) as http:
        asm = http.get("/.well-known/oauth-authorization-server").json()
        assert not asm.get("client_id_metadata_document_supported")
        assert asm["registration_endpoint"] == f"{_TEST_BASE_URL}/register"

    # ADVOCU_MCP_CIMD_ALLOWED_HOSTS restricts allowed metadata hosts
    monkeypatch.setenv("ADVOCU_MCP_CIMD", "true")
    monkeypatch.setenv("ADVOCU_MCP_CIMD_ALLOWED_HOSTS", "other.example.com")
    app_host_restricted = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        cimd_resolver=cimd_resolver,
        cimd_transport=httpx.MockTransport(cimd_handler),
    )
    with TestClient(app_host_restricted, base_url=_TEST_BASE_URL) as http:
        blocked = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": cimd_url,
                "redirect_uri": loopback_cb,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "blocked",
            },
            follow_redirects=False,
        )
        assert blocked.status_code == 400


def test_streamable_http_refresh_rotation_grace_window_store_outage_and_config(monkeypatch, tmp_path, caplog):
    import logging
    import time
    from urllib.parse import parse_qs
    from urllib.parse import urlparse

    from starlette.testclient import TestClient

    from advocu.mcp_auth import FirestoreRefreshTokenStore
    from advocu.mcp_auth import InMemoryRefreshTokenStore
    from advocu.mcp_auth import RefreshTokenStore
    from advocu.mcp_auth import RefreshTokenStoreError
    from advocu.mcp_auth import build_advocu_auth

    _set_google_env(monkeypatch, tmp_path)
    now = [float(int(time.time()))]
    clock = lambda: now[0]  # noqa: E731
    store = InMemoryRefreshTokenStore(clock=clock)
    stub = _StubGoogle()
    verifier, challenge = _pkce_pair()
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"

    app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=store,
        clock=clock,
    )

    with TestClient(app, base_url=_TEST_BASE_URL) as http:
        reg = http.post(
            "/register",
            json={
                "client_name": "Public Rotating",
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "none",
            },
        ).json()
        _, _, cb, _ = stub.approve_and_callback(
            http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        tok1 = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb.headers["location"]).query)["code"][0],
                "redirect_uri": redirect_uri,
                "client_id": reg["client_id"],
                "code_verifier": verifier,
            },
        ).json()
        rt1 = tok1["refresh_token"]

        # First rotation: rt1 -> rt2
        r2 = http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": reg["client_id"]},
        )
        assert r2.status_code == 200, r2.text
        rt2 = r2.json()["refresh_token"]
        assert rt2 != rt1

        # Concurrent retry of rt1 within the 60s grace window succeeds without revoking
        now[0] += 10
        grace = http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": reg["client_id"]},
        )
        assert grace.status_code == 200, grace.text

        # Presenting rt1 after the 60s grace window revokes the entire family (rt2 also fails)
        now[0] += 61
        replay = http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": reg["client_id"]},
        )
        assert replay.status_code == 400
        assert replay.json()["error"] == "invalid_grant"

        victim = http.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": rt2, "client_id": reg["client_id"]},
        )
        assert victim.status_code == 400
        assert victim.json()["error"] == "invalid_grant"

    # Store outage fails closed with HTTP 503 temporarily_unavailable
    class _BrokenStore(RefreshTokenStore):
        reuse_grace_seconds = 60

        async def create_family(self, **kwargs):
            raise RefreshTokenStoreError("store unreachable")

        async def rotate_family(self, **kwargs):
            raise RefreshTokenStoreError("store unreachable")

        async def revoke_family(self, **kwargs):
            raise RefreshTokenStoreError("store unreachable")

    outage_app = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=_BrokenStore(),
    )
    with TestClient(outage_app, base_url=_TEST_BASE_URL) as http:
        reg = http.post(
            "/register",
            json={
                "client_name": "Outage Client",
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "none",
            },
        ).json()
        _, _, cb, _ = stub.approve_and_callback(
            http, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        outage = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb.headers["location"]).query)["code"][0],
                "redirect_uri": redirect_uri,
                "client_id": reg["client_id"],
                "code_verifier": verifier,
            },
        )
        assert outage.status_code == 503
        assert outage.json()["error"] == "temporarily_unavailable"

    # Refresh store config defaults, Cloud Run K_SERVICE warning, Firestore defaults, and validation
    with caplog.at_level(logging.WARNING, logger="advocu"):
        caplog.clear()
        local_auth = build_advocu_auth()
        assert isinstance(local_auth.refresh_store, InMemoryRefreshTokenStore)
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" not in caplog.text

        monkeypatch.setenv("K_SERVICE", "advocu-mcp")
        build_advocu_auth()
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" in caplog.text

        caplog.clear()
        monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "firestore")
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fallback-project-123")
        fs_auth = build_advocu_auth()
        assert isinstance(fs_auth.refresh_store, FirestoreRefreshTokenStore)
        assert fs_auth.refresh_store.project_id == "fallback-project-123"
        assert fs_auth.refresh_store.database == "(default)"
        assert fs_auth.refresh_store.collection == "advocu_refresh_families"
        assert "ADVOCU_MCP_REFRESH_STORE=firestore" not in caplog.text

    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)

    monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "stateless")
    with pytest.raises(ValueError, match="public OAuth clients"):
        build_advocu_auth()

    monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "redis")
    with pytest.raises(ValueError, match="ADVOCU_MCP_REFRESH_STORE"):
        build_advocu_auth()

    monkeypatch.setenv("ADVOCU_MCP_REFRESH_STORE", "firestore")
    with pytest.raises(ValueError, match="ADVOCU_MCP_FIRESTORE_PROJECT"):
        build_advocu_auth()

    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fallback-project-123")
    monkeypatch.setenv("ADVOCU_MCP_FIRESTORE_COLLECTION", "bad/collection")
    with pytest.raises(ValueError, match="collection"):
        build_advocu_auth()
    monkeypatch.delenv("ADVOCU_MCP_FIRESTORE_COLLECTION", raising=False)

    # Zero-downtime signing key rotation via ADVOCU_MCP_SIGNING_KEYS
    monkeypatch.delenv("ADVOCU_MCP_REFRESH_STORE", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    new_key = "brand-new-signing-key-with-at-least-32-bytes-of-entropy-9876543210"
    rot_store = InMemoryRefreshTokenStore()
    app_v1 = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=rot_store,
    )
    with TestClient(app_v1, base_url=_TEST_BASE_URL) as http_v1:
        reg = http_v1.post(
            "/register",
            json={"client_name": "Rot", "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none"},
        ).json()
        _, _, cb, _ = stub.approve_and_callback(
            http_v1, client_id=reg["client_id"], redirect_uri=redirect_uri, challenge=challenge
        )
        v1_tokens = http_v1.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": parse_qs(urlparse(cb.headers["location"]).query)["code"][0],
                "redirect_uri": redirect_uri,
                "client_id": reg["client_id"],
                "code_verifier": verifier,
            },
        ).json()

    # Setting both ADVOCU_MCP_SIGNING_KEY and ADVOCU_MCP_SIGNING_KEYS fails fast
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEYS", f"{new_key},{_TEST_SIGNING_KEY}")
    with pytest.raises(ValueError, match="SIGNING_KEY"):
        build_advocu_auth()

    monkeypatch.delenv("ADVOCU_MCP_SIGNING_KEY", raising=False)
    app_v2 = mcp_server.create_http_app(
        host="0.0.0.0",
        auth="google",
        verify_google_id_token=stub.verify_id_token,
        google_transport=stub.transport(),
        refresh_store=rot_store,
    )
    with TestClient(app_v2, base_url=_TEST_BASE_URL) as http_v2:
        with respx.mock:
            respx.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
                return_value=httpx.Response(200, json={"content": []})
            )
            still_ok = http_v2.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {v1_tokens['access_token']}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json=_mcp_tool_call_body("account_status", {"verify": True}),
            )
            assert still_ok.status_code == 200
        ref_v2 = http_v2.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": v1_tokens["refresh_token"],
                "client_id": reg["client_id"],
            },
        )
        assert ref_v2.status_code == 200, ref_v2.text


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
        "ADVOCU_MCP_SIGNING_KEYS",
        "ADVOCU_MCP_ALLOWED_EMAILS",
    ):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValueError, match="ADVOCU_MCP_"):
        mcp_server.create_http_app(host="0.0.0.0", auth="google")

    _set_google_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEY", "too-short")
    with pytest.raises(ValueError, match="32"):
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
