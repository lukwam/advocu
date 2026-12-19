"""Manual, opt-in Advocu API schema & tag drift checker.

NEVER run this script automatically in CI. It has two modes:

1. ``read`` (default, 100% read-only):
   Scans ``GET /activities`` and reports unknown activity types, undocumented
   extra fields on ``Activity`` or ``Activity.data``, and tags missing from
   ``TAGS_ALL`` (for the ``gde`` community). Exits 1 if drift is detected.

2. ``probe-drafts`` (writes to live ``POST /activity-drafts/{type}``):
   Sends deliberately invalid draft payloads (multiple guaranteed-invalid
   fields: 1-char title, bad date/URL, negative metric) plus GDE tags and
   documented enum values so Advocu rejects them with HTTP 400 and reveals
   rejected tags or enum values.
   A full run sends 39 live POSTs (7 type/tag probes + 32 enum probes; 7 POSTs
   with ``--no-enums``). Requires ``--confirm-live-post``; without it, runs as
   a dry-run preview.

Exit codes:
   - ``0``: clean (no drift detected) or dry-run
   - ``1``: schema, tag, or enum drift detected
   - ``2``: unexpected HTTP 2xx in ``probe-drafts`` (aborted immediately)
   - ``3``: incomplete run (missing token, auth 401/403, rate limit 429, 5xx, or network error)

Usage::

    python scripts/check_api_drift.py                          # read-only scan
    python scripts/check_api_drift.py --mode probe-drafts      # dry-run preview
    python scripts/check_api_drift.py --mode probe-drafts --confirm-live-post
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from enum import Enum
from typing import Any

import httpx

from advocu import AdvocuClient
from advocu import AdvocuError
from advocu import ContentType
from advocu import EventFormat
from advocu import InteractionFormat
from advocu import InteractionType
from advocu import ProductFeedbackContentType
from advocu import SignificanceType
from advocu import WritableActivityType
from advocu.models import GenericActivityData
from advocu.tags import TAGS_ALL_SET
from advocu.tags import TAGS_DRAFT
from advocu.transport import ADVOCU_API_ROOT
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import RateLimiter
from advocu.transport import resolve_base_url
from advocu.transport import scrub_secret

PROBE_METRIC_KEYS: dict[WritableActivityType, str] = {
    WritableActivityType.CONTENT_CREATION: "readers",
    WritableActivityType.INTERACTION_WITH_GOOGLERS: "timeSpent",
    WritableActivityType.MENTORING: "attendees",
    WritableActivityType.PRODUCT_FEEDBACK_GIVEN: "timeSpent",
    WritableActivityType.PUBLIC_SPEAKING: "attendees",
    WritableActivityType.STORIES: "impact",
    WritableActivityType.WORKSHOP: "attendees",
}

ENUM_PROBES: dict[WritableActivityType, list[tuple[str, type[Enum]]]] = {
    WritableActivityType.CONTENT_CREATION: [("contentType", ContentType)],
    WritableActivityType.INTERACTION_WITH_GOOGLERS: [
        ("format", InteractionFormat),
        ("interactionType", InteractionType),
    ],
    WritableActivityType.PRODUCT_FEEDBACK_GIVEN: [("contentType", ProductFeedbackContentType)],
    WritableActivityType.PUBLIC_SPEAKING: [("eventFormat", EventFormat)],
    WritableActivityType.STORIES: [("significanceType", SignificanceType)],
}

_TAG_INDEX_RE = re.compile(r"(?:#/tags/|tags\[|tags\.)(\d+)")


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

    drift_detected = bool(unknown_types or extra_top_fields or extra_data_fields or unknown_tags)
    return {
        "mode": "read",
        "community": client.community,
        "activities_scanned": len(activities),
        "drift_detected": drift_detected,
        "unknown_activity_types": sorted(unknown_types),
        "undocumented_top_level_fields": sorted(extra_top_fields),
        "undocumented_data_fields": {k: sorted(v) for k, v in sorted(extra_data_fields.items())},
        "unknown_tags": sorted(unknown_tags),
    }


def _base_invalid_payload(act_type: WritableActivityType) -> dict[str, Any]:
    """Build a payload with 3 simultaneous guaranteed-invalid fields."""
    metric_key = PROBE_METRIC_KEYS[act_type]
    payload: dict[str, Any] = {
        "title": "x",  # violates minLength 3
        "metrics": {metric_key: -1},  # violates minimum 1
    }
    if act_type == WritableActivityType.STORIES:
        payload["activityUrl"] = "not-a-valid-url"  # violates URL pattern
    else:
        payload["activityDate"] = "not-a-date"  # violates YYYY-MM-DD pattern
    return payload


def build_draft_probes(
    types: list[WritableActivityType],
    *,
    probe_tags: list[str] | None = None,
    include_enums: bool = True,
) -> list[dict[str, Any]]:
    """Build deliberately invalid probe requests for tags and documented enum values."""
    tags_to_send = probe_tags if probe_tags is not None else list(TAGS_DRAFT)
    probes: list[dict[str, Any]] = []
    for idx, act_type in enumerate(types):
        payload = _base_invalid_payload(act_type)
        # Send the full tag list on the first selected type (or whenever tags were explicitly requested).
        if idx == 0 or probe_tags is not None:
            payload["tags"] = tags_to_send
            probes.append({"kind": "tags", "type": act_type, "payload": payload, "tags": tags_to_send})
        else:
            probes.append({"kind": "type", "type": act_type, "payload": payload})

        if include_enums:
            for field_name, enum_cls in ENUM_PROBES.get(act_type, []):
                for member in enum_cls:
                    enum_payload = _base_invalid_payload(act_type)
                    enum_payload[field_name] = member.value
                    probes.append(
                        {
                            "kind": "enum",
                            "type": act_type,
                            "field": field_name,
                            "value": member.value,
                            "payload": enum_payload,
                        }
                    )
    return probes


def _extract_error_strings(body: Any) -> list[str]:
    """Flatten JSON/text error bodies into searchable error strings."""
    if isinstance(body, str):
        return [body]
    if isinstance(body, list):
        out: list[str] = []
        for item in body:
            out.extend(_extract_error_strings(item))
        return out
    if isinstance(body, dict):
        out = []
        for key, value in body.items():
            if isinstance(value, str):
                out.append(f"{key}: {value}")
            else:
                out.extend(_extract_error_strings(value))
        return out
    return []


def analyze_probe_response(probe: dict[str, Any], status: int, body: Any) -> dict[str, Any]:
    """Map Advocu 400/422 validation errors back to rejected tags or enum values."""
    errors = _extract_error_strings(body)
    joined = "\n".join(errors)
    rejected_tags: list[str] = []
    rejected_enum: dict[str, str] | None = None

    if probe["kind"] == "tags":
        sent_tags: list[str] = probe.get("tags", [])
        seen_indices: set[int] = set()
        for match in _TAG_INDEX_RE.finditer(joined):
            idx = int(match.group(1))
            if 0 <= idx < len(sent_tags) and idx not in seen_indices:
                seen_indices.add(idx)
                rejected_tags.append(sent_tags[idx])

    if probe["kind"] == "enum":
        field_name = probe["field"]
        # Match references to the probed enum field (e.g. #/contentType, 'contentType', contentType: ...)
        if re.search(rf"(?:#/|\b){re.escape(field_name)}\b", joined):
            rejected_enum = {"type": probe["type"].value, "field": field_name, "value": probe["value"]}

    return {
        "kind": probe["kind"],
        "type": probe["type"].value,
        "status": status,
        "rejected_tags": rejected_tags,
        "rejected_enum": rejected_enum,
        "body": body,
    }


def run_draft_probes(
    *,
    token: str,
    community: str,
    types: list[WritableActivityType],
    probe_tags: list[str] | None = None,
    include_enums: bool = True,
    confirm_live_post: bool = False,
    base_url: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Run (or preview) deliberately invalid POST /activity-drafts/{type} probes."""
    resolved_base = (base_url or resolve_base_url() or f"{ADVOCU_API_ROOT}/{community}").rstrip("/")
    probes = build_draft_probes(types, probe_tags=probe_tags, include_enums=include_enums)

    if not confirm_live_post:
        return {
            "mode": "probe-drafts",
            "dry_run": True,
            "community": community,
            "probe_count": len(probes),
            "note": "No HTTP requests sent. Re-run with --confirm-live-post to execute live probes.",
            "probes": [
                {
                    "kind": p["kind"],
                    "type": p["type"].value,
                    "url": f"{resolved_base}/activity-drafts/{p['type'].value}",
                    "payload": p["payload"],
                }
                for p in probes
            ],
        }

    print(
        f"Sending {len(probes)} live POST probe(s) to {resolved_base} (aborting immediately on any 2xx)...",
        file=sys.stderr,
    )

    limiter = RateLimiter()
    owns_client = http_client is None
    http = http_client or httpx.Client(timeout=30, follow_redirects=False)
    results: list[dict[str, Any]] = []
    rejected_tags: list[str] = []
    rejected_enums: list[dict[str, str]] = []
    unexpected_statuses: list[dict[str, Any]] = []
    incomplete_statuses: list[dict[str, Any]] = []
    aborted = False
    try:
        for probe in probes:
            limiter.acquire_sync()
            act_type = probe["type"]
            url = f"{resolved_base}/activity-drafts/{act_type.value}"
            try:
                response = http.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json=probe["payload"],
                )
            except httpx.HTTPError as exc:
                incomplete_statuses.append({"type": act_type.value, "error": scrub_secret(str(exc), token)})
                break

            try:
                body: Any = scrub_secret(response.json(), token)
            except ValueError:
                body = scrub_secret(response.text[:2000], token)

            analyzed = analyze_probe_response(probe, response.status_code, body)
            results.append(analyzed)

            if 200 <= response.status_code < 300:
                aborted = True
                analyzed["warning"] = (
                    "UNEXPECTED 2xx! Advocu accepted a deliberately invalid probe and created a real draft. "
                    "Aborting immediately — please delete this draft in the Advocu portal."
                )
                break

            if response.status_code in (401, 403, 429) or response.status_code >= 500:
                incomplete_statuses.append({"type": act_type.value, "status": response.status_code})
                if response.status_code in (401, 403, 429):
                    break
                continue

            if response.status_code not in (400, 422):
                unexpected_statuses.append({"type": act_type.value, "status": response.status_code})

            for tag in analyzed["rejected_tags"]:
                if tag not in rejected_tags:
                    rejected_tags.append(tag)
            if analyzed["rejected_enum"]:
                rejected_enums.append(analyzed["rejected_enum"])
    finally:
        if owns_client:
            http.close()

    drift_detected = bool(rejected_tags or rejected_enums or unexpected_statuses)
    incomplete = bool(incomplete_statuses)
    return {
        "mode": "probe-drafts",
        "dry_run": False,
        "community": community,
        "probe_count": len(probes),
        "drift_detected": drift_detected,
        "incomplete": incomplete,
        "aborted_on_unexpected_2xx": aborted,
        "rejected_tags": rejected_tags,
        "rejected_enums": rejected_enums,
        "unexpected_statuses": unexpected_statuses,
        "incomplete_statuses": incomplete_statuses,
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
        "--no-enums",
        action="store_true",
        help="Skip per-enum-value probes in --mode probe-drafts.",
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
            return 3
        try:
            with AdvocuClient(token=token, community=community, base_url=resolve_base_url()) as client:
                report = check_read_drift(client)
        except (AdvocuError, httpx.HTTPError) as exc:
            print(f"Error: {scrub_secret(str(exc), token)}", file=sys.stderr)
            return 3
        print(json.dumps(report, indent=2))
        return 1 if report["drift_detected"] else 0

    selected = [WritableActivityType(t) for t in args.types] if args.types else list(WritableActivityType)
    if args.confirm_live_post and not token:
        print("Error: set ADVOCU_TOKEN or run `advocu auth login` first.", file=sys.stderr)
        return 3

    report = run_draft_probes(
        token=token or "",
        community=community,
        types=selected,
        probe_tags=args.probe_tags,
        include_enums=not args.no_enums,
        confirm_live_post=args.confirm_live_post,
    )
    print(json.dumps(report, indent=2))
    if report.get("aborted_on_unexpected_2xx"):
        return 2
    if report.get("incomplete"):
        return 3
    return 1 if report.get("drift_detected") else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
