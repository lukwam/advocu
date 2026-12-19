"""Plain JSON-compatible data views shared by the advocu CLI and MCP server."""

import re
from dataclasses import asdict
from typing import Any

from advocu.models import Activity
from advocu.stats import ActivityStats

RICH_TEXT_FIELDS: tuple[str, ...] = (
    "description",
    "additionalInfo",
    "whyIsSignificant",
    "productDescription",
    "additionalLinks",
)

#: Both camelCase and snake_case keys that map to Advocu rich-text fields.
RICH_TEXT_INPUT_KEYS: frozenset[str] = frozenset(
    {
        *RICH_TEXT_FIELDS,
        "additional_info",
        "why_is_significant",
        "product_description",
        "additional_links",
    }
)

_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>")


def has_html_markup(text: str | None) -> bool:
    """Return True if ``text`` appears to contain HTML tags."""
    return bool(text and _HTML_TAG_RE.search(text))


def html_rich_text_fields(activity: Activity) -> list[str]:
    """Return the names of rich-text fields on ``activity`` whose stored value contains HTML."""
    found: list[str] = []
    for field_name in RICH_TEXT_FIELDS:
        raw = getattr(activity.data, field_name, None)
        if isinstance(raw, str) and has_html_markup(raw):
            found.append(field_name)
    return found


def find_html_downgrades(activity: Activity, payload: dict[str, Any]) -> list[str]:
    """Return rich-text field names where ``payload`` would replace stored HTML with plain text."""
    downgraded: list[str] = []
    for field_name in RICH_TEXT_FIELDS:
        if field_name not in payload:
            continue
        new_val = payload[field_name]
        existing = getattr(activity.data, field_name, None)
        if isinstance(existing, str) and has_html_markup(existing):
            if isinstance(new_val, str) and not has_html_markup(new_val):
                downgraded.append(field_name)
    return downgraded


def activity_summary(activity: Activity) -> dict[str, Any]:
    """Return a compact, flat summary dict for one activity."""
    metric = activity.primary_metric
    row: dict[str, Any] = {
        "id": activity.activityId,
        "type": activity.type_value,
        "date": activity.activity_date or activity.submissionDate.date().isoformat(),
        "title": activity.title or "",
        "metric": f"{metric[1]} {metric[0]}" if metric else None,
        "tags": activity.tags,
        "url": activity.activity_url,
        "private": activity.is_private,
        "archived": activity.is_archived,
        "submitted": activity.submissionDate.isoformat(),
        "updated": activity.updatedDate.isoformat(),
    }
    return row


def activity_detail(activity: Activity, *, include_raw_rich_text: bool = True) -> dict[str, Any]:
    """Return full structured details for one activity.

    By default, both the raw rich-text fields (which may contain HTML) and their
    ``*_plain_text`` twins are preserved, and ``rich_text_fields`` lists any
    fields whose stored value contains HTML markup. Set
    ``include_raw_rich_text=False`` to replace rich-text fields with their
    plain-text twins for compact display.
    """
    data = activity.data.model_dump(mode="json", by_alias=True, exclude_none=True)
    rich_fields = html_rich_text_fields(activity)
    if not include_raw_rich_text:
        for base_field in RICH_TEXT_FIELDS:
            plain_key = f"{base_field}_plain_text"
            if plain_key in data:
                data[base_field] = data.pop(plain_key)
    result: dict[str, Any] = {
        "id": activity.activityId,
        "type": activity.type_value,
        "writable": activity.is_writable,
        "rich_text_fields": rich_fields,
        "submissionDate": activity.submissionDate.isoformat(),
        "updatedDate": activity.updatedDate.isoformat(),
        "data": data,
    }
    if activity.archiveDate is not None:
        result["archiveDate"] = activity.archiveDate.isoformat()
    return result


def stats_view(stats: ActivityStats) -> dict[str, Any]:
    """Return a JSON-compatible representation of ``ActivityStats``."""
    return asdict(stats)
