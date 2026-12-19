"""Parse tests against trimmed placeholder fixtures for every Advocu activity type."""

import json
from pathlib import Path

import pytest

from advocu import views
from advocu.models import READ_DATA_MODELS
from advocu.models import Activity
from advocu.models import ActivityPage
from advocu.models import ActivityType
from advocu.models import parse

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "activities"


def test_every_activity_type_has_a_fixture():
    present = {p.stem for p in FIXTURES_DIR.glob("*.json")}
    expected = {t.value for t in ActivityType}
    assert present == expected


@pytest.mark.parametrize("activity_type", [t.value for t in ActivityType])
def test_parse_activity_fixture(activity_type: str):
    raw = json.loads((FIXTURES_DIR / f"{activity_type}.json").read_text(encoding="utf-8"))
    activity = parse(Activity, raw)
    assert activity.type_value == activity_type
    assert isinstance(activity.data, READ_DATA_MODELS[activity_type])
    assert activity.title
    assert activity.primary_metric is not None

    detail = views.activity_detail(activity)
    assert detail["id"] == activity.activityId
    assert detail["type"] == activity_type
    assert "rich_text_fields" in detail
    # Raw rich text is preserved by default when present
    if "description" in raw["data"]:
        assert detail["data"]["description"] == raw["data"]["description"]


def test_parse_page_of_all_fixtures():
    content = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURES_DIR.glob("*.json"))]
    page = parse(ActivityPage, {"content": content}, page=0, size=10)
    assert len(page.content) == 9
    assert page.has_more is False
