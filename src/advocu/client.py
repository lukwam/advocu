"""Advocu Personal API clients.

``AdvocuClient`` is synchronous and ``AsyncAdvocuClient`` is its asyncio twin:
same methods, same arguments, same results, but awaited. Both run the
operations defined once in ``_Operations``.
"""

import datetime
import re
import warnings
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from typing import overload

import httpx

from advocu import __version__
from advocu.exceptions import AdvocuAuthenticationError
from advocu.exceptions import AdvocuNotFoundError
from advocu.models import WRITE_MODELS
from advocu.models import Activity
from advocu.models import ActivityPage
from advocu.models import ActivityType
from advocu.models import AdvocuWriteModel
from advocu.models import ContentCreationWrite
from advocu.models import DraftCreated
from advocu.models import InteractionWithGooglersWrite
from advocu.models import MentoringWrite
from advocu.models import ProductFeedbackGivenWrite
from advocu.models import PublicSpeakingWrite
from advocu.models import StoriesWrite
from advocu.models import WorkshopWrite
from advocu.models import WritableActivityType
from advocu.models import parse
from advocu.models import resolve_writable_type
from advocu.tags import should_validate_gde_tags
from advocu.transport import ADVOCU_API_ROOT
from advocu.transport import DEFAULT_COMMUNITY
from advocu.transport import DEFAULT_RATE_LIMIT
from advocu.transport import Operation
from advocu.transport import RateLimiter
from advocu.transport import Request
from advocu.transport import Settings
from advocu.transport import run_async
from advocu.transport import run_sync
from advocu.views import RICH_TEXT_FIELDS
from advocu.views import RICH_TEXT_INPUT_KEYS
from advocu.views import find_html_downgrades

USER_AGENT = f"advocu/{__version__} (+https://github.com/lukwam/advocu)"

_COMMUNITY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ACTIVITY_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]+$")

DateInput = datetime.datetime | datetime.date | str | None


def validate_community(community: str) -> str:
    """Validate an Advocu community slug (e.g. ``gde``)."""
    slug = community.strip()
    if not slug or not _COMMUNITY_RE.match(slug):
        raise ValueError(f"Invalid community slug {community!r}: use letters, digits, '-' or '_'")
    return slug


def validate_activity_id(activity_id: str) -> str:
    """Validate an activity ID before placing it into a request URL path."""
    value = activity_id.strip()
    if not value or ".." in value or not _ACTIVITY_ID_RE.match(value):
        raise ValueError(f"Invalid activity ID {activity_id!r}")
    return value


def _format_timestamp(value: DateInput, *, name: str) -> str | None:
    """Normalize a date, datetime or ISO string to an ISO-8601 UTC timestamp."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, datetime.date):
        return f"{value.isoformat()}T00:00:00Z"
    text = value.strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            datetime.date.fromisoformat(text)
        except ValueError as err:
            raise ValueError(f"Invalid {name} date {value!r}: {err}") from None
        return f"{text}T00:00:00Z"
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as err:
        raise ValueError(f"Invalid {name} timestamp {value!r}: {err}") from None
    dt = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_activity_type(activity_type: ActivityType | str | None) -> str | None:
    """Validate and return an ``ActivityType`` string value, or ``None``."""
    if activity_type is None:
        return None
    if isinstance(activity_type, ActivityType):
        return activity_type.value
    text = activity_type.strip()
    valid = {t.value for t in ActivityType}
    if text not in valid:
        raise ValueError(f"Unknown activity type {activity_type!r}. Choose one of: {', '.join(sorted(valid))}")
    return text


def filter_activities(
    activities: Iterable[Activity],
    *,
    activity_type: ActivityType | str | None = None,
    tag: str | None = None,
    include_archived: bool = True,
) -> list[Activity]:
    """Filter activities client-side by type, tag (case-insensitive) and archive status."""
    wanted_type = normalize_activity_type(activity_type)
    wanted_tag = tag.strip().casefold() if tag else None
    results: list[Activity] = []
    for item in activities:
        if wanted_type and item.type_value != wanted_type:
            continue
        if not include_archived and item.is_archived:
            continue
        if wanted_tag and not any(t.strip().casefold() == wanted_tag for t in item.tags):
            continue
        results.append(item)
    return results


@dataclass
class PreparedUpdate:
    """Validated PATCH payload returned by ``prepare_update``."""

    activity_id: str
    activity_type: WritableActivityType
    payload: dict[str, Any]
    warnings: list[str]


def _touches_rich_text(data: AdvocuWriteModel | Mapping[str, Any]) -> bool:
    """Return True if ``data`` sets any Advocu rich-text field."""
    if isinstance(data, AdvocuWriteModel):
        dumped = data.model_dump(mode="json", by_alias=True, exclude_none=True)
        return any(key in RICH_TEXT_FIELDS for key in dumped)
    if isinstance(data, Mapping):
        return any(key in RICH_TEXT_INPUT_KEYS and value is not None for key, value in data.items())
    return False


def _build_write_payload(
    data: AdvocuWriteModel | Mapping[str, Any],
    *,
    activity_type: WritableActivityType | str | None,
    for_draft: bool,
    strict_tags: bool,
    validate_tag_list: bool = True,
) -> tuple[WritableActivityType, dict[str, Any], list[str]]:
    """Validate and serialize a draft or PATCH payload against ``WRITE_MODELS``."""
    if isinstance(data, AdvocuWriteModel):
        resolved = data.activity_type
        if activity_type is not None:
            expected = resolve_writable_type(activity_type)
            if expected != resolved:
                raise ValueError(
                    f"Payload model is for {resolved.value!r}, which does not match activity_type {expected.value!r}"
                )
        payload, tag_warnings = data.to_payload_with_warnings(
            for_draft=for_draft,
            strict_tags=strict_tags,
            validate_tag_list=validate_tag_list,
        )
        return resolved, payload, tag_warnings

    if not isinstance(data, Mapping):
        raise TypeError("data must be an AdvocuWriteModel or a mapping")

    if activity_type is None:
        raise ValueError("activity_type is required to validate a dict payload")

    resolved = resolve_writable_type(activity_type)
    model = WRITE_MODELS[resolved].model_validate(dict(data))
    payload, tag_warnings = model.to_payload_with_warnings(
        for_draft=for_draft,
        strict_tags=strict_tags,
        validate_tag_list=validate_tag_list,
    )
    return resolved, payload, tag_warnings


class _Operations:
    """Every Advocu API operation, written once as generators (see transport.py)."""

    def __init__(
        self,
        token: str | None = None,
        community: str = DEFAULT_COMMUNITY,
        *,
        base_url: str | None = None,
        user_agent: str = USER_AGENT,
        retries: int = 3,
        backoff: float = 0.5,
        rate_limit: int | None = DEFAULT_RATE_LIMIT,
        rate_limiter: RateLimiter | None = None,
        strict_tags: bool = False,
    ):
        clean_token = token.strip() if isinstance(token, str) else None
        self.community = validate_community(community)
        resolved_base = (base_url or f"{ADVOCU_API_ROOT}/{self.community}").rstrip("/")
        self.strict_tags = strict_tags
        limiter = rate_limiter if rate_limiter is not None else RateLimiter(max_requests=rate_limit)
        self._settings = Settings(
            token=clean_token or None,
            user_agent=user_agent,
            base_url=resolved_base,
            retries=retries,
            backoff=backoff,
            rate_limiter=limiter,
        )

    @property
    def base_url(self) -> str:
        return self._settings.base_url

    @property
    def has_token(self) -> bool:
        return bool(self._settings.token)

    def _require_token(self) -> None:
        if not self._settings.token:
            raise AdvocuAuthenticationError(
                "No Advocu Personal API token configured. Pass token=..., set ADVOCU_TOKEN, or run `advocu auth login`."
            )

    def _op_activities_page(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page: int = 0,
        size: int = 10,
    ) -> Operation[ActivityPage]:
        self._require_token()
        if page < 0:
            raise ValueError("page must be >= 0")
        if not 1 <= size <= 100:
            raise ValueError("size must be between 1 and 100")
        params = {
            "from": _format_timestamp(from_date, name="from_date"),
            "to": _format_timestamp(to_date, name="to_date"),
            "updatedAfter": _format_timestamp(updated_after, name="updated_after"),
            "page": page,
            "size": size,
        }
        raw = yield Request("/activities", method="GET", params=params)
        return parse(ActivityPage, raw, page=page, size=size)

    def _op_activities(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page_size: int = 100,
        max_pages: int | None = None,
        activity_type: ActivityType | str | None = None,
        tag: str | None = None,
        include_archived: bool = True,
    ) -> Operation[list[Activity]]:
        self._require_token()
        if max_pages is not None and max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        # Validate filter value before issuing any requests.
        normalize_activity_type(activity_type)

        collected: list[Activity] = []
        page_num = 0
        while max_pages is None or page_num < max_pages:
            batch = yield from self._op_activities_page(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page=page_num,
                size=page_size,
            )
            collected.extend(
                filter_activities(
                    batch.content,
                    activity_type=activity_type,
                    tag=tag,
                    include_archived=include_archived,
                )
            )
            if not batch.has_more:
                break
            page_num += 1
        return collected

    def _op_activity(
        self,
        activity_id: str,
        *,
        from_date: DateInput = None,
        to_date: DateInput = None,
        page_size: int = 100,
    ) -> Operation[Activity]:
        target = validate_activity_id(activity_id)
        self._require_token()
        page_num = 0
        while True:
            batch = yield from self._op_activities_page(
                from_date=from_date,
                to_date=to_date,
                page=page_num,
                size=page_size,
            )
            for item in batch.content:
                if item.activityId == target:
                    return item
            if not batch.has_more:
                break
            page_num += 1
        raise AdvocuNotFoundError(f"Activity {target!r} was not found", status_code=404)

    def _op_prepare_update(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> Operation[PreparedUpdate]:
        clean_id = validate_activity_id(activity_id)
        use_strict = self.strict_tags if strict_tags is None else strict_tags

        explicit_type: WritableActivityType | None
        if isinstance(data, AdvocuWriteModel):
            explicit_type = data.activity_type
            if activity_type is not None:
                expected = resolve_writable_type(activity_type)
                if expected != explicit_type:
                    raise ValueError(
                        f"Payload model is for {explicit_type.value!r}, which does not match "
                        f"activity_type {expected.value!r}"
                    )
        elif isinstance(data, Mapping):
            explicit_type = resolve_writable_type(activity_type) if activity_type is not None else None
        else:
            raise TypeError("data must be an AdvocuWriteModel or a mapping")

        needs_lookup = explicit_type is None or (_touches_rich_text(data) and not allow_html_downgrade)
        existing: Activity | None = None
        if needs_lookup:
            existing = yield from self._op_activity(clean_id)
            if not existing.is_writable:
                raise ValueError(
                    f"Activity {clean_id!r} has type {existing.type_value!r}, which is read-only and cannot be updated"
                )
            actual_type = resolve_writable_type(existing.type_value)
            if explicit_type is not None and explicit_type != actual_type:
                raise ValueError(
                    f"Activity {clean_id!r} has type {actual_type.value!r}, which does not match "
                    f"activity_type {explicit_type.value!r}"
                )
            resolved_type = actual_type
        else:
            assert explicit_type is not None
            resolved_type = explicit_type

        resolved, payload, tag_warnings = _build_write_payload(
            data,
            activity_type=resolved_type,
            for_draft=False,
            strict_tags=use_strict,
            validate_tag_list=should_validate_gde_tags(self.community, strict=use_strict),
        )
        if not payload:
            raise ValueError("Update payload has no fields to change")

        if existing is not None and not allow_html_downgrade:
            downgraded = find_html_downgrades(existing, payload)
            if downgraded:
                fields_text = ", ".join(downgraded)
                raise ValueError(
                    f"Refusing to overwrite HTML markup in {fields_text} with plain text. "
                    "Send HTML markup or pass allow_html_downgrade=True to replace it intentionally."
                )

        return PreparedUpdate(
            activity_id=clean_id,
            activity_type=resolved,
            payload=payload,
            warnings=tag_warnings,
        )

    def _op_update_activity(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> Operation[Activity]:
        self._require_token()
        prepared = yield from self._op_prepare_update(
            activity_id,
            data,
            activity_type=activity_type,
            strict_tags=strict_tags,
            allow_html_downgrade=allow_html_downgrade,
        )
        for message in prepared.warnings:
            warnings.warn(message, UserWarning, stacklevel=3)

        raw = yield Request(
            f"/activities/{prepared.activity_id}",
            method="PATCH",
            json={"data": prepared.payload},
            not_found=f"Activity {prepared.activity_id!r} was not found",
        )
        return parse(Activity, raw)

    def _op_create_draft(
        self,
        draft_or_type: AdvocuWriteModel | WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any] | None = None,
        *,
        strict_tags: bool | None = None,
    ) -> Operation[DraftCreated]:
        self._require_token()
        use_strict = self.strict_tags if strict_tags is None else strict_tags
        validate_tags_flag = should_validate_gde_tags(self.community, strict=use_strict)
        if isinstance(draft_or_type, AdvocuWriteModel):
            if data is not None:
                raise TypeError("Pass either a write model or (activity_type, data), not both")
            resolved, payload, tag_warnings = _build_write_payload(
                draft_or_type,
                activity_type=None,
                for_draft=True,
                strict_tags=use_strict,
                validate_tag_list=validate_tags_flag,
            )
        else:
            if data is None:
                raise TypeError("data is required when passing activity_type")
            resolved, payload, tag_warnings = _build_write_payload(
                data,
                activity_type=draft_or_type,
                for_draft=True,
                strict_tags=use_strict,
                validate_tag_list=validate_tags_flag,
            )
        for message in tag_warnings:
            warnings.warn(message, UserWarning, stacklevel=3)
        raw = yield Request(
            f"/activity-drafts/{resolved.value}",
            method="POST",
            json=payload,
        )
        return parse(DraftCreated, raw)

    def _op_verify_token(self) -> Operation[bool]:
        yield from self._op_activities_page(page=0, size=1)
        return True


class AdvocuClient(_Operations):
    """Synchronous client for the Advocu Personal API.

    Authenticate with your Personal API token from Advocu -> Settings ->
    Integrations -> Personal API. The community slug defaults to ``"gde"``.

    Rate limiting (30 req/min) is respected automatically via a sliding window,
    and 429 / transient server errors are retried with exponential backoff.
    Pass a shared ``RateLimiter`` via ``rate_limiter`` to coordinate limits
    across multiple client instances. Pass your own ``httpx.Client`` as
    ``http_client`` to control transport details; it is used as-is and not
    closed by ``close()``.
    """

    def __init__(
        self,
        token: str | None = None,
        community: str = DEFAULT_COMMUNITY,
        *,
        base_url: str | None = None,
        http_client: httpx.Client | None = None,
        timeout: float = 30,
        user_agent: str = USER_AGENT,
        retries: int = 3,
        backoff: float = 0.5,
        rate_limit: int | None = DEFAULT_RATE_LIMIT,
        rate_limiter: RateLimiter | None = None,
        strict_tags: bool = False,
    ):
        super().__init__(
            token=token,
            community=community,
            base_url=base_url,
            user_agent=user_agent,
            retries=retries,
            backoff=backoff,
            rate_limit=rate_limit,
            rate_limiter=rate_limiter,
            strict_tags=strict_tags,
        )
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout, follow_redirects=False)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "AdvocuClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def activities_page(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page: int = 0,
        size: int = 10,
    ) -> ActivityPage:
        """Fetch one page of activities from ``GET /activities``."""
        return run_sync(
            self._http,
            self._settings,
            self._op_activities_page(from_date, to_date, updated_after, page=page, size=size),
        )

    def activities(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page_size: int = 100,
        max_pages: int | None = None,
        activity_type: ActivityType | str | None = None,
        tag: str | None = None,
        include_archived: bool = True,
    ) -> list[Activity]:
        """Fetch all matching activities across pages from ``GET /activities``."""
        return run_sync(
            self._http,
            self._settings,
            self._op_activities(
                from_date,
                to_date,
                updated_after,
                page_size=page_size,
                max_pages=max_pages,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            ),
        )

    def activity(
        self,
        activity_id: str,
        *,
        from_date: DateInput = None,
        to_date: DateInput = None,
        page_size: int = 100,
    ) -> Activity:
        """Find one activity by ``activityId`` by scanning ``GET /activities``."""
        return run_sync(
            self._http,
            self._settings,
            self._op_activity(activity_id, from_date=from_date, to_date=to_date, page_size=page_size),
        )

    def prepare_update(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> PreparedUpdate:
        """Validate and prepare a PATCH payload without sending it.

        Looks up the existing activity whenever ``activity_type`` is omitted or
        a rich-text field is being updated (unless ``allow_html_downgrade=True``),
        verifies writability and type agreement, validates against
        ``WRITE_MODELS``, and guards against overwriting stored HTML with plain
        text.
        """
        return run_sync(
            self._http,
            self._settings,
            self._op_prepare_update(
                activity_id,
                data,
                activity_type=activity_type,
                strict_tags=strict_tags,
                allow_html_downgrade=allow_html_downgrade,
            ),
        )

    def update_activity(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> Activity:
        """Partially update an activity via ``PATCH /activities/{activityId}``.

        Looks up the existing activity whenever ``activity_type`` is omitted or
        a rich-text field is being updated (unless ``allow_html_downgrade=True``),
        refuses read-only types (``github-repository`` / ``youtube-video``) and
        type mismatches, validates with ``WRITE_MODELS``, and refuses replacing
        stored HTML with plain text unless ``allow_html_downgrade=True``.
        Treat ``tags`` and ``metrics`` as replacing existing values rather than
        merging (send the full list to add a tag safely).
        """
        return run_sync(
            self._http,
            self._settings,
            self._op_update_activity(
                activity_id,
                data,
                activity_type=activity_type,
                strict_tags=strict_tags,
                allow_html_downgrade=allow_html_downgrade,
            ),
        )

    @overload
    def create_draft(
        self,
        draft_or_type: AdvocuWriteModel,
        data: None = None,
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated: ...

    @overload
    def create_draft(
        self,
        draft_or_type: WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated: ...

    def create_draft(
        self,
        draft_or_type: AdvocuWriteModel | WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any] | None = None,
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create an activity draft via ``POST /activity-drafts/{type}``."""
        return run_sync(
            self._http,
            self._settings,
            self._op_create_draft(draft_or_type, data, strict_tags=strict_tags),
        )

    def create_content_creation_draft(
        self,
        data: ContentCreationWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``content-creation`` activity draft."""
        return self.create_draft(WritableActivityType.CONTENT_CREATION, data, strict_tags=strict_tags)

    def create_interaction_draft(
        self,
        data: InteractionWithGooglersWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create an ``interaction-with-googlers`` activity draft."""
        return self.create_draft(WritableActivityType.INTERACTION_WITH_GOOGLERS, data, strict_tags=strict_tags)

    def create_mentoring_draft(
        self,
        data: MentoringWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``mentoring`` activity draft."""
        return self.create_draft(WritableActivityType.MENTORING, data, strict_tags=strict_tags)

    def create_product_feedback_draft(
        self,
        data: ProductFeedbackGivenWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``product-feedback-given`` activity draft."""
        return self.create_draft(WritableActivityType.PRODUCT_FEEDBACK_GIVEN, data, strict_tags=strict_tags)

    def create_public_speaking_draft(
        self,
        data: PublicSpeakingWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``public-speaking`` activity draft."""
        return self.create_draft(WritableActivityType.PUBLIC_SPEAKING, data, strict_tags=strict_tags)

    def create_story_draft(
        self,
        data: StoriesWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``stories`` activity draft."""
        return self.create_draft(WritableActivityType.STORIES, data, strict_tags=strict_tags)

    def create_workshop_draft(
        self,
        data: WorkshopWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``workshop`` activity draft."""
        return self.create_draft(WritableActivityType.WORKSHOP, data, strict_tags=strict_tags)

    def verify_token(self) -> bool:
        """Check whether the configured token is accepted by Advocu."""
        return run_sync(self._http, self._settings, self._op_verify_token())


class AsyncAdvocuClient(_Operations):
    """Asyncio client for the Advocu Personal API: the same methods as
    ``AdvocuClient``, awaited.

        async with AsyncAdvocuClient(token="...") as client:
            activities = await client.activities()
    """

    def __init__(
        self,
        token: str | None = None,
        community: str = DEFAULT_COMMUNITY,
        *,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 30,
        user_agent: str = USER_AGENT,
        retries: int = 3,
        backoff: float = 0.5,
        rate_limit: int | None = DEFAULT_RATE_LIMIT,
        rate_limiter: RateLimiter | None = None,
        strict_tags: bool = False,
    ):
        super().__init__(
            token=token,
            community=community,
            base_url=base_url,
            user_agent=user_agent,
            retries=retries,
            backoff=backoff,
            rate_limit=rate_limit,
            rate_limiter=rate_limiter,
            strict_tags=strict_tags,
        )
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncAdvocuClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def activities_page(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page: int = 0,
        size: int = 10,
    ) -> ActivityPage:
        """Fetch one page of activities from ``GET /activities``."""
        return await run_async(
            self._http,
            self._settings,
            self._op_activities_page(from_date, to_date, updated_after, page=page, size=size),
        )

    async def activities(
        self,
        from_date: DateInput = None,
        to_date: DateInput = None,
        updated_after: DateInput = None,
        *,
        page_size: int = 100,
        max_pages: int | None = None,
        activity_type: ActivityType | str | None = None,
        tag: str | None = None,
        include_archived: bool = True,
    ) -> list[Activity]:
        """Fetch all matching activities across pages from ``GET /activities``."""
        return await run_async(
            self._http,
            self._settings,
            self._op_activities(
                from_date,
                to_date,
                updated_after,
                page_size=page_size,
                max_pages=max_pages,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            ),
        )

    async def activity(
        self,
        activity_id: str,
        *,
        from_date: DateInput = None,
        to_date: DateInput = None,
        page_size: int = 100,
    ) -> Activity:
        """Find one activity by ``activityId`` by scanning ``GET /activities``."""
        return await run_async(
            self._http,
            self._settings,
            self._op_activity(activity_id, from_date=from_date, to_date=to_date, page_size=page_size),
        )

    async def prepare_update(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> PreparedUpdate:
        """Validate and prepare a PATCH payload without sending it."""
        return await run_async(
            self._http,
            self._settings,
            self._op_prepare_update(
                activity_id,
                data,
                activity_type=activity_type,
                strict_tags=strict_tags,
                allow_html_downgrade=allow_html_downgrade,
            ),
        )

    async def update_activity(
        self,
        activity_id: str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> Activity:
        """Partially update an activity via ``PATCH /activities/{activityId}``."""
        return await run_async(
            self._http,
            self._settings,
            self._op_update_activity(
                activity_id,
                data,
                activity_type=activity_type,
                strict_tags=strict_tags,
                allow_html_downgrade=allow_html_downgrade,
            ),
        )

    @overload
    async def create_draft(
        self,
        draft_or_type: AdvocuWriteModel,
        data: None = None,
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated: ...

    @overload
    async def create_draft(
        self,
        draft_or_type: WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated: ...

    async def create_draft(
        self,
        draft_or_type: AdvocuWriteModel | WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any] | None = None,
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create an activity draft via ``POST /activity-drafts/{type}``."""
        return await run_async(
            self._http,
            self._settings,
            self._op_create_draft(draft_or_type, data, strict_tags=strict_tags),
        )

    async def create_content_creation_draft(
        self,
        data: ContentCreationWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``content-creation`` activity draft."""
        return await self.create_draft(WritableActivityType.CONTENT_CREATION, data, strict_tags=strict_tags)

    async def create_interaction_draft(
        self,
        data: InteractionWithGooglersWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create an ``interaction-with-googlers`` activity draft."""
        return await self.create_draft(WritableActivityType.INTERACTION_WITH_GOOGLERS, data, strict_tags=strict_tags)

    async def create_mentoring_draft(
        self,
        data: MentoringWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``mentoring`` activity draft."""
        return await self.create_draft(WritableActivityType.MENTORING, data, strict_tags=strict_tags)

    async def create_product_feedback_draft(
        self,
        data: ProductFeedbackGivenWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``product-feedback-given`` activity draft."""
        return await self.create_draft(WritableActivityType.PRODUCT_FEEDBACK_GIVEN, data, strict_tags=strict_tags)

    async def create_public_speaking_draft(
        self,
        data: PublicSpeakingWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``public-speaking`` activity draft."""
        return await self.create_draft(WritableActivityType.PUBLIC_SPEAKING, data, strict_tags=strict_tags)

    async def create_story_draft(
        self,
        data: StoriesWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``stories`` activity draft."""
        return await self.create_draft(WritableActivityType.STORIES, data, strict_tags=strict_tags)

    async def create_workshop_draft(
        self,
        data: WorkshopWrite | Mapping[str, Any],
        *,
        strict_tags: bool | None = None,
    ) -> DraftCreated:
        """Create a ``workshop`` activity draft."""
        return await self.create_draft(WritableActivityType.WORKSHOP, data, strict_tags=strict_tags)

    async def verify_token(self) -> bool:
        """Check whether the configured token is accepted by Advocu."""
        return await run_async(self._http, self._settings, self._op_verify_token())
