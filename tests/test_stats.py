"""Tests for advocu.stats."""

from advocu.stats import summarize_activities
from tests.conftest import sample_activity


def test_summarize_activities():
    items = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
        sample_activity("interaction-with-googlers", "a3", archiveDate="2026-12-10T00:00:00Z"),
        sample_activity("github-repository", "a4"),
        sample_activity("youtube-video", "a5"),
    ]
    stats = summarize_activities(items)
    assert stats.total == 5
    assert stats.active == 4
    assert stats.archived == 1
    assert stats.private == 1
    assert stats.public == 2
    assert stats.by_type["content-creation"] == 1
    assert stats.by_type["public-speaking"] == 1
    assert stats.metrics["readers"] == 250
    assert stats.metrics["attendees"] == 120
    assert stats.metrics["in_person_attendees"] == 80
    assert stats.metrics["time_spent_minutes"] == 60
    assert stats.metrics["stars"] == 42
    assert stats.metrics["views"] == 5000
    assert stats.earliest_activity_date == "2026-07-01"
    assert stats.latest_activity_date == "2026-12-18"
    assert stats.by_year == {"2026": 5}


def test_summarize_empty():
    stats = summarize_activities([])
    assert stats.total == 0
    assert stats.earliest_activity_date is None
    assert stats.metrics == {}
