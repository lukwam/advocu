"""Manual, opt-in Advocu API schema & tag drift checker.

NEVER run this script automatically in CI. It has two modes:

1. ``read`` (default, 100% read-only):
   Scans ``GET /activities`` and reports unknown activity types, undocumented
   extra fields on ``Activity`` or ``Activity.data``, and tags missing from
   ``TAGS_ALL`` (for the ``gde`` community).

2. ``probe-drafts`` (writes to live ``POST /activity-drafts/{type}``):
   Sends deliberately invalid draft payloads (multiple guaranteed-invalid
   fields: 1-char title, bad date/URL, negative metric) so Advocu rejects them
   with HTTP 400 and reveals any validation/tag/enum drift.
   Requires ``--confirm-live-post``; without it, runs as a dry-run preview.
   WARNING: if Advocu ever accepts a probe (HTTP 2xx), a real draft is created
   in your account — the script aborts immediately and prints the draft ID so
   you can delete it in the Advocu portal.

Usage::

    python scripts/check_api_drift.py                          # read-only scan
    python scripts/check_api_drift.py --mode probe-drafts      # dry-run preview
    python scripts/check_api_drift.py --mode probe-drafts --confirm-live-post
"""

import argparse
import json
import os
import sys
from collections import defaultdict
from typing import Any

import httpx

from advocu import AdvocuClient
from advocu import WritableActivityType
from advocu.models import GenericActivityData
from advocu.tags import TAGS_ALL_SET
from advocu.tags import TAGS_DRAFT
from advocu.transport import ADVOCU_API_ROOT
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import RateLimiter
from advocu.transport import _scrub_value
from advocu.transport import resolve_base_url

PROBE_METRIC_KEYS: dict[WritableActivityType, str] = {
    WritableActivityType.CONTENT_CREATION: "readers",
    WritableActivityType.INTERACTION_WITH_GOOGLERS: "timeSpent",
    WritableActivityType.MENTORING: "attendees",
    WritableActivityType.PRODUCT_FEEDBACK_GIVEN: "timeSpent",
    WritableActivityType.PUBLIC_SPEAKING: "attendees",
    WritableActivityType.STORIES: "impact",
    WritableActivityType.WORKSHOP: "attendees",
}


def resolve_credentials(community_arg: str | None) -> tuple[str | None, str]:
    """Resolve token and community from env or saved advocu profile."""
    token = os.environ.get("ADVOCU_TOKEN")
    community = community_arg or os.environ.get("ADVOCU_COMMUNITY")
    if not token or not community:
        try:
            from advocu.cli.config import Config
        except ImportError:
            Config = None
        if Config is not None:
            cfg = Config()
            profile = os.environ.get("ADVOCU_PROFILE") or cfg.active_profile
            if not token:
                token = cfg.get(profile, "token")
            if not community:
                community = cfg.get(profile, "community")
    return token, community or DEFAULT_COMMUNITY


def check_read_drift(client: AdvocuClient) -> dict[str, Any]:
    """Scan GET /activities (read-only) for undocumented fields, types, or tags."""
    activities = client.activities()
    unknown_types: set[str] = set()
    extra_top_fields: set[str] = set()
    extra_data_fields: dict[str, set[str]] = defaultdict(set)
    unknown_tags: set[str] = set()

    check_gde_tags = client.community.lower() == DEFAULT_COMMUNITY
    for item in activities:
        if isinstance(item.data, GenericActivityData):
            unknown_types.add(item.type_value)
        if item.model_extra:
            extra_top_fields.update(item.model_extra.keys())
        if item.data.model_extra:
            extra_data_fields[item.type_value].update(item.data.model_extra.keys())
        if check_gde_tags:
            for tag in item.tags:
                if tag not in TAGS_ALL_SET and tag.strip() not in TAGS_ALL_SET:
                    unknown_tags.add(tag)

    return {
        "mode": "read",
        "community": client.community,
        "activities_scanned": len(activities),
        "unknown_activity_types": sorted(unknown_types),
        "undocumented_top_level_fields": sorted(extra_top_fields),
        "undocumented_data_fields": {k: sorted(v) for k, v in sorted(extra_data_fields.items())},
        "unknown_tags": sorted(unknown_tags),
    }


def build_draft_probes(
    types: list[WritableActivityType],
    *,
    probe_tags: list[str] | None = None,
) -> list[tuple[WritableActivityType, dict[str, Any]]]:
    """Build deliberately invalid probe payloads (3 simultaneous violations each)."""
    tags_to_send = probe_tags if probe_tags is not None else list(TAGS_DRAFT)
    probes: list[tuple[WritableActivityType, dict[str, Any]]] = []
    for act_type in types:
        metric_key = PROBE_METRIC_KEYS[act_type]
        payload: dict[str, Any] = {
            "title": "x",  # violates minLength 3
            "metrics": {metric_key: -1},  # violates minimum 1
            "tags": tags_to_send,
        }
        if act_type == WritableActivityType.STORIES:
            payload["activityUrl"] = "not-a-valid-url"  # violates URL pattern
        else:
            payload["activityDate"] = "not-a-date"  # violates YYYY-MM-DD pattern
        probes.append((act_type, payload))
    return probes


def run_draft_probes(
    *,
    token: str,
    community: str,
    types: list[WritableActivityType],
    probe_tags: list[str] | None = None,
    confirm_live_post: bool = False,
    base_url: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Run (or preview) deliberately invalid POST /activity-drafts/{type} probes."""
    resolved_base = (base_url or resolve_base_url() or f"{ADVOCU_API_ROOT}/{community}").rstrip("/")
    probes = build_draft_probes(types, probe_tags=probe_tags)

    if not confirm_live_post:
        return {
            "mode": "probe-drafts",
            "dry_run": True,
            "community": community,
            "note": "No HTTP requests sent. Re-run with --confirm-live-post to execute live probes.",
            "probes": [
                {"type": t.value, "url": f"{resolved_base}/activity-drafts/{t.value}", "payload": p} for t, p in probes
            ],
        }

    limiter = RateLimiter()
    owns_client = http_client is None
    http = http_client or httpx.Client(timeout=30, follow_redirects=False)
    results: list[dict[str, Any]] = []
    aborted = False
    try:
        for act_type, payload in probes:
            limiter.acquire_sync()
            url = f"{resolved_base}/activity-drafts/{act_type.value}"
            response = http.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=payload,
            )
            try:
                body: Any = _scrub_value(response.json(), token)
            except ValueError:
                body = _scrub_value(response.text[:2000], token)

            entry = {"type": act_type.value, "status": response.status_code, "body": body}
            results.append(entry)

            if 200 <= response.status_code < 300:
                aborted = True
                entry["warning"] = (
                    "UNEXPECTED 2xx! Advocu accepted a deliberately invalid probe and created a real draft. "
                    "Aborting immediately — please delete this draft in the Advocu portal."
                )
                break
    finally:
        if owns_client:
            http.close()

    return {
        "mode": "probe-drafts",
        "dry_run": False,
        "community": community,
        "aborted_on_unexpected_2xx": aborted,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manual Advocu API schema & tag drift checker.")
    parser.add_argument(
        "--mode",
        choices=("read", "probe-drafts"),
        default="read",
        help="read (default, 100%% read-only GET /activities scan) or probe-drafts (invalid POST probes).",
    )
    parser.add_argument("--community", default=None, help="Community slug (default: env/profile or gde).")
    parser.add_argument(
        "--type",
        dest="types",
        action="append",
        choices=[t.value for t in WritableActivityType],
        help="Specific writable type(s) to probe (default: all 7).",
    )
    parser.add_argument(
        "--probe-tag",
        dest="probe_tags",
        action="append",
        help="Specific tag(s) to include in probe-drafts instead of all TAGS_DRAFT.",
    )
    parser.add_argument(
        "--confirm-live-post",
        action="store_true",
        help="Required to actually send live POSTs in --mode probe-drafts.",
    )
    args = parser.parse_args(argv)

    token, community = resolve_credentials(args.community)
    if args.mode == "read":
        if not token:
            print("Error: set ADVOCU_TOKEN or run `advocu auth login` first.", file=sys.stderr)
            return 1
        with AdvocuClient(token=token, community=community, base_url=resolve_base_url()) as client:
            report = check_read_drift(client)
        print(json.dumps(report, indent=2))
        return 0

    selected = [WritableActivityType(t) for t in args.types] if args.types else list(WritableActivityType)
    if args.confirm_live_post and not token:
        print("Error: set ADVOCU_TOKEN or run `advocu auth login` first.", file=sys.stderr)
        return 1

    report = run_draft_probes(
        token=token or "",
        community=community,
        types=selected,
        probe_tags=args.probe_tags,
        confirm_live_post=args.confirm_live_post,
    )
    print(json.dumps(report, indent=2))
    return 2 if report.get("aborted_on_unexpected_2xx") else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
