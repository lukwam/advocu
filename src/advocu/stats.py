"""Summary statistics computed from Advocu activities."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field

from advocu.models import Activity


@dataclass
class ActivityStats:
    """Aggregated counts and metrics across a collection of Advocu activities."""

    total: int = 0
    active: int = 0
    archived: int = 0
    private: int = 0
    public: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    by_year: dict[str, int] = field(default_factory=dict)
    by_tag: dict[str, int] = field(default_factory=dict)
    metrics: dict[str, int] = field(default_factory=dict)
    earliest_activity_date: str | None = None
    latest_activity_date: str | None = None


def summarize_activities(activities: Iterable[Activity]) -> ActivityStats:
    """Compute counts by type, year, tag and summed metrics for ``activities``."""
    items = list(activities)
    by_type: Counter[str] = Counter()
    by_year: Counter[str] = Counter()
    by_tag: Counter[str] = Counter()
    metrics: Counter[str] = Counter()

    archived = 0
    private = 0
    public = 0
    dates: list[str] = []

    for item in items:
        by_type[item.type_value] += 1
        if item.is_archived:
            archived += 1
        if item.is_private is True:
            private += 1
        elif item.is_private is False:
            public += 1

        date_str = item.activity_date or item.submissionDate.date().isoformat()
        if date_str:
            dates.append(date_str)
            if len(date_str) >= 4:
                by_year[date_str[:4]] += 1

        for tag in item.tags:
            by_tag[tag.strip()] += 1

        data = item.data
        m = getattr(data, "metrics", None)
        if m is not None:
            for field_name, out_name in (
                ("readers", "readers"),
                ("attendees", "attendees"),
                ("timeSpent", "time_spent_minutes"),
                ("impact", "impact"),
                ("views", "views"),
                ("likes", "likes"),
                ("comments", "comments"),
                ("stars", "stars"),
                ("forks", "forks"),
                ("watching", "watching"),
            ):
                val = getattr(m, field_name, None)
                if isinstance(val, int):
                    metrics[out_name] += val
        in_person = getattr(data, "inPersonAttendees", None)
        if isinstance(in_person, int):
            metrics["in_person_attendees"] += in_person

    return ActivityStats(
        total=len(items),
        active=len(items) - archived,
        archived=archived,
        private=private,
        public=public,
        by_type=dict(by_type.most_common()),
        by_year=dict(sorted(by_year.items())),
        by_tag=dict(by_tag.most_common()),
        metrics={k: v for k, v in sorted(metrics.items()) if v > 0},
        earliest_activity_date=min(dates) if dates else None,
        latest_activity_date=max(dates) if dates else None,
    )
