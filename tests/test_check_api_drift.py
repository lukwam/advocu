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

    assert report["drift_detected"] is True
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
    # Includes enum probes alongside tag probe
    assert any(p["kind"] == "enum" for p in report["probes"])


@respx.mock
def test_probe_drafts_maps_rejected_tags_and_enums_and_scrubs_token():
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        if '"tags"' in body:
            return httpx.Response(
                400,
                json={"errors": ["#/tags/1: invalid enum value (echo secret-tok-123)"]},
            )
        if '"Newsletters"' in body:
            return httpx.Response(400, json={"errors": ["#/contentType: Newsletters is not allowed"]})
        return httpx.Response(400, json={"errors": ["#/title: minLength 3"]})

    respx.post(f"{BASE}/activity-drafts/content-creation").mock(side_effect=handler)
    report = drift.run_draft_probes(
        token="secret-tok-123",
        community="gde",
        types=[WritableActivityType.CONTENT_CREATION],
        probe_tags=["AI", "Deprecated Tag"],
        include_enums=True,
        confirm_live_post=True,
    )
    assert report["drift_detected"] is True
    assert report["aborted_on_unexpected_2xx"] is False
    assert report["rejected_tags"] == ["Deprecated Tag"]
    assert report["rejected_enums"] == [{"type": "content-creation", "field": "contentType", "value": "Newsletters"}]
    assert "secret-tok-123" not in str(report)


@respx.mock
def test_probe_drafts_aborts_on_unexpected_2xx_and_exit_codes(monkeypatch):
    monkeypatch.setenv("ADVOCU_TOKEN", "secret-tok-123")
    r1 = respx.post(f"{BASE}/activity-drafts/content-creation").mock(
        return_value=httpx.Response(400, json={"errors": ["#/title: too short"]})
    )
    r2 = respx.post(f"{BASE}/activity-drafts/stories").mock(
        return_value=httpx.Response(201, json={"id": "accidental-draft-9"})
    )
    r3 = respx.post(f"{BASE}/activity-drafts/workshop").mock(return_value=httpx.Response(400))

    code = drift.main(
        [
            "--mode",
            "probe-drafts",
            "--type",
            "content-creation",
            "--type",
            "stories",
            "--type",
            "workshop",
            "--probe-tag",
            "AI",
            "--no-enums",
            "--confirm-live-post",
        ]
    )
    assert code == 2
    assert r1.call_count == 1
    assert r2.call_count == 1
    assert r3.call_count == 0


def test_enum_regex_matches_bare_quoted_and_pointer_forms():
    probe = {
        "kind": "enum",
        "type": WritableActivityType.CONTENT_CREATION,
        "field": "contentType",
        "value": "Newsletters",
    }
    for msg in (
        "#/contentType: invalid enum",
        "'contentType' must be one of ...",
        '"contentType" must be one of ...',
        "contentType: must be one of ...",
    ):
        res = drift.analyze_probe_response(probe, 400, {"errors": [msg]})
        assert res["rejected_enum"] == {
            "type": "content-creation",
            "field": "contentType",
            "value": "Newsletters",
        }, msg

    # Substring field name should not falsely match
    non_match = drift.analyze_probe_response(probe, 400, {"errors": ["mycontentType: invalid"]})
    assert non_match["rejected_enum"] is None


@respx.mock
def test_probe_drafts_rate_limit_and_auth_exit_3_not_drift(monkeypatch, capsys):
    monkeypatch.setenv("ADVOCU_TOKEN", "secret-tok-123")
    r1 = respx.post(f"{BASE}/activity-drafts/content-creation").mock(
        return_value=httpx.Response(429, json={"error": "rate limit exceeded"})
    )
    r2 = respx.post(f"{BASE}/activity-drafts/stories").mock(
        return_value=httpx.Response(400, json={"errors": ["#/title: too short"]})
    )

    code = drift.main(
        [
            "--mode",
            "probe-drafts",
            "--type",
            "content-creation",
            "--type",
            "stories",
            "--probe-tag",
            "AI",
            "--no-enums",
            "--confirm-live-post",
        ]
    )
    captured = capsys.readouterr()
    assert code == 3
    assert "Sending 2 live POST probe(s)" in captured.err
    assert '"incomplete": true' in captured.out
    assert '"drift_detected": false' in captured.out
    assert r1.call_count == 1
    assert r2.call_count == 0
