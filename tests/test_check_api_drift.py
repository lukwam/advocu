"""Offline unit tests for scripts/check_api_drift.py."""

import importlib.util
from pathlib import Path

import httpx
import respx

from advocu import AdvocuClient
from advocu import WritableActivityType
from tests.conftest import sample_activity_payload

SCRIPT_PATH = Path(__file__).parent.parent / "scripts" / "check_api_drift.py"
_SPEC = importlib.util.spec_from_file_location("check_api_drift", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
drift = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(drift)

BASE = "https://api.advocu.com/personal-api/v1/gde"


@respx.mock
def test_check_read_drift_detects_extra_fields_unknown_types_and_tags():
    normal = sample_activity_payload("content-creation", "a1")
    normal["undocumentedTop"] = "hello"
    normal["data"]["undocumentedData"] = 42
    normal["data"]["tags"] = ["AI", "Brand New Tag 2027"]

    future = {
        "activityId": "a2",
        "type": "podcast-guest",
        "data": {"title": "New Type"},
        "submissionDate": "2026-12-01T00:00:00Z",
        "updatedDate": "2026-12-01T00:00:00Z",
    }
    respx.get(f"{BASE}/activities").mock(return_value=httpx.Response(200, json={"content": [normal, future]}))

    with AdvocuClient(token="tok", rate_limit=None) as client:
        report = drift.check_read_drift(client)

    assert report["activities_scanned"] == 2
    assert report["unknown_activity_types"] == ["podcast-guest"]
    assert report["undocumented_top_level_fields"] == ["undocumentedTop"]
    assert report["undocumented_data_fields"] == {"content-creation": ["undocumentedData"]}
    assert report["unknown_tags"] == ["Brand New Tag 2027"]


@respx.mock
def test_probe_drafts_dry_run_sends_nothing():
    route = respx.post(f"{BASE}/activity-drafts/content-creation").mock(return_value=httpx.Response(400))
    report = drift.run_draft_probes(
        token="secret-tok-123",
        community="gde",
        types=[WritableActivityType.CONTENT_CREATION],
        confirm_live_post=False,
    )
    assert report["dry_run"] is True
    assert route.call_count == 0
    assert report["probes"][0]["payload"]["title"] == "x"


@respx.mock
def test_probe_drafts_handles_400_scrubs_token_and_aborts_on_2xx():
    r1 = respx.post(f"{BASE}/activity-drafts/content-creation").mock(
        return_value=httpx.Response(400, json={"message": "invalid (secret-tok-123)"})
    )
    r2 = respx.post(f"{BASE}/activity-drafts/stories").mock(
        return_value=httpx.Response(201, json={"id": "accidental-draft-9"})
    )
    r3 = respx.post(f"{BASE}/activity-drafts/workshop").mock(return_value=httpx.Response(400))

    report = drift.run_draft_probes(
        token="secret-tok-123",
        community="gde",
        types=[
            WritableActivityType.CONTENT_CREATION,
            WritableActivityType.STORIES,
            WritableActivityType.WORKSHOP,
        ],
        probe_tags=["AI"],
        confirm_live_post=True,
    )
    assert r1.call_count == 1
    assert r2.call_count == 1
    assert r3.call_count == 0  # aborted before third probe!
    assert report["aborted_on_unexpected_2xx"] is True
    assert "secret-tok-123" not in str(report)
    assert report["results"][1]["body"] == {"id": "accidental-draft-9"}
    assert "UNEXPECTED 2xx" in report["results"][1]["warning"]
