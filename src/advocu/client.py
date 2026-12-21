"""Advocu Personal API clients.

``AdvocuClient`` is synchronous and ``AsyncAdvocuClient`` is its asyncio twin:
the same operations awaited, except ``prepare_draft`` stays synchronous and
``close()`` is ``aclose()``. Both run the operations defined once in
``_Operations``.
"""

import datetime
import difflib
import json
import re
import warnings
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import overload
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlsplit

import httpx

from advocu import __version__
from advocu.exceptions import AdvocuAuthenticationError
from advocu.exceptions import AdvocuNotFoundError
from advocu.models import READ_ONLY_ACTIVITY_TYPES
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
from advocu.models import format_did_you_mean
from advocu.models import parse
from advocu.models import resolve_writable_type
from advocu.models import validate_activity_type_slug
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


def normalize_activity_type(
    activity_type: ActivityType | str | None,
    *,
    allow_custom: bool = False,
) -> str | None:
    """Validate and return an activity type string value, or ``None``.

    When ``allow_custom=True`` (used for non-GDE communities), any safe URL
    slug is accepted in addition to the built-in GDE ``ActivityType`` values.
    """
    if activity_type is None:
        return None
    if isinstance(activity_type, ActivityType):
        return activity_type.value
    text = activity_type.strip()
    valid = {t.value for t in ActivityType}
    if text in valid:
        return text
    if allow_custom:
        return validate_activity_type_slug(text)
    hint = format_did_you_mean(text, sorted(valid))
    raise ValueError(f"Unknown activity type {activity_type!r}.{hint} Choose one of: {', '.join(sorted(valid))}")


def _searchable_text(activity: Activity) -> str:
    """Collect plain searchable text across an activity's title, text fields, URL and tags."""
    data = activity.data
    parts: list[str] = []
    for attr in (
        "title",
        "description",
        "description_plain_text",
        "additionalInfo",
        "additionalInfo_plain_text",
        "whyIsSignificant",
        "whyIsSignificant_plain_text",
        "productDescription",
        "productDescription_plain_text",
        "additionalLinks",
        "additionalLinks_plain_text",
        "activityUrl",
        "country",
        "city",
    ):
        val = getattr(data, attr, None)
        if isinstance(val, str) and val:
            parts.append(val)
    for tag in activity.tags:
        parts.append(tag)
    labels = getattr(data, "labels", None)
    if isinstance(labels, list):
        parts.extend(str(label) for label in labels)
    return "\n".join(parts).casefold()


def filter_activities(
    activities: Iterable[Activity],
    *,
    activity_type: ActivityType | str | None = None,
    tag: str | None = None,
    query: str | None = None,
    include_archived: bool = True,
    allow_custom_types: bool = False,
) -> list[Activity]:
    """Filter activities client-side by type, tag, keyword query and archive status."""
    wanted_type = normalize_activity_type(activity_type, allow_custom=allow_custom_types)
    wanted_tag = tag.strip().casefold() if tag else None
    wanted_query = query.strip().casefold() if query else None
    results: list[Activity] = []
    for item in activities:
        if wanted_type and item.type_value != wanted_type:
            continue
        if not include_archived and item.is_archived:
            continue
        if wanted_tag and not any(t.strip().casefold() == wanted_tag for t in item.tags):
            continue
        if wanted_query and wanted_query not in _searchable_text(item):
            continue
        results.append(item)
    return results


_TRACKING_PARAMS: frozenset[str] = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "si", "source"})


def _normalize_url(url: str | None) -> str:
    """Normalize an HTTP(S) URL for duplicate comparison, stripping common tracking params."""
    if not url or not url.strip():
        return ""
    parsed = urlsplit(url.strip())
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    kept_params = sorted(
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    )
    query = f"?{urlencode(kept_params)}" if kept_params else ""
    return f"{host}{path}{query}" if host else url.strip().lower().rstrip("/")


def duplicate_search_from_date(
    activity_date: str | datetime.date | None,
    *,
    lookback_days: int = 90,
) -> str | None:
    """Return an ISO date ``lookback_days`` before ``activity_date`` to bound duplicate scans.

    ``GET /activities`` filters by ``submissionDate``, which is usually on or
    after ``activityDate`` (or shortly before for upcoming events). Returns
    ``None`` if ``activity_date`` is missing or not a valid ISO date.
    """
    if activity_date is None:
        return None
    if isinstance(activity_date, datetime.datetime):
        day = activity_date.date()
    elif isinstance(activity_date, datetime.date):
        day = activity_date
    else:
        try:
            day = datetime.date.fromisoformat(activity_date.strip()[:10])
        except ValueError:
            return None
    return (day - datetime.timedelta(days=lookback_days)).isoformat()


def _normalize_title(title: str | None) -> str:
    """Normalize a title for fuzzy duplicate matching."""
    if not title:
        return ""
    return re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()


def find_possible_duplicates(
    activities: Iterable[Activity],
    *,
    title: str | None = None,
    activity_url: str | None = None,
    activity_date: str | datetime.date | None = None,
    activity_type: ActivityType | str | None = None,
    title_threshold: float = 0.75,
) -> list[dict[str, Any]]:
    """Find submitted activities that may duplicate a candidate draft.

    Checks normalized URLs, title similarity, and same date + type. Because
    Advocu's Personal API has no endpoint to list unsubmitted drafts, this only
    checks already-submitted activities.
    """
    target_url = _normalize_url(activity_url)
    target_title = _normalize_title(title)
    target_date = (
        activity_date.isoformat() if isinstance(activity_date, datetime.date) else (activity_date or "").strip()
    )
    target_type = activity_type.value if isinstance(activity_type, ActivityType) else (activity_type or "").strip()

    if not any((target_url, target_title, target_date)):
        return []

    matches: list[tuple[tuple[int, float], dict[str, Any]]] = []
    for item in activities:
        reasons: list[str] = []
        similarity = 0.0

        item_url = _normalize_url(item.activity_url)
        if target_url and item_url and target_url == item_url:
            reasons.append("matching_url")

        item_title = _normalize_title(item.title)
        if target_title and item_title:
            similarity = difflib.SequenceMatcher(None, target_title, item_title).ratio()
            is_substring = (
                len(target_title) >= 8
                and len(item_title) >= 8
                and (target_title in item_title or item_title in target_title)
            )
            if target_title == item_title or is_substring or similarity >= title_threshold:
                reasons.append("similar_title")

        item_date = item.activity_date or ""
        same_date = bool(target_date and item_date and target_date == item_date)
        same_type = bool(target_type and item.type_value == target_type)
        if same_date and same_type and (not target_title or similarity >= 0.45):
            reasons.append("same_date_and_type")

        if reasons:
            entry: dict[str, Any] = {
                "id": item.activityId,
                "type": item.type_value,
                "date": item.activity_date or item.submissionDate.date().isoformat(),
                "title": item.title or "",
                "url": item.activity_url,
                "reasons": reasons,
                "similarity": round(similarity, 2),
            }
            sort_key = (1 if "matching_url" in reasons else 0, similarity)
            matches.append((sort_key, entry))

    matches.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in matches]


def _normalize_raw_value(value: Any) -> Any:
    """Recursively convert dates/datetimes to ISO strings in raw non-GDE payloads."""
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return _strip_none(value)
    if isinstance(value, (list, tuple)):
        return [_normalize_raw_value(item) for item in value]
    return value


def _strip_none(data: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively remove ``None`` values and empty dicts, normalizing dates to ISO strings."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            nested = _strip_none(value)
            if nested:
                out[key] = nested
            continue
        out[key] = _normalize_raw_value(value)
    return out


def _snapshot_payload(payload: Mapping[str, Any]) -> str:
    """Serialize a prepared payload canonically so post-prepare mutation is detected."""
    try:
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))
    except TypeError as exc:
        raise ValueError(f"Payload contains a value that is not JSON-serializable: {exc}") from exc


@dataclass(frozen=True)
class PreparedDraft:
    """Validated (or non-GDE passthrough) draft payload returned by ``prepare_draft``."""

    activity_type: WritableActivityType | str
    payload: dict[str, Any]
    warnings: list[str]
    _verified: bool = field(default=False, init=False, repr=False, compare=False)
    _community: str | None = field(default=None, init=False, repr=False, compare=False)
    _payload_snapshot: str | None = field(default=None, init=False, repr=False, compare=False)

    @classmethod
    def _create(
        cls,
        *,
        activity_type: WritableActivityType | str,
        payload: dict[str, Any],
        warnings: list[str],
        community: str,
    ) -> "PreparedDraft":
        obj = cls(activity_type=activity_type, payload=payload, warnings=warnings)
        object.__setattr__(obj, "_verified", True)
        object.__setattr__(obj, "_community", community.lower())
        object.__setattr__(obj, "_payload_snapshot", _snapshot_payload(payload))
        return obj

    @property
    def type_value(self) -> str:
        return self.activity_type.value if isinstance(self.activity_type, WritableActivityType) else self.activity_type


@dataclass(frozen=True)
class PreparedUpdate:
    """Validated (or non-GDE passthrough) PATCH payload returned by ``prepare_update``."""

    activity_id: str
    activity_type: WritableActivityType | str
    payload: dict[str, Any]
    warnings: list[str]
    _verified: bool = field(default=False, init=False, repr=False, compare=False)
    _community: str | None = field(default=None, init=False, repr=False, compare=False)
    _payload_snapshot: str | None = field(default=None, init=False, repr=False, compare=False)

    @classmethod
    def _create(
        cls,
        *,
        activity_id: str,
        activity_type: WritableActivityType | str,
        payload: dict[str, Any],
        warnings: list[str],
        community: str,
    ) -> "PreparedUpdate":
        obj = cls(activity_id=activity_id, activity_type=activity_type, payload=payload, warnings=warnings)
        object.__setattr__(obj, "_verified", True)
        object.__setattr__(obj, "_community", community.lower())
        object.__setattr__(obj, "_payload_snapshot", _snapshot_payload(payload))
        return obj

    @property
    def type_value(self) -> str:
        return self.activity_type.value if isinstance(self.activity_type, WritableActivityType) else self.activity_type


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

    @property
    def _is_gde(self) -> bool:
        return self.community.lower() == DEFAULT_COMMUNITY

    def _require_token(self) -> None:
        if not self._settings.token:
            raise AdvocuAuthenticationError(
                "No Advocu Personal API token configured. Pass token=... to the client "
                "(or set ADVOCU_TOKEN / run `advocu auth login` when using the CLI or MCP server)."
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
        query: str | None = None,
        include_archived: bool = True,
    ) -> Operation[list[Activity]]:
        self._require_token()
        if max_pages is not None and max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        allow_custom = not self._is_gde
        # Validate filter value before issuing any requests.
        normalize_activity_type(activity_type, allow_custom=allow_custom)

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
                    query=query,
                    include_archived=include_archived,
                    allow_custom_types=allow_custom,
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

    def _validate_prepared_draft(self, prepared: PreparedDraft) -> PreparedDraft:
        if not prepared._verified:
            raise ValueError("PreparedDraft must be created via client.prepare_draft()")
        if prepared._community is not None and prepared._community != self.community.lower():
            raise ValueError(
                f"PreparedDraft was prepared for community {prepared._community!r}, not {self.community!r}"
            )
        try:
            current_snapshot = _snapshot_payload(prepared.payload)
        except ValueError as exc:
            raise ValueError("PreparedDraft payload was modified after prepare_draft()") from exc
        if current_snapshot != prepared._payload_snapshot:
            raise ValueError("PreparedDraft payload was modified after prepare_draft()")
        slug = validate_activity_type_slug(prepared.type_value)
        if slug in READ_ONLY_ACTIVITY_TYPES:
            raise ValueError(f"Activity type {slug!r} is read-only and cannot be created as a draft")
        if self._is_gde:
            resolve_writable_type(slug)
        return prepared

    def _validate_prepared_update(self, activity_id: str, prepared: PreparedUpdate) -> PreparedUpdate:
        if not prepared._verified:
            raise ValueError("PreparedUpdate must be created via client.prepare_update()")
        if prepared._community is not None and prepared._community != self.community.lower():
            raise ValueError(
                f"PreparedUpdate was prepared for community {prepared._community!r}, not {self.community!r}"
            )
        try:
            current_snapshot = _snapshot_payload(prepared.payload)
        except ValueError as exc:
            raise ValueError("PreparedUpdate payload was modified after prepare_update()") from exc
        if current_snapshot != prepared._payload_snapshot:
            raise ValueError("PreparedUpdate payload was modified after prepare_update()")
        clean_id = validate_activity_id(activity_id)
        if clean_id != prepared.activity_id:
            raise ValueError(
                f"PreparedUpdate is for activity {prepared.activity_id!r}, which does not match {clean_id!r}"
            )
        slug = validate_activity_type_slug(prepared.type_value)
        if slug in READ_ONLY_ACTIVITY_TYPES:
            raise ValueError(f"Activity type {slug!r} is read-only and cannot be updated")
        if self._is_gde:
            resolve_writable_type(slug)
        return prepared

    def prepare_draft(
        self,
        draft_or_type: PreparedDraft | AdvocuWriteModel | WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any] | None = None,
        *,
        strict_tags: bool | None = None,
    ) -> PreparedDraft:
        """Validate and serialize a draft payload without sending it.

        For the ``gde`` community, payloads are strictly validated against
        ``WRITE_MODELS``. For non-GDE communities, raw dicts for any activity
        type slug (except read-only types) are passed through with ``None``
        values stripped and an unvalidated warning attached (GDE tag checks
        are skipped).
        """
        if isinstance(draft_or_type, PreparedDraft):
            if data is not None:
                raise TypeError("Pass either a PreparedDraft or (activity_type, data), not both")
            return self._validate_prepared_draft(draft_or_type)

        use_strict = self.strict_tags if strict_tags is None else strict_tags
        validate_tags_flag = should_validate_gde_tags(self.community)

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
            return PreparedDraft._create(
                activity_type=resolved, payload=payload, warnings=tag_warnings, community=self.community
            )

        if data is None:
            raise TypeError("data is required when passing activity_type")

        if self._is_gde or isinstance(data, AdvocuWriteModel):
            resolved, payload, tag_warnings = _build_write_payload(
                data,
                activity_type=draft_or_type,
                for_draft=True,
                strict_tags=use_strict,
                validate_tag_list=validate_tags_flag,
            )
            return PreparedDraft._create(
                activity_type=resolved, payload=payload, warnings=tag_warnings, community=self.community
            )

        if not isinstance(data, Mapping):
            raise TypeError("data must be an AdvocuWriteModel or a mapping")

        raw_type = draft_or_type.value if isinstance(draft_or_type, WritableActivityType) else str(draft_or_type)
        slug = validate_activity_type_slug(raw_type)
        if slug in READ_ONLY_ACTIVITY_TYPES:
            raise ValueError(f"Activity type {slug!r} is read-only and cannot be created as a draft")
        payload = _strip_none(data)
        warning_msg = (
            f"Community {self.community!r} is not 'gde'; draft payload for {slug!r} "
            "was prepared without GDE schema validation (unvalidated passthrough)."
        )
        return PreparedDraft._create(
            activity_type=slug, payload=payload, warnings=[warning_msg], community=self.community
        )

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

        explicit_type: WritableActivityType | str | None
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
            if activity_type is None:
                explicit_type = None
            elif self._is_gde:
                explicit_type = resolve_writable_type(activity_type)
            else:
                raw_type = (
                    activity_type.value if isinstance(activity_type, WritableActivityType) else str(activity_type)
                )
                explicit_type = validate_activity_type_slug(raw_type)
                if explicit_type in READ_ONLY_ACTIVITY_TYPES:
                    raise ValueError(f"Activity type {explicit_type!r} is read-only and cannot be updated")
        else:
            raise TypeError("data must be an AdvocuWriteModel or a mapping")

        needs_lookup = explicit_type is None or (_touches_rich_text(data) and not allow_html_downgrade)
        existing: Activity | None = None
        if needs_lookup:
            existing = yield from self._op_activity(clean_id)
            if existing.type_value in READ_ONLY_ACTIVITY_TYPES or (self._is_gde and not existing.is_writable):
                raise ValueError(
                    f"Activity {clean_id!r} has type {existing.type_value!r}, which is read-only and cannot be updated"
                )
            actual_type: WritableActivityType | str = (
                resolve_writable_type(existing.type_value)
                if self._is_gde
                else validate_activity_type_slug(existing.type_value)
            )
            actual_str = actual_type.value if isinstance(actual_type, WritableActivityType) else actual_type
            explicit_str = explicit_type.value if isinstance(explicit_type, WritableActivityType) else explicit_type
            if explicit_str is not None and explicit_str != actual_str:
                raise ValueError(
                    f"Activity {clean_id!r} has type {actual_str!r}, which does not match "
                    f"activity_type {explicit_str!r}"
                )
            resolved_type: WritableActivityType | str = actual_type
        else:
            assert explicit_type is not None
            resolved_type = explicit_type

        if self._is_gde or isinstance(data, AdvocuWriteModel):
            resolved, payload, tag_warnings = _build_write_payload(
                data,
                activity_type=resolved_type,
                for_draft=False,
                strict_tags=use_strict,
                validate_tag_list=should_validate_gde_tags(self.community),
            )
            final_type: WritableActivityType | str = resolved
        else:
            assert isinstance(data, Mapping)
            final_type = resolved_type
            slug = final_type.value if isinstance(final_type, WritableActivityType) else final_type
            payload = _strip_none(data)
            tag_warnings = [
                f"Community {self.community!r} is not 'gde'; PATCH payload for {slug!r} "
                "was prepared without GDE schema validation (unvalidated passthrough)."
            ]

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

        return PreparedUpdate._create(
            activity_id=clean_id,
            activity_type=final_type,
            payload=payload,
            warnings=tag_warnings,
            community=self.community,
        )

    def _op_update_activity(
        self,
        activity_id: str,
        data: PreparedUpdate | AdvocuWriteModel | Mapping[str, Any],
        *,
        activity_type: WritableActivityType | str | None = None,
        strict_tags: bool | None = None,
        allow_html_downgrade: bool = False,
    ) -> Operation[Activity]:
        self._require_token()
        if isinstance(data, PreparedUpdate):
            prepared = self._validate_prepared_update(activity_id, data)
        else:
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
        draft_or_type: PreparedDraft | AdvocuWriteModel | WritableActivityType | str,
        data: AdvocuWriteModel | Mapping[str, Any] | None = None,
        *,
        strict_tags: bool | None = None,
    ) -> Operation[DraftCreated]:
        self._require_token()
        if isinstance(draft_or_type, PreparedDraft):
            if data is not None:
                raise TypeError("Pass either a PreparedDraft or (activity_type, data), not both")
            prepared = self._validate_prepared_draft(draft_or_type)
        else:
            prepared = self.prepare_draft(draft_or_type, data, strict_tags=strict_tags)
            for message in prepared.warnings:
                warnings.warn(message, UserWarning, stacklevel=3)
        raw = yield Request(
            f"/activity-drafts/{prepared.type_value}",
            method="POST",
            json=prepared.payload,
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
        """Close the underlying HTTP client if owned by this instance."""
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
        query: str | None = None,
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
                query=query,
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
        data: PreparedUpdate | AdvocuWriteModel | Mapping[str, Any],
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
        draft_or_type: PreparedDraft | AdvocuWriteModel,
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
        draft_or_type: PreparedDraft | AdvocuWriteModel | WritableActivityType | str,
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
    """Asyncio client for the Advocu Personal API.

    Mirrors ``AdvocuClient`` with awaited methods, except ``prepare_draft``
    stays synchronous and ``close()`` is ``aclose()``.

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
        """Close the underlying async HTTP client if owned by this instance."""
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
        query: str | None = None,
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
                query=query,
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
        data: PreparedUpdate | AdvocuWriteModel | Mapping[str, Any],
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
        draft_or_type: PreparedDraft | AdvocuWriteModel,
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
        draft_or_type: PreparedDraft | AdvocuWriteModel | WritableActivityType | str,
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
