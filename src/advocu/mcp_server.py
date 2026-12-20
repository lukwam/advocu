"""advocu-mcp: an MCP server for the Advocu Personal API.

Requires the ``mcp`` extra::

    pip install "advocu[mcp] @ git+https://github.com/lukwam/advocu.git"
    claude mcp add advocu -- advocu-mcp

Defaults to local ``stdio`` transport, reading the Personal API token from
``ADVOCU_TOKEN`` or your active ``advocu`` profile (``advocu auth login``).
Also supports stateless **Streamable HTTP** (``--transport streamable-http``)
for local HTTP use or Cloud Run deployment, with either server-configured env
auth or stateless per-request ``Authorization: Bearer`` forwarding. Tokens are
never returned, stored, or logged.
"""

import argparse
import datetime
import functools
import json
import logging
import os
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from typing import Literal

import pydantic

from advocu import AdvocuAuthenticationError
from advocu import AdvocuHTTPError
from advocu import AdvocuNotFoundError
from advocu import AdvocuParseError
from advocu import AdvocuRateLimitError
from advocu import AdvocuValidationError
from advocu import AsyncAdvocuClient
from advocu import RateLimiter
from advocu import __version__
from advocu import filter_activities
from advocu import find_possible_duplicates
from advocu import views
from advocu.client import duplicate_search_from_date
from advocu.client import normalize_activity_type
from advocu.client import validate_activity_id
from advocu.client import validate_community
from advocu.models import describe_enums
from advocu.models import describe_write_schema
from advocu.stats import summarize_activities
from advocu.tags import TAGS_ALL
from advocu.tags import TAGS_DRAFT
from advocu.tags import search_tags
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import resolve_base_url

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ResourceError
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp_types import ToolAnnotations
except ImportError as err:  # pragma: no cover
    raise ImportError(
        'advocu-mcp needs the mcp extra. Install it with: pip install "advocu[mcp] @ git+https://github.com/lukwam/advocu.git"',
        name=err.name,
    ) from err

INSTRUCTIONS = """\
Tools, resources, and prompts for the Advocu Personal API (default community: GDE):
inspect submitted activities, compute statistics, browse valid tags and schemas,
create activity drafts, and partially update existing activities.

Draft & truthfulness rules:
- Drafts created via create_activity_draft are NOT submitted automatically; after
  every create, tell the user it is a draft that they must review and submit in
  the Advocu web portal. (The API cannot read, submit, or delete drafts.)
- Never invent metrics, attendee counts, countries, cities, dates, or URLs. Omit
  any field the user did not provide, or ask before creating the draft.
- Do not set `private` unless the user explicitly asked for private or public.
- If a tool returns HTTP 429 (rate limit), stop calling Advocu in this turn.

Before calling create_activity_draft or update_activity, use activity_schema
(or advocu://schemas/{type}) to verify fields/enums and list_tags (or
advocu://tags/draft) for valid GDE tags. Consider calling
find_duplicate_activities first to check whether a similar activity has already
been submitted (unsubmitted drafts cannot be listed via the API). Pass
dry_run=true to preview payloads before sending.

Non-GDE communities (when ADVOCU_COMMUNITY != 'gde'): custom activity type
slugs (such as Docker Captains' `resources` or `amplification`) are passed
through without GDE schema validation and return an unvalidated warning.

Important PATCH behavior (update_activity):
- PATCH modifies submitted records. github-repository and youtube-video are
  read-only and cannot be created or updated.
- Assume `tags` and `metrics` replace existing values rather than merging (this
  has not yet been verified against the live API; to add a tag safely, fetch
  the current activity first and send the full updated tag list).
- Sending a rich-text field (description, additionalInfo, whyIsSignificant,
  productDescription, additionalLinks) replaces the stored HTML. get_activity
  returns both the raw HTML field and its *_plain_text twin plus
  `rich_text_fields`. Replacing stored HTML with plain text is refused unless
  allow_html_downgrade=true.

Authentication uses the user's Advocu Personal API token from ADVOCU_TOKEN or
their active `advocu` CLI profile (`advocu auth login`).
"""

FIELD_CHEATSHEET = """\
Quick field reference (all fields optional; omit unknown fields):
- Shared: title (3-200), description (<=2000), tags (string[]), additionalInfo (<=2000), private (bool).
- content-creation: contentType (Articles|Books|Code contribution|Demos|Newsletters|Podcasts|Videos),
  activityDate (YYYY-MM-DD), activityUrl, metrics={readers>=1}.
- interaction-with-googlers: format (Survey|Video feedback|In-person feedback sessions|
  Online feedback sessions|Feedback summits|User study / focus group|Feedback submissions|Other),
  interactionType, additionalLinks (<=2000), activityDate, metrics={timeSpent>=1}.
- mentoring / public-speaking / workshop: eventFormat (In-Person|Virtual|Hybrid), country, city,
  cityState, cityPlaceId (In-Person/Hybrid only), inPersonAttendees (Hybrid only), activityDate,
  activityUrl, metrics={attendees>=1}.
- product-feedback-given: contentType (Early access program|Product feedback session),
  productDescription (<=500), activityDate, metrics={timeSpent>=1}.
- stories: significanceType (Diversity & Inclusion|Helping Business|Social Impact|Feedback to Google|
  Community Leading|Technology / Open source), whyIsSignificant (<=2000), activityUrl,
  metrics={impact>=1}. (No activityDate.)"""

GUIDE_MARKDOWN = f"""\
# Advocu MCP Workflow Guide

## Authentication
- Set `ADVOCU_TOKEN` or run `advocu auth login` (saved with `0600` permissions in `~/.config/advocu/config.ini`).
- Community defaults to `gde` (override with `ADVOCU_COMMUNITY`).
- Optional API base URL override: `ADVOCU_BASE_URL` (or `ADVOCU_API_URL`).

## Recommended Workflows
1. **Create a draft:** check `activity_schema` + `list_tags(scope="draft")` -> validate with
   `create_activity_draft(..., dry_run=true)` -> create with `dry_run=false` -> remind the user to
   review and submit in Advocu.
2. **Update an activity:** call `list_activities` / `get_activity` first -> check `rich_text_fields`
   and existing `tags` -> preview with `update_activity(..., dry_run=true)` -> apply with `dry_run=false`.
3. **Summarize impact:** call `activity_stats(from_date=..., to_date=...)` and `list_activities(...)`.

## Rate Limit
Advocu allows **30 requests per minute per IP**. This server shares a sliding-window limiter across
calls and retries transient 429s automatically.

## Field Reference
{FIELD_CHEATSHEET}
"""

TOKEN_HELP = (
    "They can run `advocu auth login` (with their Personal API token from "
    "Advocu -> Settings -> Integrations -> Personal API) or set ADVOCU_TOKEN "
    "in the MCP server's environment."
)

ActivityTypeName = Literal[
    "content-creation",
    "github-repository",
    "interaction-with-googlers",
    "mentoring",
    "product-feedback-given",
    "public-speaking",
    "stories",
    "workshop",
    "youtube-video",
]
WritableTypeName = Literal[
    "content-creation",
    "interaction-with-googlers",
    "mentoring",
    "product-feedback-given",
    "public-speaking",
    "stories",
    "workshop",
]
TagScope = Literal["draft", "all"]

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)
CREATES_DRAFT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
UPDATES_ACTIVITY = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=True,
)

server = MCPServer(name="advocu", version=__version__, instructions=INSTRUCTIONS)
logging.getLogger("advocu").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

#: Shared across every tool call so Advocu's 30 req/min/IP limit is respected process-wide.
_RATE_LIMITER = RateLimiter()


@dataclass(frozen=True)
class _RequestAuth:
    """Per-request authentication state bound for Streamable HTTP requests."""

    token: str | None
    token_source: str
    community: str
    community_source: str


_REQUEST_AUTH: ContextVar[_RequestAuth | None] = ContextVar("_advocu_request_auth", default=None)


def resolve_settings() -> tuple[str | None, str, str, str]:
    """Return ``(token, token_source, community, community_source)``."""
    req = _REQUEST_AUTH.get()
    if req is not None:
        return req.token, req.token_source, req.community, req.community_source

    token = os.environ.get("ADVOCU_TOKEN")
    token_source = "ADVOCU_TOKEN" if token else "none"
    community = os.environ.get("ADVOCU_COMMUNITY")
    community_source = "ADVOCU_COMMUNITY" if community else "default"

    if not token or not community:
        try:
            from advocu.cli.config import Config
        except ImportError:  # pragma: no cover
            Config = None
        if Config is not None:
            config = Config()
            profile = os.environ.get("ADVOCU_PROFILE") or config.active_profile
            if not token:
                saved_token = config.get(profile, "token")
                if saved_token:
                    token = saved_token
                    token_source = f"profile {profile!r}"
            if not community:
                saved_community = config.get(profile, "community")
                if saved_community:
                    community = saved_community
                    community_source = f"profile {profile!r}"

    return token, token_source, community or DEFAULT_COMMUNITY, community_source


def _redact(text: str) -> str:
    token = resolve_settings()[0]
    if token and len(token) >= 4:
        return text.replace(token, "[redacted]")
    return text


def _drop_empty(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively drop ``None``, blank strings, and empty dicts from draft inputs."""
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, dict):
            nested = _drop_empty(value)
            if nested:
                cleaned[key] = nested
            continue
        cleaned[key] = value
    return cleaned


def client() -> AsyncAdvocuClient:
    """Return an async client configured from environment or advocu profile."""
    token, _, community, _ = resolve_settings()
    return AsyncAdvocuClient(
        token=token,
        community=community,
        base_url=resolve_base_url(),
        rate_limiter=_RATE_LIMITER,
    )


def advocu_errors(fn):
    """Turn Advocu and validation errors into actionable MCP ToolErrors."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ToolError:
            raise
        except AdvocuAuthenticationError:
            raise ToolError(
                "Advocu rejected the request: the Personal API token is missing or invalid. " + TOKEN_HELP
            ) from None
        except AdvocuNotFoundError as err:
            raise ToolError(_redact(f"Not found: {err}")) from None
        except AdvocuRateLimitError as err:
            wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else " Try again later."
            raise ToolError(
                "Advocu is rate limiting requests (30 requests/minute per IP). Stop retrying in this turn." + wait
            ) from None
        except AdvocuValidationError as err:
            raise ToolError(_redact(f"Advocu rejected the request payload: {err}")) from None
        except AdvocuParseError as err:
            raise ToolError(
                _redact(f"Advocu's response wasn't in the expected format; the API may have changed. {err}")
            ) from None
        except AdvocuHTTPError as err:
            raise ToolError(f"Advocu returned an error (HTTP {err.status_code or 'unknown'}).") from None
        except pydantic.ValidationError as err:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
                for e in err.errors(include_url=False, include_input=False)
            )
            raise ToolError(_redact(f"Invalid payload: {problems}")) from None
        except ValueError as err:
            raise ToolError(_redact(str(err))) from None

    return wrapper


def tool(annotations: ToolAnnotations = READ_ONLY, *, description: str | None = None):
    def decorator(fn):
        return server.tool(annotations=annotations, description=description)(advocu_errors(fn))

    return decorator


def advocu_resource_errors(fn):
    """Turn Advocu and validation errors into redacted MCP ResourceErrors."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ResourceError:
            raise
        except AdvocuAuthenticationError:
            raise ResourceError(
                "Advocu rejected the request: the Personal API token is missing or invalid. " + TOKEN_HELP
            ) from None
        except AdvocuNotFoundError as err:
            raise ResourceError(_redact(f"Not found: {err}")) from None
        except AdvocuRateLimitError as err:
            wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else " Try again later."
            raise ResourceError(
                "Advocu is rate limiting requests (30 requests/minute per IP). Stop retrying in this turn." + wait
            ) from None
        except AdvocuHTTPError as err:
            raise ResourceError(f"Advocu returned an error (HTTP {err.status_code or 'unknown'}).") from None
        except ValueError as err:
            raise ResourceError(_redact(str(err))) from None

    return wrapper


# Bounds for advocu://activities/recent so reading the resource never exhausts the 30/min rate limit.
RECENT_LOOKBACK_DAYS = 90
RECENT_FALLBACK_WINDOWS_DAYS: tuple[int, ...] = (365, 365 * 3)
RECENT_MAX_PAGES = 3
RECENT_MAX_FALLBACK_REQUESTS = 4
RECENT_LIMIT = 20


# Resources & Prompts


@server.resource(
    "advocu://guide",
    name="Advocu Workflow Guide",
    description="Concise guide to Advocu MCP workflows, field rules, rate limits, and PATCH safety.",
    mime_type="text/markdown",
)
def guide_resource() -> str:
    return GUIDE_MARKDOWN


@server.resource(
    "advocu://enums",
    name="GDE Activity Types & Field Enumerations",
    description=(
        "All GDE activity types (read/writable/read-only) and allowed field enum values built from local models "
        "(no API calls; GDE-specific)."
    ),
    mime_type="application/json",
)
def enums_resource() -> str:
    return json.dumps(describe_enums(), indent=2)


@server.resource(
    "advocu://tags/draft",
    name="GDE Draft Tags",
    description="Exact 86 GDE tag strings accepted by POST /activity-drafts/{type}.",
    mime_type="application/json",
)
def draft_tags_resource() -> str:
    return json.dumps(list(TAGS_DRAFT), indent=2)


@server.resource(
    "advocu://tags/all",
    name="All GDE Tags",
    description="All 331 GDE tag strings referenced by GET /activities and PATCH /activities/{id}.",
    mime_type="application/json",
)
def all_tags_resource() -> str:
    return json.dumps(list(TAGS_ALL), indent=2)


@server.resource(
    "advocu://schemas/{activity_type}",
    name="Activity Write Schema",
    description="JSON schema, allowed enums, and conditional rules for a writable Advocu activity type.",
    mime_type="application/json",
)
def schema_resource(activity_type: str) -> str:
    return json.dumps(describe_write_schema(activity_type), indent=2)


@server.resource(
    "advocu://activities/recent",
    name="Recent Submitted Activities",
    description=(
        "Newest submitted Advocu activities (up to 20, newest first) from a rate-limit-safe bounded scan "
        "(last 90 days, max 3 pages; if empty, widens to 1 year, 3 years, then all-time within a 4-request cap). "
        "When both fallback_used and truncated are true, the page cap was reached and the list may not contain "
        "the newest activities."
    ),
    mime_type="application/json",
)
@advocu_resource_errors
async def recent_activities_resource() -> str:
    today = datetime.date.today()
    since = (today - datetime.timedelta(days=RECENT_LOOKBACK_DAYS)).isoformat()
    effective_from: str | None = since
    collected = []
    pages_fetched = 0
    truncated = False
    fallback_used = False

    async with client() as adv:
        for page_num in range(RECENT_MAX_PAGES):
            batch = await adv.activities_page(from_date=since, page=page_num, size=100)
            pages_fetched += 1
            collected.extend(batch.content)
            if not batch.has_more:
                break
            if page_num + 1 >= RECENT_MAX_PAGES:
                truncated = True

        if not collected:
            # Advocu returns oldest-first with content-only pages (no totalPages).
            # Widen the `from` date window (1y -> 3y -> all-time) so older entries are dropped
            # server-side and the first non-empty window contains the newest submissions.
            fallback_used = True
            effective_from = None
            windows: list[str | None] = [
                (today - datetime.timedelta(days=days)).isoformat() for days in RECENT_FALLBACK_WINDOWS_DAYS
            ] + [None]
            for window_from in windows:
                batch = await adv.activities_page(from_date=window_from, page=0, size=100)
                pages_fetched += 1
                if batch.content:
                    effective_from = window_from
                    collected.extend(batch.content)
                    page_num = 0
                    while batch.has_more and pages_fetched < RECENT_MAX_FALLBACK_REQUESTS:
                        page_num += 1
                        batch = await adv.activities_page(from_date=window_from, page=page_num, size=100)
                        pages_fetched += 1
                        collected.extend(batch.content)
                    truncated = batch.has_more
                    break

    ordered = sorted(
        collected,
        key=lambda item: (
            item.activity_date or item.submissionDate.date().isoformat(),
            item.submissionDate.isoformat(),
        ),
        reverse=True,
    )
    summaries = [views.activity_summary(item) for item in ordered[:RECENT_LIMIT]]
    note = (
        "Submitted activities only (newest first, up to 20); "
        "unsubmitted drafts cannot be listed via the Advocu Personal API."
    )
    if fallback_used and truncated:
        note += (
            " Page cap reached during fallback; this list may not contain the newest activities "
            "(use list_activities with a narrower from_date to inspect newer pages)."
        )
    payload = {
        "activities": summaries,
        "count": len(summaries),
        "total_fetched": len(collected),
        "from_date": effective_from,
        "fallback_used": fallback_used,
        "pages_fetched": pages_fetched,
        "truncated": truncated,
        "note": note,
    }
    return json.dumps(payload, indent=2)


@server.resource(
    "advocu://activities/{activity_id}",
    name="Advocu Activity Detail",
    description="Full details for one submitted Advocu activity by ID (raw HTML + *_plain_text + rich_text_fields).",
    mime_type="application/json",
)
@advocu_resource_errors
async def activity_detail_resource(activity_id: str) -> str:
    clean_id = validate_activity_id(activity_id)
    async with client() as adv:
        item = await adv.activity(clean_id)
    return json.dumps(views.activity_detail(item, include_raw_rich_text=True), indent=2)


@server.prompt(
    name="log_activity",
    title="Log an Advocu Activity Draft",
    description="Guide an agent to gather details without guessing, pick valid tags, dry-run, and create a draft.",
)
def log_activity_prompt(activity_type: str = "", notes: str = "") -> str:
    type_hint = f"Target activity type: `{activity_type}`.\n" if activity_type else ""
    notes_hint = f"User notes/links:\n{notes}\n" if notes else ""
    return (
        "Help the user create an Advocu activity draft.\n"
        f"{type_hint}{notes_hint}\n"
        "Steps:\n"
        "1. Pick the right writable activity type (content-creation, public-speaking, workshop, mentoring, "
        "interaction-with-googlers, product-feedback-given, or stories) and check `activity_schema`.\n"
        "2. Call `find_duplicate_activities` with the candidate title/URL/date to check whether a matching "
        "activity was already submitted (note: unsubmitted drafts cannot be checked via the API).\n"
        "3. Extract ONLY fields the user actually provided. Never invent attendee/reader counts, dates, "
        "countries, cities, links, or `private`. Ask concise follow-up questions for anything missing.\n"
        "4. Use `list_tags(scope='draft', query=...)` to select exact valid GDE tags.\n"
        "5. Run `create_activity_draft(..., dry_run=true)` first and show the payload for confirmation.\n"
        "6. NEVER write to Advocu on your own. Only after the user explicitly confirms the dry-run preview, "
        "create the draft and explicitly remind the user that it is a DRAFT that must be reviewed and "
        "submitted in the Advocu web portal."
    )


@server.prompt(
    name="batch_draft_activities",
    title="Batch Draft Advocu Activities",
    description=(
        "Extract multiple activities from notes, check for duplicates, dry-run each draft, "
        "and create only after explicit user confirmation."
    ),
)
def batch_draft_activities_prompt(notes: str = "") -> str:
    notes_block = f"Notes to extract activities from:\n{notes}\n\n" if notes else ""
    return (
        "Help the user turn their notes into one or more Advocu activity drafts.\n\n"
        f"{notes_block}"
        "Steps:\n"
        "1. Read `advocu://activities/recent` (or call `find_duplicate_activities` for each candidate) to "
        "check for already-submitted duplicates and match the user's writing style (remember: unsubmitted "
        "drafts cannot be read via the API).\n"
        "2. Split the notes into distinct candidate activities and classify each into one of the 7 writable "
        "GDE types (`advocu://enums` or `activity_schema`). Extract ONLY details explicitly present in the "
        "notes—never invent metrics, dates, locations, URLs, or `private`.\n"
        "3. Pick valid GDE draft tags via `list_tags(scope='draft', query=...)`.\n"
        "4. Run `create_activity_draft(..., dry_run=true)` for EVERY candidate to validate payloads and "
        "collect any warnings.\n"
        "5. Present a clear summary table of all dry-run candidates showing type, title, date, tags, metrics, "
        "possible duplicates, warnings, and missing details, and ask the user which drafts to approve or edit.\n"
        "6. NEVER write to Advocu on your own. Only call `create_activity_draft(..., dry_run=false)` for "
        "entries the user explicitly confirms, and remind them that created entries are DRAFTS that must be "
        "reviewed and submitted in the Advocu web portal."
    )


@server.prompt(
    name="update_activity_guided",
    title="Guided Advocu Activity Update",
    description=(
        "Locate a submitted activity, check writability and HTML/tag safety, show a diff and dry-run, "
        "and apply only after explicit user confirmation."
    ),
)
def update_activity_guided_prompt(query: str = "", changes: str = "") -> str:
    query_hint = f"Activity search query: `{query}`.\n" if query else ""
    changes_hint = f"Requested changes:\n{changes}\n" if changes else ""
    return (
        "Help the user safely update an existing submitted Advocu activity.\n"
        f"{query_hint}{changes_hint}\n"
        "Steps:\n"
        "1. Call `list_activities(query=...)` to locate the target activity. If multiple activities match, "
        "ask the user which ID to update.\n"
        "2. Verify the activity type is writable (`github-repository` and `youtube-video` are read-only and "
        "cannot be patched).\n"
        "3. Fetch the full current record via `get_activity` (or `advocu://activities/{activity_id}`). "
        "Inspect `rich_text_fields`, raw HTML fields, and existing `tags`/`metrics`. Remember that `tags` "
        "and `metrics` replace existing values (send the full tag list to add/remove a tag safely), and "
        "preserve HTML markup in rich-text fields unless the user explicitly approves downgrading to plain text.\n"
        "4. Show a clear current-vs-proposed diff and run `update_activity(..., dry_run=true)` first to "
        "validate the PATCH body and check for warnings.\n"
        "5. NEVER write to Advocu on your own. Only call `update_activity(..., dry_run=false)` after the "
        "user explicitly confirms the dry-run diff."
    )


@server.prompt(
    name="quarterly_summary",
    title="Advocu Activity Summary",
    description="Summarize submitted Advocu activities and metrics for a date range.",
)
def quarterly_summary_prompt(from_date: str = "", to_date: str = "") -> str:
    window = ""
    if from_date or to_date:
        window = f" Date range: from={from_date or 'beginning'} to={to_date or 'now'}."
    return (
        f"Compile a clear summary of the user's Advocu activities.{window}\n"
        "1. Call `activity_stats` with the requested date range.\n"
        "2. Call `list_activities` to highlight notable talks, articles, workshops, mentoring, and stories.\n"
        "3. Present totals by activity type, top tags, headline reach metrics (readers, attendees, views, "
        "time spent), and note if `list_activities` reported `truncated=true`."
    )


# Discovery & account status


@tool(READ_ONLY)
async def account_status(verify: bool = True) -> dict[str, Any]:
    """Check whether an Advocu Personal API token is configured, which community
    slug is active, and (when verify is true) whether Advocu accepts the token.
    Never returns the token itself.
    """
    token, token_source, community, community_source = resolve_settings()
    base_url = resolve_base_url()
    result: dict[str, Any] = {
        "configured": bool(token),
        "token_source": token_source,
        "community": community,
        "community_source": community_source,
    }
    if base_url:
        result["base_url"] = base_url
    if not token:
        result["authenticated"] = False
        result["help"] = TOKEN_HELP
        return result
    if verify:
        try:
            async with client() as adv:
                await adv.verify_token()
            result["authenticated"] = True
        except AdvocuAuthenticationError:
            result["authenticated"] = False
            result["error"] = "Advocu rejected the configured token."
            result["help"] = TOKEN_HELP
    return result


@tool(READ_ONLY)
async def list_tags(scope: TagScope = "draft", query: str | None = None) -> list[str]:
    """List valid Advocu GDE tags, optionally filtered by a case-insensitive
    substring query. Use scope='draft' (86 tags) when preparing a draft with
    create_activity_draft, or scope='all' (331 tags) when reading or updating
    existing activities. (Tag vocabularies are specific to the 'gde' community.)
    """
    return search_tags(query, scope=scope)


@tool(READ_ONLY)
async def activity_schema(activity_type: WritableTypeName) -> dict[str, Any]:
    """Return the fields, allowed enum values, constraints and conditional rules
    for one of the 7 writable Advocu activity types (used by both
    create_activity_draft and update_activity).
    """
    return describe_write_schema(activity_type)


# Reading activities


@tool(READ_ONLY)
async def list_activities(
    from_date: str | None = None,
    to_date: str | None = None,
    updated_after: str | None = None,
    activity_type: ActivityTypeName | str | None = None,
    tag: str | None = None,
    query: str | None = None,
    include_archived: bool = True,
    fetch_all: bool = True,
    page: int = 0,
    size: int = 100,
    max_pages: int = 20,
    include_details: bool = False,
) -> dict[str, Any]:
    """List the user's Advocu activities, sorted by submission date ascending.

    Returns ``{activities, count, pages_fetched, truncated, next_page}`` (plus
    ``error`` if a mid-pagination failure occurred after fetching at least one
    page, so partial results are preserved and resumable via ``page=next_page``).

    from_date (inclusive), to_date (exclusive) and updated_after accept
    YYYY-MM-DD or ISO-8601 UTC timestamps. activity_type (any of the 9 GDE
    types, or custom slugs for non-GDE communities), tag, query (case-insensitive
    keyword search across title, descriptions, URL and tags) and
    include_archived filter client-side. Set include_details=true to return full
    activity payloads (including raw rich-text HTML and *_plain_text twins)
    instead of compact summaries.
    """
    _, _, community, _ = resolve_settings()
    allow_custom = community.lower() != DEFAULT_COMMUNITY
    # Validate filter input before making any rate-limited API requests.
    normalize_activity_type(activity_type, allow_custom=allow_custom)

    bounded_size = max(1, min(size, 100))
    bounded_pages = max(1, min(max_pages, 50))
    start_page = max(0, page)

    collected = []
    pages_fetched = 0
    truncated = False
    next_page: int | None = None
    partial_error: str | None = None

    async with client() as adv:
        if fetch_all:
            page_num = start_page
            while pages_fetched < bounded_pages:
                try:
                    batch = await adv.activities_page(
                        from_date=from_date,
                        to_date=to_date,
                        updated_after=updated_after,
                        page=page_num,
                        size=bounded_size,
                    )
                except (AdvocuHTTPError, AdvocuParseError) as err:
                    if pages_fetched == 0:
                        raise
                    truncated = True
                    next_page = page_num
                    partial_error = _redact(str(err))
                    break
                pages_fetched += 1
                collected.extend(
                    filter_activities(
                        batch.content,
                        activity_type=activity_type,
                        tag=tag,
                        query=query,
                        include_archived=include_archived,
                        allow_custom_types=allow_custom,
                    )
                )
                if not batch.has_more:
                    break
                page_num += 1
                if pages_fetched >= bounded_pages:
                    truncated = True
                    next_page = page_num
        else:
            batch = await adv.activities_page(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page=start_page,
                size=bounded_size,
            )
            pages_fetched = 1
            collected = filter_activities(
                batch.content,
                activity_type=activity_type,
                tag=tag,
                query=query,
                include_archived=include_archived,
                allow_custom_types=allow_custom,
            )
            truncated = batch.has_more
            next_page = start_page + 1 if batch.has_more else None

    rendered = [views.activity_detail(a) if include_details else views.activity_summary(a) for a in collected]
    result: dict[str, Any] = {
        "activities": rendered,
        "count": len(rendered),
        "pages_fetched": pages_fetched,
        "truncated": truncated,
        "next_page": next_page,
    }
    if partial_error:
        result["error"] = partial_error
    return result


@tool(READ_ONLY)
async def find_duplicate_activities(
    title: str | None = None,
    activity_url: str | None = None,
    activity_date: str | None = None,
    activity_type: ActivityTypeName | str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict[str, Any]:
    """Check whether a candidate activity may duplicate an already-submitted
    Advocu activity by matching normalized URLs (ignoring tracking query
    params), similar titles, or same date and type.

    Call this before create_activity_draft to avoid logging duplicates. When
    from_date is omitted and activity_date is provided, defaults to scanning
    activities submitted from 90 days before activity_date onward to save API
    rate-limit budget. Note: Advocu's Personal API cannot read unsubmitted
    drafts, so this checks submitted activities only.
    """
    if not any((title, activity_url, activity_date)):
        raise ToolError("Provide at least one of title, activity_url, or activity_date to check for duplicates.")
    effective_from = from_date if from_date is not None else duplicate_search_from_date(activity_date)
    async with client() as adv:
        items = await adv.activities(from_date=effective_from, to_date=to_date)
    matches = find_possible_duplicates(
        items,
        title=title,
        activity_url=activity_url,
        activity_date=activity_date,
        activity_type=activity_type,
    )
    return {
        "matches": matches,
        "count": len(matches),
        "scanned_from": effective_from,
        "note": "Checked submitted activities only; unsubmitted drafts cannot be read via the Advocu Personal API.",
    }


@tool(READ_ONLY)
async def get_activity(
    activity_id: str,
    from_date: str | None = None,
    to_date: str | None = None,
    include_raw_rich_text: bool = True,
) -> dict[str, Any]:
    """Get full details for a single Advocu activity by its activity_id.

    Returns both raw rich-text fields (which may contain HTML) and their
    *_plain_text twins by default, plus `rich_text_fields` listing every field
    whose stored value contains HTML markup. Because Advocu has no
    GET /activities/{id} endpoint, this scans pages from GET /activities; pass
    from_date/to_date if known to narrow the scan.
    """
    async with client() as adv:
        item = await adv.activity(activity_id, from_date=from_date, to_date=to_date)
    return views.activity_detail(item, include_raw_rich_text=include_raw_rich_text)


@tool(READ_ONLY)
async def activity_stats(
    from_date: str | None = None,
    to_date: str | None = None,
    updated_after: str | None = None,
    activity_type: ActivityTypeName | str | None = None,
    tag: str | None = None,
    query: str | None = None,
    include_archived: bool = True,
) -> dict[str, Any]:
    """Summarize the user's Advocu activities: total/active/archived/public/private
    counts, counts by activity type, year and tag, and summed metrics (readers,
    attendees, time spent, views, stars, etc.). Supports optional keyword query.
    """
    async with client() as adv:
        items = await adv.activities(
            from_date=from_date,
            to_date=to_date,
            updated_after=updated_after,
            activity_type=activity_type,
            tag=tag,
            query=query,
            include_archived=include_archived,
        )
    return views.stats_view(summarize_activities(items))


# Writing drafts & patching activities


_CREATE_DRAFT_DESCRIPTION = f"""\
Create a new Advocu activity DRAFT via POST /activity-drafts/{{type}}.

Drafts are NOT submitted—tell the user to review and submit in the Advocu
web portal. Never invent metrics, dates, locations, or links; omit unknown
fields (blank strings are dropped automatically). Set dry_run=true to
validate and preview the JSON payload without sending a request. Unknown-tag
or non-GDE passthrough warnings are returned in `warnings`.

GDE activity types: content-creation, interaction-with-googlers, mentoring,
product-feedback-given, public-speaking, stories, workshop. Non-GDE
communities (e.g. Docker Captains) also accept custom activity type slugs as
unvalidated raw passthrough.

Call activity_schema for full GDE JSON schema constraints.
{FIELD_CHEATSHEET}
"""


@tool(CREATES_DRAFT, description=_CREATE_DRAFT_DESCRIPTION)
async def create_activity_draft(
    activity_type: WritableTypeName | str,
    data: dict[str, Any],
    strict_tags: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a new Advocu activity draft via POST /activity-drafts/{type}."""
    cleaned = _drop_empty(data)
    async with client() as adv:
        prepared = adv.prepare_draft(activity_type, cleaned, strict_tags=strict_tags)
        if dry_run:
            return {
                "dry_run": True,
                "submitted": False,
                "type": prepared.type_value,
                "payload": prepared.payload,
                "warnings": prepared.warnings,
            }
        created = await adv.create_draft(prepared)
    return {
        "id": created.id,
        "submitted": False,
        "note": "Draft created; review and submit it in the Advocu web portal.",
        "type": prepared.type_value,
        "payload": prepared.payload,
        "warnings": prepared.warnings,
    }


@tool(UPDATES_ACTIVITY)
async def update_activity(
    activity_id: str,
    data: dict[str, Any],
    activity_type: WritableTypeName | str | None = None,
    strict_tags: bool = False,
    allow_html_downgrade: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Partially update an existing Advocu activity via PATCH /activities/{activityId}.

    WARNING — destructive overwrite behavior:
    - PATCH modifies submitted records. Only writable activity types can be
      updated (github-repository and youtube-video are read-only and refused).
    - Assume `tags` and `metrics` replace existing values rather than merging
      (unverified against the live API; to add a tag safely, fetch the current
      tags with get_activity and send the full list).
    - Sending a rich-text field (description, additionalInfo, whyIsSignificant,
      productDescription, additionalLinks) replaces the stored HTML. Replacing
      stored HTML markup with plain text is refused unless
      allow_html_downgrade=true.

    When activity_type is omitted or a rich-text field is sent, the activity is
    looked up first so type mismatches, read-only types, and HTML downgrades are
    caught before patching. Set dry_run=true to validate and preview the PATCH
    body without sending it. Warnings (unknown tags or non-GDE unvalidated
    passthrough) are returned in `warnings`.
    """
    if not data:
        raise ToolError("data must contain at least one field to update")

    async with client() as adv:
        prepared = await adv.prepare_update(
            activity_id,
            data,
            activity_type=activity_type,
            strict_tags=strict_tags,
            allow_html_downgrade=allow_html_downgrade,
        )
        if dry_run:
            return {
                "dry_run": True,
                "id": prepared.activity_id,
                "type": prepared.type_value,
                "body": {"data": prepared.payload},
                "warnings": prepared.warnings,
            }

        updated = await adv.update_activity(prepared.activity_id, prepared)

    detail = views.activity_detail(updated)
    detail["warnings"] = prepared.warnings
    return detail


AuthMode = Literal["auto", "env", "bearer"]
TransportMode = Literal["stdio", "streamable-http"]


def _split_host_port(value: str) -> tuple[str, str | None]:
    raw = value.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end != -1:
            host = raw[: end + 1]
            rest = raw[end + 1 :]
            if rest.startswith(":") and rest[1:]:
                return host, rest[1:]
            return host, None
    host, colon, port = raw.rpartition(":")
    if colon and port and (port == "*" or (port.isascii() and port.isdigit())):
        return host, port
    return raw, None


def _host_matches(host_header: str, patterns: Sequence[str]) -> bool:
    """Return True if an HTTP Host header matches an exact, port-wildcard, or ``*.domain`` pattern."""
    req_host, req_port = _split_host_port(host_header)
    if not req_host:
        return False
    for pattern in patterns:
        pat_host, pat_port = _split_host_port(pattern)
        if not pat_host:
            continue
        if pat_port is not None and pat_port != "*" and pat_port != req_port:
            continue
        if pat_port is None and req_port is not None:
            continue
        if pat_host.startswith("*."):
            suffix = pat_host[1:]
            if (
                req_host.endswith(suffix)
                and len(req_host) > len(suffix)
                and not req_host.startswith(".")
                and ".." not in req_host
            ):
                return True
        elif req_host == pat_host:
            return True
    return False


def _extract_bearer_token(headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    """Extract a single ``Authorization: Bearer <token>`` value without logging it."""
    auth_values = [val.decode("latin-1") for key, val in headers if key.lower() == b"authorization"]
    if len(auth_values) != 1:
        return None
    scheme, _, remainder = auth_values[0].strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = remainder.strip()
    if not token or any(ch.isspace() or ord(ch) < 32 for ch in token):
        return None
    return token


def _extract_community_header(headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    """Extract and validate an optional ``X-Advocu-Community`` request header."""
    values = [val.decode("latin-1").strip() for key, val in headers if key.lower() == b"x-advocu-community"]
    if not values:
        return None
    if len(values) > 1:
        raise ValueError("Multiple X-Advocu-Community headers are not allowed")
    return validate_community(values[0])


def _parse_csv_values(values: Sequence[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for item in values:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                out.append(cleaned)
    return out


async def _send_json(
    send: Any,
    status: int,
    payload: dict[str, Any],
    *,
    extra_headers: Sequence[tuple[bytes, bytes]] = (),
    head_only: bool = False,
) -> None:
    body = b"" if head_only else json.dumps(payload).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *extra_headers,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _AdvocuHTTPApp:
    """ASGI wrapper adding ``GET /health``, optional wildcard Host allowlist, and per-request auth."""

    def __init__(
        self,
        app: Any,
        *,
        auth_mode: Literal["env", "bearer"],
        host_allowlist: list[str] | None = None,
    ) -> None:
        self.app = app
        self.auth_mode = auth_mode
        self.host_allowlist = host_allowlist

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        if path == "/health" and method in ("GET", "HEAD"):
            await _send_json(
                send,
                200,
                {"ok": True, "name": "advocu", "version": __version__},
                head_only=(method == "HEAD"),
            )
            return

        raw_headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or ())
        if self.host_allowlist is not None:
            host_values = [val.decode("latin-1") for key, val in raw_headers if key.lower() == b"host"]
            if len(host_values) != 1 or not _host_matches(host_values[0], self.host_allowlist):
                await _send_json(send, 421, {"error": "Invalid Host header"})
                return

        if self.auth_mode == "env":
            # Private single-user mode: ignore incoming Authorization headers so platform IAM
            # tokens (e.g. Cloud Run Google ID tokens) are never forwarded to Advocu.
            env_token = os.environ.get("ADVOCU_TOKEN")
            env_community = os.environ.get("ADVOCU_COMMUNITY")
            req_auth = _RequestAuth(
                token=env_token,
                token_source="ADVOCU_TOKEN" if env_token else "none",
                community=env_community or DEFAULT_COMMUNITY,
                community_source="ADVOCU_COMMUNITY" if env_community else "default",
            )
        else:
            bearer = _extract_bearer_token(raw_headers)
            if bearer is None:
                await _send_json(
                    send,
                    401,
                    {
                        "error": (
                            "Missing or invalid Authorization: Bearer <token> header. "
                            "Send your Advocu Personal API token as a Bearer token."
                        )
                    },
                    extra_headers=((b"www-authenticate", b"Bearer"),),
                )
                return
            try:
                header_community = _extract_community_header(raw_headers)
            except ValueError as err:
                await _send_json(send, 400, {"error": str(err)})
                return
            env_community = os.environ.get("ADVOCU_COMMUNITY")
            if header_community is not None:
                community, community_source = header_community, "X-Advocu-Community header"
            elif env_community:
                community, community_source = env_community, "ADVOCU_COMMUNITY"
            else:
                community, community_source = DEFAULT_COMMUNITY, "default"
            req_auth = _RequestAuth(
                token=bearer,
                token_source="Authorization header",
                community=community,
                community_source=community_source,
            )

        ctx_token = _REQUEST_AUTH.set(req_auth)
        try:
            await self.app(scope, receive, send)
        finally:
            _REQUEST_AUTH.reset(ctx_token)


def create_http_app(
    *,
    host: str = "127.0.0.1",
    auth_mode: AuthMode = "auto",
    stateless_http: bool = True,
    allowed_hosts: Sequence[str] | None = None,
    allowed_origins: Sequence[str] | None = None,
    streamable_http_path: str = "/mcp",
) -> _AdvocuHTTPApp:
    """Build the Streamable HTTP ASGI app with ``GET /health`` and request auth middleware."""
    if auth_mode not in ("auto", "env", "bearer"):
        raise ValueError(f"Unknown auth_mode {auth_mode!r}. Choose one of: auto, env, bearer")

    resolved_mode: Literal["env", "bearer"]
    if auth_mode == "auto":
        resolved_mode = "env" if os.environ.get("ADVOCU_TOKEN") else "bearer"
    else:
        resolved_mode = auth_mode

    if resolved_mode == "env" and not os.environ.get("ADVOCU_TOKEN"):
        raise ValueError("ADVOCU_TOKEN must be set when running in --auth-mode env")

    hosts_list = _parse_csv_values(allowed_hosts)
    origins_list = _parse_csv_values(allowed_origins)

    middleware_hosts: list[str] | None = None
    transport_security: TransportSecuritySettings | None = None
    if hosts_list:
        has_subdomain_wildcard = any(_split_host_port(h)[0].startswith("*.") for h in hosts_list)
        if has_subdomain_wildcard:
            middleware_hosts = hosts_list
            transport_security = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                validate_host=False,
                allowed_origins=origins_list,
            )
        else:
            transport_security = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=hosts_list,
                allowed_origins=origins_list,
            )
    elif origins_list:
        transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            validate_host=False,
            allowed_origins=origins_list,
        )

    inner = server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        stateless_http=stateless_http,
        transport_security=transport_security,
        host=host,
    )
    return _AdvocuHTTPApp(inner, auth_mode=resolved_mode, host_allowlist=middleware_hosts)


def _default_port() -> int:
    raw = os.environ.get("PORT") or os.environ.get("ADVOCU_MCP_PORT") or "8080"
    try:
        return int(raw)
    except ValueError:
        return 8080


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``advocu-mcp``."""
    parser = argparse.ArgumentParser(
        prog="advocu-mcp",
        description="Run the Advocu Personal API MCP server over stdio (default) or Streamable HTTP.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=os.environ.get("ADVOCU_MCP_TRANSPORT", "stdio"),
        help="MCP transport: stdio (default) or streamable-http (env: ADVOCU_MCP_TRANSPORT).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("ADVOCU_MCP_HOST", "127.0.0.1"),
        help="Bind host for streamable-http (default: 127.0.0.1, env: ADVOCU_MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=_default_port(),
        help="Bind port for streamable-http (default: $PORT or $ADVOCU_MCP_PORT or 8080).",
    )
    parser.add_argument(
        "--auth-mode",
        choices=("auto", "env", "bearer"),
        default=os.environ.get("ADVOCU_MCP_AUTH_MODE", "auto"),
        help=(
            "HTTP auth mode: auto (env if ADVOCU_TOKEN is set, else per-request bearer), "
            "env (single-user server token; ignores incoming Authorization), or "
            "bearer (stateless BYO Authorization: Bearer + optional X-Advocu-Community; "
            "env: ADVOCU_MCP_AUTH_MODE)."
        ),
    )
    parser.add_argument(
        "--allowed-hosts",
        action="append",
        default=None,
        help=(
            "Allowed HTTP Host header(s) for DNS-rebinding protection (repeatable or comma-separated; "
            "supports host:*, *.run.app; env: ADVOCU_MCP_ALLOWED_HOSTS)."
        ),
    )
    parser.add_argument(
        "--allowed-origins",
        action="append",
        default=None,
        help=(
            "Allowed HTTP Origin header(s) for DNS-rebinding protection (repeatable or comma-separated; "
            "env: ADVOCU_MCP_ALLOWED_ORIGINS)."
        ),
    )
    parser.add_argument(
        "--stateful",
        action="store_true",
        help="Use stateful Streamable HTTP sessions instead of the default stateless mode.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """Run the MCP server over stdio (default) or Streamable HTTP."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        server.run("stdio")
        return

    allowed_hosts = args.allowed_hosts
    if allowed_hosts is None and os.environ.get("ADVOCU_MCP_ALLOWED_HOSTS"):
        allowed_hosts = [os.environ["ADVOCU_MCP_ALLOWED_HOSTS"]]

    allowed_origins = args.allowed_origins
    if allowed_origins is None and os.environ.get("ADVOCU_MCP_ALLOWED_ORIGINS"):
        allowed_origins = [os.environ["ADVOCU_MCP_ALLOWED_ORIGINS"]]

    try:
        app = create_http_app(
            host=args.host,
            auth_mode=args.auth_mode,
            stateless_http=not args.stateful,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
    except ValueError as err:
        parser.error(str(err))

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
