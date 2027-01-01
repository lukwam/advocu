"""advocu-mcp: an MCP server for the Advocu Personal API.

Requires the ``mcp`` extra::

    pip install "advocu[mcp]"
    claude mcp add advocu -- advocu-mcp

Defaults to local ``stdio`` transport, reading the Personal API token from
``ADVOCU_TOKEN`` or your active ``advocu`` profile (``advocu auth login``).
Also supports stateless **Streamable HTTP** (``--transport streamable-http``)
protected by single-owner **Google sign-in** (requires the ``server`` extra),
so a GDE can host a personal remote endpoint for web and mobile MCP clients.
Advocu tokens are read strictly from the server environment in HTTP mode and
are never returned, accepted from requests, or logged.
"""

import argparse
import datetime
import functools
import json
import logging
import os
import re
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any
from typing import Literal
from urllib.parse import urlsplit

import httpx
import pydantic

from advocu import AdvocuAuthenticationError
from advocu import AdvocuError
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
from advocu.models import describe_enums
from advocu.models import describe_write_schema
from advocu.stats import summarize_activities
from advocu.tags import TAGS_ALL
from advocu.tags import TAGS_DRAFT
from advocu.tags import search_tags
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import resolve_base_url
from advocu.ui import BATCH_TRIAGE_URI
from advocu.ui import DASHBOARD_URI
from advocu.ui import DRAFT_EDITOR_URI
from advocu.ui import MCP_APP_MIME_TYPE
from advocu.ui import load_batch_triage_html
from advocu.ui import load_dashboard_html
from advocu.ui import load_draft_editor_html

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ResourceError
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp_types import ToolAnnotations
except ImportError as err:  # pragma: no cover
    raise ImportError(
        'advocu-mcp needs the mcp extra. Install it with: pip install "advocu[mcp]"',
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
dry_run=true to preview payloads before sending. When drafting multiple
activities from notes, prefer prepare_batch_drafts to validate every candidate
and check duplicates in a single reviewable batch.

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
   review and submit in Advocu. For multiple drafts from notes, use `prepare_batch_drafts` to
   validate and check duplicates in one batch before creating.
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

logging.getLogger("advocu").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

#: Shared across every tool call so Advocu's 30 req/min/IP limit is respected process-wide.
_RATE_LIMITER = RateLimiter()

#: True while handling an HTTP request so credentials come strictly from env (never config.ini).
_HTTP_MODE: ContextVar[bool] = ContextVar("_advocu_http_mode", default=False)


def resolve_settings() -> tuple[str | None, str, str, str]:
    """Return ``(token, token_source, community, community_source)``."""
    token = os.environ.get("ADVOCU_TOKEN")
    token_source = "ADVOCU_TOKEN" if token else "none"
    community = os.environ.get("ADVOCU_COMMUNITY")
    community_source = "ADVOCU_COMMUNITY" if community else "default"

    # In Streamable HTTP mode, read strictly from server environment; never touch local config.ini.
    if _HTTP_MODE.get():
        return token, token_source, community or DEFAULT_COMMUNITY, community_source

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
        except httpx.RequestError as err:
            raise ToolError(_redact(f"Connection error while talking to Advocu ({type(err).__name__}).")) from None
        except AdvocuError as err:
            raise ToolError(_redact(f"Advocu request failed: {err}")) from None
        except pydantic.ValidationError as err:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
                for e in err.errors(include_url=False, include_input=False)
            )
            raise ToolError(_redact(f"Invalid payload: {problems}")) from None
        except ValueError as err:
            raise ToolError(_redact(str(err))) from None

    return wrapper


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
        except httpx.RequestError as err:
            raise ResourceError(_redact(f"Connection error while talking to Advocu ({type(err).__name__}).")) from None
        except AdvocuError as err:
            raise ResourceError(_redact(f"Advocu request failed: {err}")) from None
        except ValueError as err:
            raise ResourceError(_redact(str(err))) from None

    return wrapper


# Bounds for advocu://activities/recent so reading the resource never exhausts the 30/min rate limit.
RECENT_LOOKBACK_DAYS = 90
RECENT_FALLBACK_WINDOWS_DAYS: tuple[int, ...] = (365, 365 * 3)
RECENT_MAX_PAGES = 3
RECENT_MAX_FALLBACK_REQUESTS = 4
RECENT_LIMIT = 20

# Bounds for prepare_batch_drafts so batch previews stay within rate limits and trajectory size caps.
BATCH_DRAFT_MAX_ITEMS = 25
BATCH_DUPLICATE_MAX_PAGES = 5
BATCH_DUPLICATE_FALLBACK_LOOKBACK_DAYS = 365


_COMMUNITY_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
ADVOCU_PORTAL_ACTIVITIES_URL = "https://app.advocu.com/activities"


def _portal_activities_url(community: str) -> str:
    slug = community.strip().lower()
    if _COMMUNITY_SLUG_RE.match(slug):
        return f"{ADVOCU_PORTAL_ACTIVITIES_URL}?communityslug={slug}"
    return ADVOCU_PORTAL_ACTIVITIES_URL


def guide_resource() -> str:
    return GUIDE_MARKDOWN


def draft_editor_app_resource() -> str:
    return load_draft_editor_html()


def dashboard_app_resource() -> str:
    return load_dashboard_html()


def batch_triage_app_resource() -> str:
    return load_batch_triage_html()


def enums_resource() -> str:
    return json.dumps(describe_enums(), indent=2)


def draft_tags_resource() -> str:
    return json.dumps(list(TAGS_DRAFT), indent=2)


def all_tags_resource() -> str:
    return json.dumps(list(TAGS_ALL), indent=2)


def schema_resource(activity_type: str) -> str:
    return json.dumps(describe_write_schema(activity_type), indent=2)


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


@advocu_resource_errors
async def activity_detail_resource(activity_id: str) -> str:
    clean_id = validate_activity_id(activity_id)
    async with client() as adv:
        item = await adv.activity(clean_id)
    return json.dumps(views.activity_detail(item, include_raw_rich_text=True), indent=2)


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


def batch_draft_activities_prompt(notes: str = "") -> str:
    notes_block = f"Notes to extract activities from:\n{notes}\n\n" if notes else ""
    return (
        "Help the user turn their notes into one or more Advocu activity drafts.\n\n"
        f"{notes_block}"
        "Steps:\n"
        "1. Read `advocu://activities/recent` (or rely on `prepare_batch_drafts` duplicate checking) to "
        "match the user's writing style and spot already-submitted duplicates (remember: unsubmitted "
        "drafts cannot be read via the API).\n"
        "2. Split the notes into distinct candidate activities and classify each into one of the writable "
        "GDE types (`advocu://enums` or `activity_schema`). Extract ONLY details explicitly present in the "
        "notes—never invent metrics, dates, locations, URLs, or `private`.\n"
        "3. Pick valid GDE draft tags via `list_tags(scope='draft', query=...)`.\n"
        "4. Call `prepare_batch_drafts(drafts=[...])` once with all candidates to validate payloads, "
        "collect warnings, and check for duplicates in a single pass (or run "
        "`create_activity_draft(..., dry_run=true)` if there is only a single candidate).\n"
        "5. Present a clear summary table of all candidates showing type, title, date, tags, metrics, "
        "possible duplicates, warnings, and missing details, and let the user review, edit, or approve "
        "entries in the triage queue or reply in chat.\n"
        "6. NEVER write to Advocu on your own. Only call `create_activity_draft(..., dry_run=false)` for "
        "entries the user explicitly confirms in chat (and do not re-create drafts already submitted from "
        "the triage queue), and remind them that created entries are DRAFTS that must be reviewed and "
        "submitted in the Advocu web portal."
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


@advocu_errors
async def account_status(verify: bool = True) -> dict[str, Any]:
    """Check Advocu Personal API token configuration and active community slug.

    When verify is true, calls Advocu to confirm the token is accepted.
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


@advocu_errors
async def list_tags(scope: TagScope = "draft", query: str | None = None) -> list[str]:
    """List valid Advocu GDE tags, optionally filtered by a case-insensitive substring.

    Use scope='draft' (the draft vocabulary, accepted when creating drafts) with
    create_activity_draft, or scope='all' (the full vocabulary, used when reading
    and updating existing activities). (Tag vocabularies are specific to the
    'gde' community.)
    """
    return search_tags(query, scope=scope)


@advocu_errors
async def activity_schema(activity_type: WritableTypeName) -> dict[str, Any]:
    """Return fields, allowed enums, constraints, and conditional rules for a writable activity type.

    Covers the writable GDE activity types (used by both create_activity_draft
    and update_activity).
    """
    return describe_write_schema(activity_type)


@advocu_errors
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
    YYYY-MM-DD or ISO-8601 UTC timestamps. activity_type (any GDE activity
    type, or custom slugs for non-GDE communities), tag, query (case-insensitive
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
        "community": community,
        "portal_url": _portal_activities_url(community),
    }
    if partial_error:
        result["error"] = partial_error
    return result


@advocu_errors
async def find_duplicate_activities(
    title: str | None = None,
    activity_url: str | None = None,
    activity_date: str | None = None,
    activity_type: ActivityTypeName | str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict[str, Any]:
    """Check whether a candidate activity may duplicate an already-submitted Advocu activity.

    Matches normalized URLs (ignoring tracking query params), similar titles,
    or same date and type. Call this before create_activity_draft to avoid
    logging duplicates. When from_date is omitted and activity_date is
    provided, defaults to scanning activities submitted from 90 days before
    activity_date onward to save API rate-limit budget. Note: Advocu's Personal
    API cannot read unsubmitted drafts, so this checks submitted activities
    only.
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


@advocu_errors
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


@advocu_errors
async def activity_stats(
    from_date: str | None = None,
    to_date: str | None = None,
    updated_after: str | None = None,
    activity_type: ActivityTypeName | str | None = None,
    tag: str | None = None,
    query: str | None = None,
    include_archived: bool = True,
) -> dict[str, Any]:
    """Summarize the user's Advocu activities and summed reach metrics.

    Returns total/active/archived/public/private counts, counts by activity
    type, year and tag, and summed metrics (readers, attendees, time spent,
    views, stars, etc.). Supports optional keyword query.
    """
    _, _, community, _ = resolve_settings()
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
    summary = views.stats_view(summarize_activities(items))
    summary["community"] = community
    summary["portal_url"] = _portal_activities_url(community)
    return summary


_CREATE_DRAFT_DESCRIPTION = f"""\
Create a new Advocu activity DRAFT via POST /activity-drafts/{{type}}.

Drafts are NOT submitted—tell the user to review and submit in the Advocu
web portal. Never invent metrics, dates, locations, or links; omit unknown
fields (blank strings are dropped automatically). Set dry_run=true to
validate and preview the JSON payload without sending a request. Unknown-tag
or non-GDE passthrough warnings are returned in `warnings`. If a write fails
with a timeout, connection error, or 5xx/parse error, do not retry blindly—
ask the user to check Advocu first because unsubmitted drafts cannot be listed.

GDE activity types: content-creation, interaction-with-googlers, mentoring,
product-feedback-given, public-speaking, stories, workshop. Non-GDE
communities (e.g. Docker Captains) also accept custom activity type slugs as
unvalidated raw passthrough.

Call activity_schema for full GDE JSON schema constraints.
{FIELD_CHEATSHEET}
"""


def _classify_draft_write_error(
    err: Exception,
    *,
    portal_url: str,
) -> tuple[Literal["failed", "unknown"], str, float | None]:
    if isinstance(err, AdvocuAuthenticationError):
        return (
            "failed",
            "Advocu rejected the request: the Personal API token is missing or invalid. " + TOKEN_HELP,
            None,
        )
    if isinstance(err, AdvocuRateLimitError):
        wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else " Try again later."
        return (
            "failed",
            "Advocu is rate limiting requests (30 requests/minute per IP)." + wait,
            err.retry_after,
        )
    if isinstance(err, AdvocuNotFoundError):
        return ("failed", _redact(f"Not found: {err}"), None)
    if isinstance(err, AdvocuValidationError):
        return ("failed", _redact(f"Advocu rejected the request payload: {err}"), None)
    if isinstance(err, AdvocuHTTPError):
        # 4xx (except 408 Request Timeout) means Advocu rejected the request; 408/5xx may follow persistence.
        if err.status_code is not None and 400 <= err.status_code < 500 and err.status_code != 408:
            return ("failed", f"Advocu rejected the request (HTTP {err.status_code}).", None)
        return (
            "unknown",
            (
                f"Advocu returned HTTP {err.status_code or 'unknown'}; "
                f"the draft may have been created. Check Advocu ({portal_url}) before retrying."
            ),
            None,
        )
    if isinstance(err, AdvocuParseError):
        # Must precede ValueError because AdvocuParseError subclasses ValueError.
        return (
            "unknown",
            _redact(
                f"Advocu's response could not be parsed; the draft may have been created. "
                f"Check Advocu ({portal_url}) before retrying. {err}"
            ),
            None,
        )
    if isinstance(err, (pydantic.ValidationError, ValueError)):
        return ("failed", _format_validation_error(err), None)
    return (
        "unknown",
        _redact(
            f"Connection error while sending draft ({type(err).__name__}); "
            f"the draft may have been created. Check Advocu ({portal_url}) before retrying."
        ),
        None,
    )


@advocu_errors
async def create_activity_draft(
    activity_type: WritableTypeName | str,
    data: dict[str, Any],
    strict_tags: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a new Advocu activity draft via POST /activity-drafts/{type}."""
    cleaned = _drop_empty(data)
    _, _, community, _ = resolve_settings()
    portal_url = _portal_activities_url(community)
    async with client() as adv:
        prepared = adv.prepare_draft(activity_type, cleaned, strict_tags=strict_tags)
        if dry_run:
            return {
                "dry_run": True,
                "submitted": False,
                "type": prepared.type_value,
                "payload": prepared.payload,
                "warnings": prepared.warnings,
                "community": community,
                "portal_url": portal_url,
            }
        try:
            created = await adv.create_draft(prepared)
        except (AdvocuError, httpx.RequestError) as err:
            outcome, message, _ = _classify_draft_write_error(err, portal_url=portal_url)
            if outcome == "unknown":
                raise ToolError(
                    f"{message} Do not retry create_activity_draft automatically until the user confirms."
                ) from None
            raise
    return {
        "id": created.id,
        "submitted": False,
        "note": "Draft created; review and submit it in the Advocu web portal.",
        "type": prepared.type_value,
        "payload": prepared.payload,
        "warnings": prepared.warnings,
        "community": community,
        "portal_url": portal_url,
    }


class BatchDraftCandidate(pydantic.BaseModel):
    """Candidate activity draft passed to ``prepare_batch_drafts``."""

    activity_type: WritableTypeName | str
    data: dict[str, Any]


def _format_validation_error(err: Exception) -> str:
    if isinstance(err, pydantic.ValidationError):
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
            for e in err.errors(include_url=False, include_input=False)
        )
        return _redact(f"Invalid payload: {problems}")
    if isinstance(err, AdvocuValidationError):
        return _redact(f"Advocu rejected the request payload: {err}")
    return _redact(str(err))


@advocu_errors
async def prepare_batch_drafts(
    drafts: list[BatchDraftCandidate],
    strict_tags: bool = False,
    check_duplicates: bool = True,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict[str, Any]:
    """Validate multiple candidate Advocu activity drafts and check for duplicates in one batch.

    Never writes to Advocu. Validates each candidate independently (so invalid
    entries remain reviewable alongside valid ones) and, when
    ``check_duplicates`` is true, performs a single bounded scan of submitted
    activities to flag potential duplicates for every candidate. Pairs with the
    interactive Batch Draft Triage Queue UI in MCP Apps hosts.
    """
    if not drafts:
        raise ToolError("Provide at least one candidate draft in `drafts`.")
    if len(drafts) > BATCH_DRAFT_MAX_ITEMS:
        raise ToolError(
            f"At most {BATCH_DRAFT_MAX_ITEMS} candidate drafts can be prepared per batch (got {len(drafts)})."
        )

    _, _, community, _ = resolve_settings()
    portal_url = _portal_activities_url(community)

    items: list[dict[str, Any]] = []
    scan_dates: list[str] = []

    async with client() as adv:
        for index, candidate in enumerate(drafts):
            cleaned = _drop_empty(candidate.data)
            try:
                prepared = adv.prepare_draft(
                    candidate.activity_type,
                    cleaned,
                    strict_tags=strict_tags,
                )
                entry_type = prepared.type_value
                entry_payload = prepared.payload
                entry: dict[str, Any] = {
                    "index": index,
                    "type": entry_type,
                    "valid": True,
                    "payload": entry_payload,
                    "warnings": prepared.warnings,
                    "error": None,
                    "duplicates": [],
                }
            except (AdvocuValidationError, pydantic.ValidationError, ValueError) as err:
                entry_type = str(candidate.activity_type).strip()
                entry_payload = cleaned
                entry = {
                    "index": index,
                    "type": entry_type,
                    "valid": False,
                    "payload": entry_payload,
                    "warnings": [],
                    "error": _format_validation_error(err),
                    "duplicates": [],
                }

            raw_date = entry_payload.get("activityDate")
            if isinstance(raw_date, (str, datetime.date)):
                candidate_from = duplicate_search_from_date(raw_date)
                if candidate_from:
                    scan_dates.append(candidate_from)

            items.append(entry)

        duplicates_checked = False
        duplicates_truncated = False
        duplicate_check_error: str | None = None
        effective_from: str | None = None

        if check_duplicates:
            if from_date is not None:
                effective_from = from_date
            elif scan_dates:
                effective_from = min(scan_dates)
            else:
                effective_from = (
                    datetime.date.today() - datetime.timedelta(days=BATCH_DUPLICATE_FALLBACK_LOOKBACK_DAYS)
                ).isoformat()

            existing = []
            try:
                for page_num in range(BATCH_DUPLICATE_MAX_PAGES):
                    batch = await adv.activities_page(
                        from_date=effective_from,
                        to_date=to_date,
                        page=page_num,
                        size=100,
                    )
                    existing.extend(batch.content)
                    if not batch.has_more:
                        break
                    if page_num + 1 >= BATCH_DUPLICATE_MAX_PAGES:
                        duplicates_truncated = True
                duplicates_checked = True
            except AdvocuAuthenticationError:
                duplicate_check_error = (
                    "Duplicate check skipped: the Personal API token is missing or invalid. " + TOKEN_HELP
                )
            except AdvocuRateLimitError as err:
                wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else ""
                duplicate_check_error = "Duplicate check skipped: Advocu rate limit reached (30 req/min)." + wait
            except (AdvocuError, httpx.RequestError) as err:
                duplicate_check_error = _redact(f"Duplicate check skipped: {err}")

            if duplicates_checked:
                for entry in items:
                    payload = entry["payload"]
                    title = payload.get("title") if isinstance(payload.get("title"), str) else None
                    url = payload.get("activityUrl") if isinstance(payload.get("activityUrl"), str) else None
                    act_date = payload.get("activityDate") if isinstance(payload.get("activityDate"), str) else None
                    entry["duplicates"] = find_possible_duplicates(
                        existing,
                        title=title,
                        activity_url=url,
                        activity_date=act_date,
                        activity_type=entry["type"] or None,
                    )

    valid_count = sum(1 for entry in items if entry["valid"])
    duplicate_count = sum(1 for entry in items if entry["duplicates"])
    return {
        "batch": True,
        "submitted": False,
        "community": community,
        "portal_url": portal_url,
        "strict_tags": strict_tags,
        "total": len(items),
        "valid_count": valid_count,
        "invalid_count": len(items) - valid_count,
        "duplicate_count": duplicate_count,
        "duplicates_checked": duplicates_checked,
        "duplicates_scanned_from": effective_from if check_duplicates else None,
        "duplicates_truncated": duplicates_truncated,
        "duplicate_check_error": duplicate_check_error,
        "note": (
            "Drafts are NOT created yet. Review, edit, and approve candidates before creating; "
            "created drafts must still be reviewed and submitted in the Advocu web portal. "
            "Duplicate checks cover submitted activities only."
        ),
        "items": items,
    }


async def app_submit_draft(
    activity_type: WritableTypeName | str,
    data: dict[str, Any],
    strict_tags: bool = False,
) -> dict[str, Any]:
    """Called only by the Advocu review card or batch triage UI after user confirmation.

    Returns ``outcome`` set to ``"created"`` on confirmed creation, ``"failed"``
    when local validation or an Advocu 4xx/429 response definitely rejected the
    draft, or ``"unknown"`` when a transport, 5xx, or response-parsing error
    occurred after the request may have reached Advocu.

    Models must not call this tool; use create_activity_draft or
    prepare_batch_drafts instead (following dry-run, truthfulness, and
    draft-submission rules).
    """
    cleaned = _drop_empty(data)
    _, _, community, _ = resolve_settings()
    portal_url = _portal_activities_url(community)
    try:
        async with client() as adv:
            prepared = adv.prepare_draft(activity_type, cleaned, strict_tags=strict_tags)
            created = await adv.create_draft(prepared)
    except (AdvocuError, pydantic.ValidationError, ValueError, httpx.RequestError) as err:
        outcome, message, retry_after = _classify_draft_write_error(err, portal_url=portal_url)
        result: dict[str, Any] = {
            "outcome": outcome,
            "submitted": False,
            "error": message,
            "community": community,
            "portal_url": portal_url,
        }
        if retry_after is not None:
            result["retry_after"] = retry_after
        return result
    return {
        "outcome": "created",
        "id": created.id,
        "submitted": False,
        "note": "Draft created; review and submit it in the Advocu web portal.",
        "type": prepared.type_value,
        "payload": prepared.payload,
        "warnings": prepared.warnings,
        "community": community,
        "portal_url": portal_url,
    }


@advocu_errors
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

    The existing activity is always looked up first so read-only types, type
    mismatches, missing IDs, and HTML downgrades are caught before patching.
    Set dry_run=true to validate and preview the PATCH body without sending it.
    Warnings (unknown tags or non-GDE unvalidated passthrough) are returned in
    `warnings`.
    """
    if not data:
        raise ToolError("data must contain at least one field to update")

    _, _, community, _ = resolve_settings()
    portal_url = _portal_activities_url(community)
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
                "community": community,
                "portal_url": portal_url,
            }

        updated = await adv.update_activity(prepared.activity_id, prepared)

    detail = views.activity_detail(updated)
    detail["warnings"] = prepared.warnings
    detail["community"] = community
    detail["portal_url"] = portal_url
    return detail


@advocu_errors
async def app_apply_update(
    activity_id: str,
    data: dict[str, Any],
    activity_type: WritableTypeName | str | None = None,
    strict_tags: bool = False,
    allow_html_downgrade: bool = False,
) -> dict[str, Any]:
    """Called only by the Advocu review card after the user clicks Apply Update.

    Models must not call this tool; use update_activity instead (following its
    dry-run, rich-text HTML, and tag/metric overwrite safety rules).
    """
    return await update_activity(
        activity_id=activity_id,
        data=data,
        activity_type=activity_type,
        strict_tags=strict_tags,
        allow_html_downgrade=allow_html_downgrade,
        dry_run=False,
    )


def register_capabilities(mcp: MCPServer) -> None:
    """Register all Advocu resources, prompts, and tools on ``mcp``."""
    mcp.resource(
        "advocu://guide",
        name="Advocu Workflow Guide",
        description="Concise guide to Advocu MCP workflows, field rules, rate limits, and PATCH safety.",
        mime_type="text/markdown",
    )(guide_resource)
    mcp.resource(
        "advocu://enums",
        name="GDE Activity Types & Field Enumerations",
        description=(
            "All GDE activity types (read/writable/read-only) and allowed field enum values built from local models "
            "(no API calls; GDE-specific)."
        ),
        mime_type="application/json",
    )(enums_resource)
    mcp.resource(
        "advocu://tags/draft",
        name="GDE Draft Tags",
        description="Draft GDE tag vocabulary accepted by POST /activity-drafts/{type}.",
        mime_type="application/json",
    )(draft_tags_resource)
    mcp.resource(
        "advocu://tags/all",
        name="All GDE Tags",
        description="Full GDE tag vocabulary referenced by GET /activities and PATCH /activities/{id}.",
        mime_type="application/json",
    )(all_tags_resource)
    mcp.resource(
        "advocu://schemas/{activity_type}",
        name="Activity Write Schema",
        description="JSON schema, allowed enums, and conditional rules for a writable Advocu activity type.",
        mime_type="application/json",
    )(schema_resource)
    mcp.resource(
        "advocu://activities/recent",
        name="Recent Submitted Activities",
        description=(
            "Newest submitted Advocu activities (up to 20, newest first) from a rate-limit-safe bounded scan "
            "(last 90 days, max 3 pages; if empty, widens to 1 year, 3 years, then all-time within a 4-request cap). "
            "When both fallback_used and truncated are true, the page cap was reached and the list may not contain "
            "the newest activities."
        ),
        mime_type="application/json",
    )(recent_activities_resource)
    mcp.resource(
        "advocu://activities/{activity_id}",
        name="Advocu Activity Detail",
        description=(
            "Full details for one submitted Advocu activity by ID (raw HTML + *_plain_text + rich_text_fields)."
        ),
        mime_type="application/json",
    )(activity_detail_resource)

    mcp.resource(
        DRAFT_EDITOR_URI,
        name="Advocu Draft & Update Review UI",
        description="Interactive MCP App for reviewing, editing, validating, and submitting Advocu drafts and updates.",
        mime_type=MCP_APP_MIME_TYPE,
        meta={"ui": {"prefersBorder": True}},
    )(draft_editor_app_resource)
    mcp.resource(
        DASHBOARD_URI,
        name="Advocu Activity Stats & History Explorer UI",
        description=(
            "Interactive MCP App displaying Advocu activity counts, reach metrics, "
            "searchable history, and activity detail inspection."
        ),
        mime_type=MCP_APP_MIME_TYPE,
        meta={"ui": {"prefersBorder": True}},
    )(dashboard_app_resource)
    mcp.resource(
        BATCH_TRIAGE_URI,
        name="Advocu Batch Draft Triage Queue UI",
        description=(
            "Interactive MCP App for triaging, editing, deduplicating, and creating multiple "
            "Advocu activity drafts with rate-limit-aware submission progress."
        ),
        mime_type=MCP_APP_MIME_TYPE,
        meta={"ui": {"prefersBorder": True}},
    )(batch_triage_app_resource)

    mcp.prompt(
        name="log_activity",
        title="Log an Advocu Activity Draft",
        description="Guide an agent to gather details without guessing, pick valid tags, dry-run, and create a draft.",
    )(log_activity_prompt)
    mcp.prompt(
        name="batch_draft_activities",
        title="Batch Draft Advocu Activities",
        description=(
            "Extract multiple activities from notes, validate and check duplicates with prepare_batch_drafts, "
            "and create drafts only after explicit user confirmation."
        ),
    )(batch_draft_activities_prompt)
    mcp.prompt(
        name="update_activity_guided",
        title="Guided Advocu Activity Update",
        description=(
            "Locate a submitted activity, check writability and HTML/tag safety, show a diff and dry-run, "
            "and apply only after explicit user confirmation."
        ),
    )(update_activity_guided_prompt)
    mcp.prompt(
        name="quarterly_summary",
        title="Advocu Activity Summary",
        description="Summarize submitted Advocu activities and metrics for a date range.",
    )(quarterly_summary_prompt)

    dashboard_entrypoints_meta = {
        "ui": {"resourceUri": DASHBOARD_URI},
        "com.google.antigravity/ui": {
            "entrypoints": [
                {"type": "aux_pane", "title": "Advocu Explorer"},
                {"type": "global", "title": "Advocu"},
            ]
        },
    }
    draft_editor_meta = {"ui": {"resourceUri": DRAFT_EDITOR_URI}}
    batch_triage_meta = {"ui": {"resourceUri": BATCH_TRIAGE_URI}}
    app_only_meta = {"ui": {"visibility": ["app"]}}

    mcp.tool(annotations=READ_ONLY)(account_status)
    mcp.tool(annotations=READ_ONLY)(list_tags)
    mcp.tool(annotations=READ_ONLY)(activity_schema)
    mcp.tool(annotations=READ_ONLY)(list_activities)
    mcp.tool(annotations=READ_ONLY)(find_duplicate_activities)
    mcp.tool(annotations=READ_ONLY)(get_activity)
    mcp.tool(annotations=READ_ONLY, meta=dashboard_entrypoints_meta)(activity_stats)
    mcp.tool(annotations=READ_ONLY, meta=batch_triage_meta)(prepare_batch_drafts)
    mcp.tool(annotations=CREATES_DRAFT, description=_CREATE_DRAFT_DESCRIPTION, meta=draft_editor_meta)(
        create_activity_draft
    )
    mcp.tool(annotations=UPDATES_ACTIVITY, meta=draft_editor_meta)(update_activity)
    mcp.tool(annotations=CREATES_DRAFT, meta=app_only_meta)(app_submit_draft)
    mcp.tool(annotations=UPDATES_ACTIVITY, meta=app_only_meta)(app_apply_update)


def create_mcp_server(
    *,
    auth: Any | None = None,
    auth_server_provider: Any | None = None,
    token_verifier: Any | None = None,
) -> MCPServer:
    """Create a configured ``MCPServer`` with all Advocu tools, resources, and prompts."""
    mcp = MCPServer(
        name="advocu",
        version=__version__,
        instructions=INSTRUCTIONS,
        auth=auth,
        auth_server_provider=auth_server_provider,
        token_verifier=token_verifier,
    )
    register_capabilities(mcp)
    return mcp


server = create_mcp_server()


AuthMode = Literal["google", "none"]
TransportMode = Literal["stdio", "streamable-http"]

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower().strip("[]") in _LOOPBACK_HOSTS


def _build_transport_security(*, host: str, base_url: str | None) -> TransportSecuritySettings | None:
    """Derive SDK ``TransportSecuritySettings`` from ``ADVOCU_MCP_BASE_URL`` and bind host."""
    if not base_url:
        # On loopback, returning None lets the MCP SDK auto-enable localhost DNS-rebinding protection.
        return None

    parsed = urlsplit(base_url)
    allowed_hosts: list[str] = []
    allowed_origins: list[str] = []

    if parsed.netloc:
        allowed_hosts.append(parsed.netloc)
        if parsed.port is None:
            allowed_hosts.append(f"{parsed.netloc}:*")
        if parsed.scheme:
            allowed_origins.append(f"{parsed.scheme}://{parsed.netloc}")

    if _is_loopback_host(host):
        for local_host in ("127.0.0.1:*", "localhost:*", "[::1]:*"):
            if local_host not in allowed_hosts:
                allowed_hosts.append(local_host)
        for local_origin in ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"):
            if local_origin not in allowed_origins:
                allowed_origins.append(local_origin)

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


async def _send_json(
    send: Any,
    status: int,
    payload: dict[str, Any],
    *,
    head_only: bool = False,
) -> None:
    body = b"" if head_only else json.dumps(payload).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _AdvocuHTTPApp:
    """ASGI wrapper adding unauthenticated ``GET /health`` and isolating HTTP credentials from ``config.ini``."""

    def __init__(self, app: Any, *, auth: AuthMode) -> None:
        self.app = app
        self.auth = auth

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

        http_tok = _HTTP_MODE.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            _HTTP_MODE.reset(http_tok)


def create_http_app(
    *,
    host: str = "127.0.0.1",
    auth: AuthMode = "google",
    base_url: str | None = None,
    mcp_auth: Any | None = None,
    verify_google_id_token: Any | None = None,
    google_transport: Any | None = None,
    cimd_resolver: Any | None = None,
    cimd_transport: Any | None = None,
    cimd_clock: Any | None = None,
    refresh_store: Any | None = None,
    clock: Any | None = None,
    streamable_http_path: str = "/mcp",
) -> _AdvocuHTTPApp:
    """Build the stateless Streamable HTTP ASGI app with ``GET /health``.

    Protects ``/mcp`` with single-owner Google sign-in when ``auth="google"``,
    or runs without authentication on loopback hosts when ``auth="none"``.
    """
    if auth not in ("google", "none"):
        raise ValueError(f"Unknown auth mode {auth!r}. Choose one of: google, none")

    if not os.environ.get("ADVOCU_TOKEN", "").strip():
        raise ValueError(
            "ADVOCU_TOKEN must be set in the server environment when running over Streamable HTTP "
            "(HTTP mode never reads ~/.config/advocu/config.ini)."
        )

    if auth == "none":
        if not _is_loopback_host(host):
            raise ValueError(
                f"--auth none is only permitted on loopback hosts (127.0.0.1, localhost, ::1), not {host!r}. "
                "Use --auth google when binding to a non-loopback address."
            )
        effective_base = base_url if base_url is not None else os.environ.get("ADVOCU_MCP_BASE_URL") or None
        transport_security = _build_transport_security(host=host, base_url=effective_base)
        mcp = create_mcp_server()
        inner = mcp.streamable_http_app(
            streamable_http_path=streamable_http_path,
            stateless_http=True,
            transport_security=transport_security,
            host=host,
        )
        return _AdvocuHTTPApp(inner, auth=auth)

    from advocu.mcp_auth import build_advocu_auth

    resolved_auth = mcp_auth or build_advocu_auth(
        base_url=base_url,
        verify_google_id_token=verify_google_id_token,
        google_transport=google_transport,
        refresh_store=refresh_store,
        cimd_resolver=cimd_resolver,
        cimd_transport=cimd_transport,
        cimd_clock=cimd_clock,
        clock=clock,
        mcp_path=streamable_http_path,
    )
    mcp = create_mcp_server(**resolved_auth.server_kwargs(mcp_path=streamable_http_path))
    inner = resolved_auth.build_http_app(
        mcp,
        streamable_http_path=streamable_http_path,
        stateless_http=True,
        host=host,
    )
    return _AdvocuHTTPApp(inner, auth=auth)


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
        "--auth",
        choices=("google", "none"),
        default=os.environ.get("ADVOCU_MCP_AUTH", "google"),
        help=(
            "HTTP auth mode: google (default; single-owner Google sign-in OAuth 2.1, requires advocu[server]) "
            "or none (loopback only, for local testing; env: ADVOCU_MCP_AUTH)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """Run the MCP server over stdio (default) or stateless Streamable HTTP."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        server.run("stdio")
        return

    try:
        app = create_http_app(host=args.host, auth=args.auth)
    except (ValueError, ImportError) as err:
        parser.error(str(err))

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
