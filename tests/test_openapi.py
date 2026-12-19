"""Validate that docs/openapi.yaml stays in sync with the library's models and endpoints."""

from pathlib import Path

import yaml

from advocu.models import ActivityType
from advocu.models import WritableActivityType

OPENAPI_PATH = Path(__file__).parent.parent / "docs" / "openapi.yaml"


def test_openapi_spec_covers_all_endpoints_and_activity_types():
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0"
    paths = spec["paths"]
    assert "/activities" in paths and "get" in paths["/activities"]
    assert "/activities/{activityId}" in paths and "patch" in paths["/activities/{activityId}"]

    for writable in WritableActivityType:
        draft_path = f"/activity-drafts/{writable.value}"
        assert draft_path in paths and "post" in paths[draft_path], draft_path

    schemas = spec["components"]["schemas"]
    assert set(schemas["ActivityType"]["enum"]) == {t.value for t in ActivityType}
