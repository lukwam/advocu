"""Client tests running every operation against both AdvocuClient and AsyncAdvocuClient."""

import asyncio
import datetime
import json

import httpx
import pytest
import respx

from advocu import AdvocuAuthenticationError
from advocu import AdvocuClient
from advocu import AdvocuNotFoundError
from advocu import AsyncAdvocuClient
from advocu import ContentCreationWrite
from advocu import StoriesWrite
from advocu import WritableActivityType
from tests.conftest import sample_activity_payload

BASE = "https://api.advocu.com/personal-api/v1/gde"


class _DualClient:
    """Adapter that runs either AdvocuClient or AsyncAdvocuClient transparently."""

    def __init__(self, async_mode: bool, **kwargs):
        self.async_mode = async_mode
        kwargs.setdefault("token", "test-token")
        kwargs.setdefault("rate_limit", None)
        self.client = AsyncAdvocuClient(**kwargs) if async_mode else AdvocuClient(**kwargs)

    def call(self, method: str, *args, **kwargs):
        fn = getattr(self.client, method)
        if self.async_mode:
            return asyncio.run(fn(*args, **kwargs))
        return fn(*args, **kwargs)

    def close(self):
        if self.async_mode:
            asyncio.run(self.client.aclose())
        else:
            self.client.close()


@pytest.fixture(params=[False, True], ids=["sync", "async"])
def dual(request):
    adapter = _DualClient(request.param)
    yield adapter
    adapter.close()


@respx.mock
def test_activities_page_and_pagination(dual):
    p0 = [sample_activity_payload("content-creation", f"a{i}") for i in range(2)]
    p1 = [sample_activity_payload("public-speaking", "a2", archiveDate="2026-12-15T00:00:00Z")]

    def handler(request: httpx.Request):
        page = int(request.url.params["page"])
        assert request.headers["Authorization"] == "Bearer test-token"
        return httpx.Response(200, json={"content": p0 if page == 0 else p1})

    route = respx.get(f"{BASE}/activities").mock(side_effect=handler)

    all_items = dual.call(
        "activities",
        from_date=datetime.date(2026, 1, 1),
        to_date="2026-12-31",
        updated_after=datetime.datetime(2026, 6, 1, 12, 0),
        page_size=2,
    )
    assert [a.activityId for a in all_items] == ["a0", "a1", "a2"]
    assert route.call_count == 2
    first_params = route.calls[0].request.url.params
    assert first_params["from"] == "2026-01-01T00:00:00Z"
    assert first_params["to"] == "2026-12-31T00:00:00Z"
    assert first_params["updatedAfter"] == "2026-06-01T12:00:00Z"

    # Client-side filtering
    only_talks = dual.call("activities", page_size=2, activity_type="public-speaking", include_archived=True)
    assert [a.activityId for a in only_talks] == ["a2"]

    no_archived = dual.call("activities", page_size=2, include_archived=False)
    assert [a.activityId for a in no_archived] == ["a0", "a1"]

    by_tag = dual.call("activities", page_size=2, tag="devfest")
    assert [a.activityId for a in by_tag] == ["a2"]

    capped = dual.call("activities", page_size=2, max_pages=1)
    assert len(capped) == 2


@respx.mock
def test_activity_lookup_found_and_not_found(dual):
    respx.get(f"{BASE}/activities").mock(
        return_value=httpx.Response(200, json={"content": [sample_activity_payload("stories", "story-9")]})
    )
    found = dual.call("activity", "story-9")
    assert found.activityId == "story-9"
    assert found.type_value == "stories"

    with pytest.raises(AdvocuNotFoundError):
        dual.call("activity", "missing-id")


@respx.mock
def test_update_activity_sends_wrapped_data(dual):
    existing_payload = sample_activity_payload("content-creation", "act-42")
    updated_payload = sample_activity_payload("content-creation", "act-42", data={"title": "Updated Title"})
    respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(200, json={"content": [existing_payload]}))
    route = respx.patch(f"{BASE}/activities/act-42").mock(return_value=httpx.Response(200, json=updated_payload))

    res = dual.call("update_activity", "act-42", ContentCreationWrite(title="Updated Title", metrics={"readers": 300}))
    assert res.title == "Updated Title"
    sent = json.loads(route.calls[0].request.content)
    assert sent == {"data": {"title": "Updated Title", "metrics": {"readers": 300}}}

    # Dict with explicit type
    dual.call("update_activity", "act-42", {"title": "Via dict"}, activity_type="content-creation")
    assert json.loads(route.calls[1].request.content) == {"data": {"title": "Via dict"}}

    # Dict without activity_type looks up the activity, validates via WRITE_MODELS, and sends PATCH
    dual.call("update_activity", "act-42", {"private": True, "tags": ["AI"]})
    assert json.loads(route.calls[2].request.content) == {"data": {"private": True, "tags": ["AI"]}}

    # Dict without activity_type rejects unknown fields (caught by WRITE_MODELS)
    with pytest.raises(Exception, match="extra_forbidden"):
        dual.call("update_activity", "act-42", {"notARealField": 123})

    # Dict without activity_type refuses HTML-to-plain-text downgrade unless allowed
    with pytest.raises(ValueError, match="Refusing to overwrite HTML markup"):
        dual.call("update_activity", "act-42", {"description": "Plain replacement"})

    # Typed model with rich-text field ALSO looks up and refuses silent HTML downgrade
    with pytest.raises(ValueError, match="Refusing to overwrite HTML markup"):
        dual.call("update_activity", "act-42", ContentCreationWrite(description="Plain replacement"))

    # Explicit activity_type with rich-text field ALSO looks up and refuses HTML downgrade
    with pytest.raises(ValueError, match="Refusing to overwrite HTML markup"):
        dual.call(
            "update_activity",
            "act-42",
            {"description": "Plain replacement"},
            activity_type="content-creation",
        )

    # Wrong activity_type caught even without rich-text fields or with allow_html_downgrade=True
    with pytest.raises(ValueError, match="does not match"):
        dual.call(
            "update_activity",
            "act-42",
            {"metrics": {"impact": 10}},
            activity_type="stories",
        )
    with pytest.raises(ValueError, match="does not match"):
        dual.call("update_activity", "act-42", StoriesWrite(metrics={"impact": 10}))
    with pytest.raises(ValueError, match="does not match"):
        dual.call(
            "update_activity",
            "act-42",
            {"description": "Plain text"},
            activity_type="stories",
            allow_html_downgrade=True,
        )
    with pytest.raises(ValueError, match="does not match"):
        dual.call(
            "update_activity",
            "act-42",
            {"description": "<p>Valid HTML</p>"},
            activity_type="stories",
        )
    with pytest.raises(ValueError, match="does not match"):
        dual.call("update_activity", "act-42", StoriesWrite(description="<p>Valid HTML</p>"))

    # Missing activity ID with explicit type fails before sending PATCH
    missing_patch = respx.patch(f"{BASE}/activities/missing-id").mock(
        return_value=httpx.Response(200, json=updated_payload)
    )
    with pytest.raises(AdvocuNotFoundError):
        dual.call("update_activity", "missing-id", ContentCreationWrite(metrics={"readers": 1}))
    assert missing_patch.call_count == 0

    # prepare_update validates and returns warnings directly without sending PATCH
    prepared = dual.call(
        "prepare_update",
        "act-42",
        {"title": "Prepared Title", "tags": ["Unknown Tag"]},
    )
    assert prepared.activity_type == WritableActivityType.CONTENT_CREATION
    assert prepared.payload == {"title": "Prepared Title", "tags": ["Unknown Tag"]}
    assert any("Unknown Tag" in w for w in prepared.warnings)

    dual.call(
        "update_activity",
        "act-42",
        {"description": "Plain replacement"},
        allow_html_downgrade=True,
    )
    assert json.loads(route.calls[3].request.content) == {"data": {"description": "Plain replacement"}}


@respx.mock
def test_update_activity_refuses_read_only_types(dual):
    gh = sample_activity_payload("github-repository", "gh-1")
    yt = sample_activity_payload("youtube-video", "yt-1")
    respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(200, json={"content": [gh, yt]}))
    patch_gh = respx.patch(f"{BASE}/activities/gh-1").mock(return_value=httpx.Response(200, json=gh))
    patch_yt = respx.patch(f"{BASE}/activities/yt-1").mock(return_value=httpx.Response(200, json=yt))

    with pytest.raises(ValueError, match="read-only"):
        dual.call("update_activity", "gh-1", {"title": "Cannot update"})
    with pytest.raises(ValueError, match="read-only"):
        dual.call("update_activity", "yt-1", {"title": "Cannot update"})
    # Explicit writable model or activity_type without rich text (or with allow_html_downgrade=True) checks stored type
    with pytest.raises(ValueError, match="read-only"):
        dual.call("update_activity", "yt-1", ContentCreationWrite(metrics={"readers": 1}))
    with pytest.raises(ValueError, match="read-only"):
        dual.call("update_activity", "gh-1", {"metrics": {"readers": 1}}, activity_type="content-creation")
    with pytest.raises(ValueError, match="read-only"):
        dual.call(
            "update_activity",
            "yt-1",
            {"description": "Plain text"},
            activity_type="content-creation",
            allow_html_downgrade=True,
        )

    assert patch_gh.call_count == 0
    assert patch_yt.call_count == 0


@respx.mock
def test_prepare_update_rejects_invalid_or_empty_payload_before_network(dual):
    get_route = respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(200, json={"content": []}))

    with pytest.raises(ValueError, match="no fields"):
        dual.call("prepare_update", "act-1", {})
    with pytest.raises(ValueError, match="no fields"):
        dual.call("prepare_update", "act-1", {"metrics": {"readers": None}})
    with pytest.raises(ValueError, match="no fields"):
        dual.call("prepare_update", "act-1", ContentCreationWrite())
    with pytest.raises(ValueError, match="no fields"):
        dual.call("prepare_update", "act-1", {"metrics": {"readers": None}}, activity_type="content-creation")
    with pytest.raises(Exception, match="extra_forbidden"):
        dual.call("prepare_update", "act-1", {"bogusField": 123}, activity_type="content-creation")

    assert get_route.call_count == 0


@respx.mock
def test_create_draft_and_convenience_methods(dual):
    for t in WritableActivityType:
        respx.post(f"{BASE}/activity-drafts/{t.value}").mock(
            return_value=httpx.Response(201, json={"id": f"draft-{t.value}"})
        )

    # Model directly
    created = dual.call(
        "create_draft",
        ContentCreationWrite(title="My Blog Post", tags=["Cloud - BigQuery"], metrics={"readers": 100}),
    )
    assert created.id == "draft-content-creation"

    # Type + dict
    created2 = dual.call("create_draft", "stories", {"title": "Big Impact", "metrics": {"impact": 500}})
    assert created2.id == "draft-stories"

    # All 7 convenience methods
    assert dual.call("create_content_creation_draft", {"title": "Article 1"}).id == "draft-content-creation"
    assert dual.call("create_interaction_draft", {"title": "Interaction 1"}).id == "draft-interaction-with-googlers"
    assert dual.call("create_mentoring_draft", {"title": "Mentoring 1"}).id == "draft-mentoring"
    assert dual.call("create_product_feedback_draft", {"title": "Feedback 1"}).id == "draft-product-feedback-given"
    assert dual.call("create_public_speaking_draft", {"title": "Talk 1"}).id == "draft-public-speaking"
    assert dual.call("create_story_draft", StoriesWrite(title="Story 1")).id == "draft-stories"
    assert dual.call("create_workshop_draft", {"title": "Workshop 1"}).id == "draft-workshop"


@respx.mock
def test_verify_token(dual):
    route = respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(200, json={"content": []}))
    assert dual.call("verify_token") is True
    assert route.calls[0].request.url.params["size"] == "1"


def test_validation_guards_and_missing_token():
    with pytest.raises(ValueError, match="Invalid community slug"):
        AdvocuClient(token="t", community="../other")

    client = AdvocuClient(token=None)
    assert client.has_token is False
    with pytest.raises(AdvocuAuthenticationError):
        client.activities_page()

    authed = AdvocuClient(token="tok")
    with pytest.raises(ValueError, match="Invalid activity ID"):
        authed.update_activity("../escape", {"title": "Hello"})
    with pytest.raises(ValueError, match="no fields"):
        authed.update_activity("act-1", {}, activity_type="content-creation")
    with pytest.raises(ValueError, match="page must be"):
        authed.activities_page(page=-1)
    with pytest.raises(ValueError, match="size must be"):
        authed.activities_page(size=101)
    with pytest.raises(ValueError, match="does not match"):
        authed.create_draft("stories", ContentCreationWrite(title="Mismatch"))
    authed.close()


@respx.mock
def test_non_gde_community_raw_passthrough_and_filtering():
    import warnings

    docker_base = "https://api.advocu.com/personal-api/v1/docker"
    custom_item = {
        "activityId": "doc-1",
        "type": "resources",
        "data": {"title": "Docker Buildx Guide", "description": "<p>Original HTML</p>"},
        "submissionDate": "2026-12-01T00:00:00Z",
        "updatedDate": "2026-12-02T00:00:00Z",
    }
    respx.get(f"{docker_base}/activities").mock(return_value=httpx.Response(200, json={"content": [custom_item]}))
    post_route = respx.post(f"{docker_base}/activity-drafts/resources").mock(
        return_value=httpx.Response(201, json={"id": "docker-1"})
    )
    patch_route = respx.patch(f"{docker_base}/activities/doc-1").mock(
        return_value=httpx.Response(200, json=custom_item)
    )

    with AdvocuClient(token="tok", community="docker", rate_limit=None) as client:
        # Custom activity type filter works for non-GDE
        found = client.activities(activity_type="resources", query="buildx")
        assert [a.activityId for a in found] == ["doc-1"]

        # Raw passthrough draft emits unvalidated warning, strips None, and converts dates to ISO strings
        prepared = client.prepare_draft(
            "resources",
            {
                "title": "Docker Buildx Deep Dive",
                "activityDate": datetime.date(2026, 12, 1),
                "publishedAt": datetime.datetime(2026, 12, 1, 10, 30, tzinfo=datetime.timezone.utc),
                "dates": [datetime.date(2026, 12, 2)],
                "extra": "ok",
                "empty": None,
            },
        )
        assert prepared.type_value == "resources"
        assert prepared.payload == {
            "title": "Docker Buildx Deep Dive",
            "activityDate": "2026-12-01",
            "publishedAt": "2026-12-01T10:30:00+00:00",
            "dates": ["2026-12-02"],
            "extra": "ok",
        }
        assert any("unvalidated" in w for w in prepared.warnings)

        # Non-JSON-serializable values in non-GDE passthrough raise ValueError (not bare TypeError)
        with pytest.raises(ValueError, match="not JSON-serializable"):
            client.prepare_draft("resources", {"title": "Bad", "opaque": object()})
        with pytest.raises(ValueError, match="not JSON-serializable"):
            client.prepare_update("doc-1", {"opaque": object()}, activity_type="resources")

        # Non-GDE prepare_update also normalizes dates to ISO strings
        upd_date = client.prepare_update(
            "doc-1", {"activityDate": datetime.date(2026, 12, 15)}, activity_type="resources"
        )
        assert upd_date.payload == {"activityDate": "2026-12-15"}

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", UserWarning)
            created = client.create_draft(
                "resources", {"title": "Docker Buildx Deep Dive", "tags": ["Docker Captains"]}
            )
        assert created.id == "docker-1"
        assert any("unvalidated" in str(w.message) for w in caught)
        assert not any("Unknown Advocu" in str(w.message) for w in caught)
        assert post_route.call_count == 1

        # Non-GDE PATCH still protects HTML downgrade and validates type slugs
        with pytest.raises(ValueError, match="Refusing to overwrite HTML markup"):
            client.update_activity("doc-1", {"description": "Plain text"}, activity_type="resources")

        with pytest.raises(ValueError, match="Invalid activity type slug"):
            client.prepare_draft("../escape", {"title": "Bad"})

        with warnings.catch_warnings(record=True) as patch_caught:
            warnings.simplefilter("always", UserWarning)
            client.update_activity("doc-1", {"customField": 42}, activity_type="resources")
        assert patch_route.call_count == 1
        assert json.loads(patch_route.calls[0].request.content) == {"data": {"customField": 42}}
        assert any("unvalidated" in str(w.message) for w in patch_caught)


def test_keyword_search_and_duplicate_detection():
    from advocu import filter_activities
    from advocu import find_possible_duplicates
    from tests.conftest import sample_activity

    items = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
        sample_activity("github-repository", "a3"),
    ]
    assert [a.activityId for a in filter_activities(items, query="firestore")] == ["a1"]
    assert [a.activityId for a in filter_activities(items, query="devfest")] == ["a2"]
    assert [a.activityId for a in filter_activities(items, query="python")] == ["a2", "a3"]
    assert [a.activityId for a in filter_activities(items, query="gde")] == ["a3"]
    assert filter_activities(items, query="nonexistent") == []

    # Normalized URL match (http vs https, www, trailing slash, tracking params stripped)
    by_url = find_possible_duplicates(
        items,
        activity_url="http://www.medium.com/@example/post/?utm_source=twitter&utm_medium=social&fbclid=xyz",
    )
    assert len(by_url) == 1
    assert by_url[0]["id"] == "a1"
    assert "matching_url" in by_url[0]["reasons"]

    # Date lookback window helper
    from advocu.client import duplicate_search_from_date

    assert duplicate_search_from_date("2026-12-01") == "2026-09-02"
    assert duplicate_search_from_date(None) is None
    assert duplicate_search_from_date("bad-date") is None

    # Fuzzy title match
    by_title = find_possible_duplicates(items, title="Building MCP Servers in Python!")
    assert len(by_title) == 1
    assert by_title[0]["id"] == "a2"
    assert "similar_title" in by_title[0]["reasons"]

    # Date + type match without title
    by_date = find_possible_duplicates(items, activity_date="2026-11-01", activity_type="public-speaking")
    assert len(by_date) == 1
    assert "same_date_and_type" in by_date[0]["reasons"]

    assert find_possible_duplicates(items) == []


@respx.mock
def test_hand_built_prepared_objects_are_rejected():
    from dataclasses import FrozenInstanceError

    from advocu import PreparedDraft
    from advocu import PreparedUpdate

    post_route = respx.post(f"{BASE}/activity-drafts/youtube-video").mock(
        return_value=httpx.Response(201, json={"id": "bad"})
    )
    respx.get(f"{BASE}/activities").mock(
        return_value=httpx.Response(200, json={"content": [sample_activity_payload("content-creation", "a1")]})
    )
    patch_route = respx.patch(f"{BASE}/activities/a1").mock(
        return_value=httpx.Response(200, json=sample_activity_payload("content-creation", "a1"))
    )

    hand_draft = PreparedDraft(activity_type="youtube-video", payload={"title": "Bypass"}, warnings=[])
    hand_update = PreparedUpdate(
        activity_id="a1",
        activity_type="github-repository",
        payload={"description": "plain"},
        warnings=[],
    )

    with AdvocuClient(token="tok", rate_limit=None) as gde:
        with pytest.raises(ValueError, match="prepare_draft"):
            gde.create_draft(hand_draft)
        with pytest.raises(ValueError, match="prepare_draft"):
            gde.prepare_draft(hand_draft)
        with pytest.raises(ValueError, match="prepare_update"):
            gde.update_activity("a1", hand_update)

        # PreparedDraft from a non-GDE client cannot be submitted via a GDE client
        docker = AdvocuClient(token="tok", community="docker", rate_limit=None)
        docker_draft = docker.prepare_draft("resources", {"title": "Docker Guide"})
        with pytest.raises(ValueError, match="prepared for community"):
            gde.create_draft(docker_draft)

        # Prepared objects are frozen so fields cannot be tampered with after preparation
        with pytest.raises(FrozenInstanceError):
            docker_draft.activity_type = "youtube-video"  # type: ignore[misc]

        # Mutating payload dict in-place after prepare_* is also rejected
        valid_draft = gde.prepare_draft("content-creation", {"title": "Valid Title", "metrics": {"readers": 10}})
        valid_draft.payload["metrics"] = {"readers": -5}
        with pytest.raises(ValueError, match="modified after prepare_draft"):
            gde.create_draft(valid_draft)

        valid_update = gde.prepare_update("a1", {"title": "Valid Title"}, activity_type="content-creation")
        valid_update.payload["description"] = "plain text bypassing html guard"
        with pytest.raises(ValueError, match="modified after prepare_update"):
            gde.update_activity("a1", valid_update)

    assert post_route.call_count == 0
    assert patch_route.call_count == 0


def test_normalize_activity_type_did_you_mean():
    from advocu.client import normalize_activity_type

    with pytest.raises(ValueError, match=r"Did you mean: 'public-speaking'\?"):
        normalize_activity_type("public-speeking")
