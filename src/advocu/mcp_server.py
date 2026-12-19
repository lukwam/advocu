"""advocu-mcp: an MCP server for the Advocu Personal API.

Requires the ``mcp`` extra::

    pip install "advocu[mcp]"
    claude mcp add advocu -- advocu-mcp

Runs locally over stdio. The Personal API token comes from ``ADVOCU_TOKEN``
or your active ``advocu`` profile (``advocu auth login``); it is never
returned or logged.
"""

import functools
import logging
import os
import warnings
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
from advocu import views
from advocu.models import WRITE_MODELS
from advocu.models import describe_write_schema
from advocu.models import resolve_writable_type
from advocu.stats import summarize_activities
from advocu.tags import search_tags
from advocu.transport import DEFAULT_COMMUNITY
from advocu.views import RICH_TEXT_FIELDS
from advocu.views import find_html_downgrades

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp_types import ToolAnnotations
except ImportError as err:  # pragma: no cover
    raise ImportError(
        'advocu-mcp needs the mcp extra. Install it with: pip install "advocu[mcp]"',
        name=err.name,
    ) from err

INSTRUCTIONS = """\
Tools for the Advocu Personal API (default community: GDE): inspect submitted
activities, compute activity statistics, browse valid tags and field schemas,
create activity drafts, and partially update existing activities.

Before calling create_activity_draft or update_activity, use activity_schema
to check allowed fields/enums and list_tags to pick valid tags (drafts use the
86-tag 'draft' vocabulary; updates use the 331-tag 'all' vocabulary). You can
pass dry_run=true to validate a payload before sending it to Advocu.

Important PATCH behavior (update_activity):
- PATCH overwrites submitted records.
- Sending `tags` or `metrics` replaces the entire stored list/object (to add a
  tag, fetch the current activity first and send the full updated tag list).
- Sending a rich-text field (description, additionalInfo, whyIsSignificant,
  productDescription, additionalLinks) replaces the stored HTML. get_activity
  returns both the raw HTML field and its *_plain_text twin plus
  `rich_text_fields`. Replacing stored HTML with plain text is refused unless
  allow_html_downgrade=true.

Drafts created via create_activity_draft land in the user's Advocu drafts for
review and submission in the web UI; the API cannot read, submit or delete
drafts, and github-repository / youtube-video activities are read-only.

Authentication uses the user's Advocu Personal API token from ADVOCU_TOKEN or
their active `advocu` CLI profile (`advocu auth login`).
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


def resolve_settings() -> tuple[str | None, str, str, str]:
    """Return ``(token, token_source, community, community_source)``."""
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


def client() -> AsyncAdvocuClient:
    """Return an async client configured from environment or advocu profile."""
    token, _, community, _ = resolve_settings()
    return AsyncAdvocuClient(token=token, community=community, rate_limiter=_RATE_LIMITER)


def _unique_warnings(records: list[warnings.WarningMessage]) -> list[str]:
    seen: list[str] = []
    for rec in records:
        msg = str(rec.message)
        if msg not in seen:
            seen.append(msg)
    return seen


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
            raise ToolError(f"Not found: {err}") from None
        except AdvocuRateLimitError as err:
            wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else " Try again later."
            raise ToolError("Advocu is rate limiting requests (30 requests/minute per IP)." + wait) from None
        except AdvocuValidationError as err:
            raise ToolError(f"Advocu rejected the request payload: {err}") from None
        except AdvocuParseError as err:
            raise ToolError(
                f"Advocu's response wasn't in the expected format; the API may have changed. {err}"
            ) from None
        except AdvocuHTTPError as err:
            raise ToolError(f"Advocu returned an error (HTTP {err.status_code or 'unknown'}).") from None
        except pydantic.ValidationError as err:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
                for e in err.errors(include_url=False, include_input=False)
            )
            raise ToolError(f"Invalid payload: {problems}") from None
        except ValueError as err:
            raise ToolError(str(err)) from None

    return wrapper


def tool(annotations: ToolAnnotations = READ_ONLY):
    def decorator(fn):
        return server.tool(annotations=annotations)(advocu_errors(fn))

    return decorator


# Discovery & account status


@tool(READ_ONLY)
async def account_status(verify: bool = True) -> dict[str, Any]:
    """Check whether an Advocu Personal API token is configured, which community
    slug is active, and (when verify is true) whether Advocu accepts the token.
    Never returns the token itself.
    """
    token, token_source, community, community_source = resolve_settings()
    result: dict[str, Any] = {
        "configured": bool(token),
        "token_source": token_source,
        "community": community,
        "community_source": community_source,
    }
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
    existing activities.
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
    activity_type: ActivityTypeName | None = None,
    tag: str | None = None,
    include_archived: bool = True,
    fetch_all: bool = True,
    page: int = 0,
    size: int = 100,
    max_pages: int = 20,
    include_details: bool = False,
) -> list[dict[str, Any]]:
    """List the user's Advocu activities, sorted by submission date ascending.

    from_date (inclusive), to_date (exclusive) and updated_after accept
    YYYY-MM-DD or ISO-8601 UTC timestamps. activity_type, tag and
    include_archived filter client-side. Set include_details=true to return full
    activity payloads (including raw rich-text HTML and *_plain_text twins)
    instead of compact summaries.
    """
    bounded_size = max(1, min(size, 100))
    bounded_pages = max(1, min(max_pages, 50))
    async with client() as adv:
        if fetch_all:
            items = await adv.activities(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page_size=bounded_size,
                max_pages=bounded_pages,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            )
        else:
            batch = await adv.activities_page(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page=page,
                size=bounded_size,
            )
            items = filter_activities(
                batch.content,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            )
    return [views.activity_detail(a) if include_details else views.activity_summary(a) for a in items]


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
    activity_type: ActivityTypeName | None = None,
    tag: str | None = None,
    include_archived: bool = True,
) -> dict[str, Any]:
    """Summarize the user's Advocu activities: total/active/archived/public/private
    counts, counts by activity type, year and tag, and summed metrics (readers,
    attendees, time spent, views, stars, etc.).
    """
    async with client() as adv:
        items = await adv.activities(
            from_date=from_date,
            to_date=to_date,
            updated_after=updated_after,
            activity_type=activity_type,
            tag=tag,
            include_archived=include_archived,
        )
    return views.stats_view(summarize_activities(items))


# Writing drafts & patching activities


@tool(CREATES_DRAFT)
async def create_activity_draft(
    activity_type: WritableTypeName,
    data: dict[str, Any],
    strict_tags: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a new Advocu activity draft via POST /activity-drafts/{type}.

    Drafts appear in the user's Advocu web UI for review and submission (the
    API cannot read, submit or delete drafts). Call activity_schema and
    list_tags(scope='draft') first to verify field names, enums and tags.
    Set dry_run=true to validate and preview the exact JSON payload without
    sending a request. Any unknown-tag warnings are returned in `warnings`.
    """
    resolved = resolve_writable_type(activity_type)
    model = WRITE_MODELS[resolved].model_validate(data)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        payload = model.to_payload(for_draft=True, strict_tags=strict_tags)
        if dry_run:
            return {
                "dry_run": True,
                "type": resolved.value,
                "payload": payload,
                "warnings": _unique_warnings(caught),
            }
        async with client() as adv:
            created = await adv.create_draft(resolved, model, strict_tags=strict_tags)
    return {
        "id": created.id,
        "type": resolved.value,
        "payload": payload,
        "warnings": _unique_warnings(caught),
    }


@tool(UPDATES_ACTIVITY)
async def update_activity(
    activity_id: str,
    data: dict[str, Any],
    activity_type: WritableTypeName | None = None,
    strict_tags: bool = False,
    allow_html_downgrade: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Partially update an existing Advocu activity via PATCH /activities/{activityId}.

    WARNING — destructive overwrite behavior:
    - PATCH overwrites submitted records. Only the 7 writable activity types can
      be updated (github-repository and youtube-video are read-only and refused).
    - Sending `tags` or `metrics` replaces the entire stored value (to add a tag,
      fetch the current tags with get_activity and send the full list).
    - Sending a rich-text field (description, additionalInfo, whyIsSignificant,
      productDescription, additionalLinks) replaces the stored HTML. Replacing
      stored HTML markup with plain text is refused unless
      allow_html_downgrade=true.

    When activity_type is omitted, the activity is looked up first so the payload
    is always validated against its write schema. Set dry_run=true to validate
    and preview the PATCH body without sending it. Unknown-tag warnings are
    returned in `warnings`.
    """
    if not data:
        raise ToolError("data must contain at least one field to update")

    touches_rich_text = any(k in data for k in RICH_TEXT_FIELDS)
    needs_lookup = activity_type is None or (touches_rich_text and not allow_html_downgrade)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        async with client() as adv:
            existing = await adv.activity(activity_id) if needs_lookup else None
            if existing is not None:
                if not existing.is_writable:
                    raise ToolError(
                        f"Activity {activity_id!r} has type {existing.type_value!r}, "
                        "which is read-only and cannot be updated."
                    )
                resolved = resolve_writable_type(activity_type or existing.type_value)
            else:
                assert activity_type is not None
                resolved = resolve_writable_type(activity_type)

            model = WRITE_MODELS[resolved].model_validate(data)
            payload = model.to_payload(for_draft=False, strict_tags=strict_tags)
            if not payload:
                raise ToolError("data must contain at least one non-null field to update")

            if existing is not None and not allow_html_downgrade:
                downgraded = find_html_downgrades(existing, payload)
                if downgraded:
                    fields_text = ", ".join(downgraded)
                    raise ToolError(
                        f"Refusing to overwrite HTML markup in {fields_text} with plain text. "
                        "Send HTML markup (check get_activity for the stored HTML) or pass "
                        "allow_html_downgrade=true to replace it intentionally."
                    )

            if dry_run:
                return {
                    "dry_run": True,
                    "id": activity_id,
                    "type": resolved.value,
                    "body": {"data": payload},
                    "warnings": _unique_warnings(caught),
                }

            updated = await adv.update_activity(
                activity_id,
                model,
                activity_type=resolved,
                strict_tags=strict_tags,
                allow_html_downgrade=allow_html_downgrade,
            )

    detail = views.activity_detail(updated)
    detail["warnings"] = _unique_warnings(caught)
    return detail


def main() -> None:
    """Run the MCP server over stdio."""
    server.run("stdio")


if __name__ == "__main__":
    main()
