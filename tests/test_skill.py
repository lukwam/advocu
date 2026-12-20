"""Validate that skills/advocu/SKILL.md has valid Agent Skills frontmatter and stays in sync."""

from pathlib import Path

import yaml

from advocu.models import ActivityType
from advocu.models import WritableActivityType

SKILL_PATH = Path(__file__).parent.parent / "skills" / "advocu" / "SKILL.md"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    _, fm_raw, body = text.split("---\n", 2)
    meta = yaml.safe_load(fm_raw)
    assert isinstance(meta, dict)
    return meta, body


def test_advocu_skill_frontmatter_and_coverage():
    text = SKILL_PATH.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(text)

    assert meta["name"] == "advocu"
    assert isinstance(meta["description"], str) and len(meta["description"].strip()) >= 30

    # Every activity type (7 writable + 2 read-only) is explicitly covered.
    for activity_type in ActivityType:
        assert f"`{activity_type.value}`" in body, f"Missing activity type {activity_type.value} in SKILL.md"
    for writable in WritableActivityType:
        assert f"`{writable.value}`" in body

    # Key safety, reporting, and troubleshooting elements are present.
    assert "dry_run=true" in body
    assert "allow_html_downgrade" in body
    assert "find_duplicate_activities" in body
    assert "activity_stats" in body
    assert "gh issue create --repo lukwam/advocu" in body
    assert "ADVOCU_TOKEN" in body
