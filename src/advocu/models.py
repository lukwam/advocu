"""Advocu Personal API models.

Read models keep Advocu's JSON field names and allow extra fields, so new
fields added by Advocu never break parsing. Write models (shared between draft
creation and PATCH updates) forbid unknown fields, accept both snake_case and
camelCase names, enforce Advocu's documented constraints and serialize to the
exact camelCase JSON Advocu expects.
"""

import datetime
import functools
import re
import warnings
from collections.abc import Iterable
from enum import Enum
from typing import Any
from typing import ClassVar
from typing import TypeVar

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from pydantic import field_validator
from pydantic import model_validator

from advocu.exceptions import AdvocuParseError
from advocu.tags import TAGS_ALL
from advocu.tags import TAGS_DRAFT
from advocu.tags import check_tags
from advocu.tags import suggest_close_matches

DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
URL_RE = re.compile(r"^https?://(www\.)?.*$")
ACTIVITY_TYPE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: Auto-tracked activity types that cannot be created as drafts or patched.
READ_ONLY_ACTIVITY_TYPES: frozenset[str] = frozenset({"github-repository", "youtube-video"})


class ActivityType(str, Enum):
    """All activity types returned by GET /activities."""

    CONTENT_CREATION = "content-creation"
    GITHUB_REPOSITORY = "github-repository"
    INTERACTION_WITH_GOOGLERS = "interaction-with-googlers"
    MENTORING = "mentoring"
    PRODUCT_FEEDBACK_GIVEN = "product-feedback-given"
    PUBLIC_SPEAKING = "public-speaking"
    STORIES = "stories"
    WORKSHOP = "workshop"
    YOUTUBE_VIDEO = "youtube-video"


class WritableActivityType(str, Enum):
    """Activity types that support creating drafts and PATCH updates."""

    CONTENT_CREATION = "content-creation"
    INTERACTION_WITH_GOOGLERS = "interaction-with-googlers"
    MENTORING = "mentoring"
    PRODUCT_FEEDBACK_GIVEN = "product-feedback-given"
    PUBLIC_SPEAKING = "public-speaking"
    STORIES = "stories"
    WORKSHOP = "workshop"


WRITABLE_ACTIVITY_TYPES: frozenset[str] = frozenset(t.value for t in WritableActivityType)


class ContentType(str, Enum):
    """Content types for content-creation activities."""

    ARTICLES = "Articles"
    BOOKS = "Books"
    CODE_CONTRIBUTION = "Code contribution"
    DEMOS = "Demos"
    NEWSLETTERS = "Newsletters"
    PODCASTS = "Podcasts"
    VIDEOS = "Videos"


class EventFormat(str, Enum):
    """Event formats for mentoring, public-speaking and workshop activities."""

    IN_PERSON = "In-Person"
    VIRTUAL = "Virtual"
    HYBRID = "Hybrid"


class InteractionFormat(str, Enum):
    """Formats for interaction-with-googlers activities."""

    SURVEY = "Survey"
    VIDEO_FEEDBACK = "Video feedback"
    IN_PERSON_FEEDBACK_SESSIONS = "In-person feedback sessions"
    ONLINE_FEEDBACK_SESSIONS = "Online feedback sessions"
    FEEDBACK_SUMMITS = "Feedback summits"
    USER_STUDY = "User study / focus group"
    FEEDBACK_SUBMISSIONS = "Feedback submissions"
    OTHER = "Other"


class InteractionType(str, Enum):
    """Interaction types for interaction-with-googlers activities."""

    PRODUCT_FEEDBACK = "Product feedback (research studies, roadmap input, Customer Advisory Boards, EAP)"
    FILE_BUGS = "File bugs / help out with finding bugs"
    GITHUB = "GitHub"
    STACK_OVERFLOW = "Stack Overflow"
    INDUSTRY = "Industry"
    OTHER = "Other interactions with Google Product Teams"


class ProductFeedbackContentType(str, Enum):
    """Content types for product-feedback-given activities."""

    EARLY_ACCESS_PROGRAM = "Early access program"
    PRODUCT_FEEDBACK_SESSION = "Product feedback session"


class SignificanceType(str, Enum):
    """Significance categories for stories activities."""

    DIVERSITY_AND_INCLUSION = "Diversity & Inclusion"
    HELPING_BUSINESS = "Helping Business"
    SOCIAL_IMPACT = "Social Impact"
    FEEDBACK_TO_GOOGLE = "Feedback to Google"
    COMMUNITY_LEADING = "Community Leading"
    TECHNOLOGY_OPEN_SOURCE = "Technology / Open source"


class AdvocuModel(BaseModel):
    """Base read model. Extra fields are allowed and passed through.

    Validation errors never include response values.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True, hide_input_in_errors=True)


Model = TypeVar("Model", bound=BaseModel)


@functools.cache
def _field_names() -> frozenset[str]:
    """The field names and aliases of every model defined in this module."""
    names: set[str] = set()
    for value in list(globals().values()):
        if isinstance(value, type) and issubclass(value, BaseModel) and value.__module__ == __name__:
            for name, info in value.model_fields.items():
                names.add(name)
                names.update(alias for alias in (info.alias, info.validation_alias) if isinstance(alias, str))
    return frozenset(names)


def _safe_location(loc: tuple[Any, ...]) -> str:
    """Return a validation error's field path, masking unknown keys."""
    return ".".join(str(part) if isinstance(part, int) or part in _field_names() else "*" for part in loc) or "top"


def describe_errors(error: ValidationError, limit: int = 3) -> str:
    """Return where and how validation failed without exposing values."""
    problems = [
        f"{_safe_location(e['loc'])}: {e['type']}"
        for e in error.errors(include_url=False, include_input=False, include_context=False)
    ]
    more = f" and {len(problems) - limit} more" if len(problems) > limit else ""
    return "; ".join(problems[:limit]) + more


def parse(model: type[Model], data: Any, **fields: Any) -> Model:
    """Parse a JSON object into ``model``, raising ``AdvocuParseError`` on failure."""
    if not isinstance(data, dict):
        raise AdvocuParseError(f"The response for {model.__name__} wasn't a JSON object (got {type(data).__name__})")
    try:
        return model.model_validate({**data, **fields})
    except ValidationError as error:
        raise AdvocuParseError(f"The response didn't match {model.__name__}: {describe_errors(error)}") from None


def parse_list(model: type[Model], data: Any) -> list[Model]:
    """Parse a JSON list into a list of ``model`` instances."""
    if not isinstance(data, list):
        raise AdvocuParseError(
            f"The response for a list of {model.__name__} wasn't a JSON list (got {type(data).__name__})"
        )
    return [parse(model, item) for item in data]


# ---------------------------------------------------------------------------
# Read metrics & auxiliary blocks
# ---------------------------------------------------------------------------


class ReadersMetrics(AdvocuModel):
    readers: int | None = None


class TimeSpentMetrics(AdvocuModel):
    timeSpent: int | None = None


class AttendeesMetrics(AdvocuModel):
    attendees: int | None = None


class ImpactMetrics(AdvocuModel):
    impact: int | None = None


class GitHubMetrics(AdvocuModel):
    stars: int = 0
    forks: int = 0
    watching: int = 0


class YouTubeMetrics(AdvocuModel):
    views: int = 0
    likes: int = 0
    comments: int = 0


class RepositoryData(AdvocuModel):
    id: str | None = None
    repository: str | None = None
    owner: str | None = None


class VideoData(AdvocuModel):
    id: str | None = None


# ---------------------------------------------------------------------------
# Read ActivityData shapes (one per ActivityType, plus fallback)
# ---------------------------------------------------------------------------


class _CommonActivityData(AdvocuModel):
    title: str | None = None
    description: str | None = None
    description_plain_text: str | None = None
    tags: list[str] = Field(default_factory=list)
    imageUrl: str | None = None
    additionalInfo: str | None = None
    additionalInfo_plain_text: str | None = None
    private: bool | None = None


class _EventActivityData(_CommonActivityData):
    eventFormat: EventFormat | str | None = None
    country: str | None = None
    countryIso: str | None = None
    city: str | None = None
    cityPlaceId: str | None = None
    cityState: str | None = None
    inPersonAttendees: int | None = None
    activityDate: str | None = None
    activityUrl: str | None = None
    metrics: AttendeesMetrics = Field(default_factory=AttendeesMetrics)


class ContentCreationData(_CommonActivityData):
    contentType: ContentType | str | None = None
    activityDate: str | None = None
    activityUrl: str | None = None
    metrics: ReadersMetrics = Field(default_factory=ReadersMetrics)


class GitHubRepositoryData(AdvocuModel):
    title: str | None = None
    description: str | None = None
    activityUrl: str | None = None
    activityDate: str | None = None
    metrics: GitHubMetrics = Field(default_factory=GitHubMetrics)
    labels: list[str] = Field(default_factory=list)
    repositoryData: RepositoryData | None = None
    available: bool | None = None


class InteractionWithGooglersData(_CommonActivityData):
    format: InteractionFormat | str | None = None
    interactionType: InteractionType | str | None = None
    activityDate: str | None = None
    additionalLinks: str | None = None
    additionalLinks_plain_text: str | None = None
    metrics: TimeSpentMetrics = Field(default_factory=TimeSpentMetrics)


class MentoringData(_EventActivityData):
    pass


class ProductFeedbackGivenData(_CommonActivityData):
    contentType: ProductFeedbackContentType | str | None = None
    productDescription: str | None = None
    productDescription_plain_text: str | None = None
    activityDate: str | None = None
    metrics: TimeSpentMetrics = Field(default_factory=TimeSpentMetrics)


class PublicSpeakingData(_EventActivityData):
    pass


class StoriesData(_CommonActivityData):
    whyIsSignificant: str | None = None
    whyIsSignificant_plain_text: str | None = None
    significanceType: SignificanceType | str | None = None
    activityUrl: str | None = None
    metrics: ImpactMetrics = Field(default_factory=ImpactMetrics)


class WorkshopData(_EventActivityData):
    pass


class YouTubeVideoData(AdvocuModel):
    title: str | None = None
    description: str | None = None
    description_plain_text: str | None = None
    activityUrl: str | None = None
    activityDate: str | None = None
    metrics: YouTubeMetrics = Field(default_factory=YouTubeMetrics)
    imageUrl: str | None = None
    videoData: VideoData | None = None
    available: bool | None = None


class GenericActivityData(AdvocuModel):
    """Fallback read data model if Advocu introduces an undocumented activity type."""

    title: str | None = None
    description: str | None = None
    activityDate: str | None = None
    activityUrl: str | None = None
    tags: list[str] = Field(default_factory=list)
    private: bool | None = None


ActivityData = (
    ContentCreationData
    | GitHubRepositoryData
    | InteractionWithGooglersData
    | MentoringData
    | ProductFeedbackGivenData
    | PublicSpeakingData
    | StoriesData
    | WorkshopData
    | YouTubeVideoData
    | GenericActivityData
)

READ_DATA_MODELS: dict[str, type[AdvocuModel]] = {
    ActivityType.CONTENT_CREATION.value: ContentCreationData,
    ActivityType.GITHUB_REPOSITORY.value: GitHubRepositoryData,
    ActivityType.INTERACTION_WITH_GOOGLERS.value: InteractionWithGooglersData,
    ActivityType.MENTORING.value: MentoringData,
    ActivityType.PRODUCT_FEEDBACK_GIVEN.value: ProductFeedbackGivenData,
    ActivityType.PUBLIC_SPEAKING.value: PublicSpeakingData,
    ActivityType.STORIES.value: StoriesData,
    ActivityType.WORKSHOP.value: WorkshopData,
    ActivityType.YOUTUBE_VIDEO.value: YouTubeVideoData,
}


class Activity(AdvocuModel):
    """A single Advocu activity returned by GET /activities or PATCH /activities/{id}."""

    activityId: str
    type: ActivityType | str
    data: ActivityData
    submissionDate: datetime.datetime
    updatedDate: datetime.datetime
    archiveDate: datetime.datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _parse_typed_data(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        raw_type = values.get("type")
        type_key = raw_type.value if isinstance(raw_type, Enum) else raw_type
        raw_data = values.get("data")
        if isinstance(raw_data, dict):
            model_cls = READ_DATA_MODELS.get(str(type_key), GenericActivityData)
            values = {**values, "data": model_cls.model_validate(raw_data)}
        return values

    @property
    def type_value(self) -> str:
        return self.type.value if isinstance(self.type, Enum) else str(self.type)

    @property
    def title(self) -> str | None:
        return getattr(self.data, "title", None)

    @property
    def activity_date(self) -> str | None:
        return getattr(self.data, "activityDate", None)

    @property
    def activity_url(self) -> str | None:
        return getattr(self.data, "activityUrl", None)

    @property
    def tags(self) -> list[str]:
        return list(getattr(self.data, "tags", None) or [])

    @property
    def is_archived(self) -> bool:
        return self.archiveDate is not None

    @property
    def is_private(self) -> bool | None:
        return getattr(self.data, "private", None)

    @property
    def is_writable(self) -> bool:
        return self.type_value in WRITABLE_ACTIVITY_TYPES

    @property
    def primary_metric(self) -> tuple[str, int] | None:
        """Return ``(name, value)`` for the headline metric of this activity, if set."""
        metrics = getattr(self.data, "metrics", None)
        if metrics is None:
            return None
        for name in ("readers", "attendees", "timeSpent", "impact", "views", "stars"):
            value = getattr(metrics, name, None)
            if value is not None:
                return name, value
        return None


class ActivityPage(AdvocuModel):
    """One page from GET /activities."""

    content: list[Activity] = Field(default_factory=list)
    page: int = 0
    size: int = 10
    last: bool | None = None
    totalPages: int | None = None
    totalElements: int | None = None

    @property
    def has_more(self) -> bool:
        """True if another page may exist after this one."""
        if self.last is not None:
            return not self.last
        if self.totalPages is not None:
            return self.page + 1 < self.totalPages
        return len(self.content) >= self.size and len(self.content) > 0


class DraftCreated(AdvocuModel):
    """Response from POST /activity-drafts/{type}."""

    id: str


# ---------------------------------------------------------------------------
# Write models (shared between POST /activity-drafts/{type} and PATCH)
# ---------------------------------------------------------------------------


def _validate_activity_date(value: str | datetime.date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if not DATE_RE.match(value):
        raise ValueError("activityDate must be in YYYY-MM-DD format")
    try:
        datetime.date.fromisoformat(value)
    except ValueError as err:
        raise ValueError(f"Invalid calendar date for activityDate: {err}") from None
    return value


def _validate_url(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > 500:
        raise ValueError("activityUrl must be at most 500 characters")
    if not URL_RE.match(value):
        raise ValueError("activityUrl must start with http:// or https://")
    return value


class AdvocuWriteModel(BaseModel):
    """Base class for draft creation and activity PATCH payloads.

    Accepts both snake_case and camelCase field names, forbids unknown keys,
    and serializes only set (non-None) fields using Advocu's camelCase names.
    """

    activity_type: ClassVar[WritableActivityType]

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        use_enum_values=True,
        hide_input_in_errors=True,
    )

    def to_payload_with_warnings(
        self,
        *,
        for_draft: bool = False,
        strict_tags: bool = False,
        validate_tag_list: bool = True,
    ) -> tuple[dict[str, Any], list[str]]:
        """Return ``(payload, warnings)`` without emitting global Python warnings.

        When ``validate_tag_list=True`` (default, for the ``gde`` community),
        normalizes and validates ``tags`` against ``TAGS_DRAFT`` (when
        ``for_draft=True``) or ``TAGS_ALL`` (when ``for_draft=False``).
        """
        payload = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        if "metrics" in payload and not payload["metrics"]:
            del payload["metrics"]
        tag_warnings: list[str] = []
        if validate_tag_list and "tags" in payload and payload["tags"] is not None:
            payload["tags"], tag_warnings = check_tags(payload["tags"], for_draft=for_draft, strict=strict_tags)
        return payload, tag_warnings

    def to_payload(
        self,
        *,
        for_draft: bool = False,
        strict_tags: bool = False,
        validate_tag_list: bool = True,
    ) -> dict[str, Any]:
        """Return the JSON-ready payload dict for Advocu.

        Normalizes and validates ``tags`` against ``TAGS_DRAFT`` (when
        ``for_draft=True``) or ``TAGS_ALL`` (when ``for_draft=False``), issuing
        a ``UserWarning`` for unknown tags unless ``strict_tags=True``.
        """
        payload, tag_warnings = self.to_payload_with_warnings(
            for_draft=for_draft,
            strict_tags=strict_tags,
            validate_tag_list=validate_tag_list,
        )
        for message in tag_warnings:
            warnings.warn(message, UserWarning, stacklevel=2)
        return payload


class ReadersMetricsWrite(BaseModel):
    """Metrics payload for ``content-creation`` activities (``readers``)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)
    readers: int | None = Field(default=None, ge=1)


class TimeSpentMetricsWrite(BaseModel):
    """Metrics payload for ``interaction-with-googlers`` and ``product-feedback-given`` activities (``timeSpent``)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)
    time_spent: int | None = Field(default=None, alias="timeSpent", ge=1)


class AttendeesMetricsWrite(BaseModel):
    """Metrics payload for ``mentoring``, ``public-speaking``, and ``workshop`` activities (``attendees``)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)
    attendees: int | None = Field(default=None, ge=1)


class ImpactMetricsWrite(BaseModel):
    """Metrics payload for ``stories`` activities (``impact``)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)
    impact: int | None = Field(default=None, ge=1)


class _CommonWrite(AdvocuWriteModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = None
    additional_info: str | None = Field(default=None, alias="additionalInfo", max_length=2000)
    private: bool | None = None


def format_did_you_mean(value: str, candidates: Iterable[str], *, limit: int = 3) -> str:
    """Return a formatted ``' Did you mean: ...?'`` suffix when close matches exist, else ``''``."""
    suggestions = suggest_close_matches(value, candidates, limit=limit)
    if not suggestions:
        return ""
    return f" Did you mean: {', '.join(repr(s) for s in suggestions)}?"


EnumT = TypeVar("EnumT", bound=Enum)


def _validate_enum_choice(value: Any, enum_cls: type[EnumT], field_label: str) -> Any:
    """Validate an enum field value, normalizing casing and adding 'Did you mean?' on typos."""
    if value is None or isinstance(value, enum_cls):
        return value
    if not isinstance(value, str):
        return value
    choices = [member.value for member in enum_cls]
    if value in choices:
        return enum_cls(value)
    by_norm = {member.value.casefold(): member for member in enum_cls}
    matched = by_norm.get(value.strip().casefold())
    if matched is not None:
        return matched
    hint = format_did_you_mean(value, choices)
    valid = ", ".join(repr(c) for c in choices)
    raise ValueError(f"Invalid {field_label} {value!r}.{hint} Choose one of: {valid}")


class _EventWrite(_CommonWrite):
    metrics: AttendeesMetricsWrite | None = None
    event_format: EventFormat | None = Field(default=None, alias="eventFormat")
    country: str | None = Field(default=None, min_length=1, max_length=100)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    city_place_id: str | None = Field(default=None, alias="cityPlaceId", min_length=1, max_length=500)
    city_state: str | None = Field(default=None, alias="cityState", min_length=1, max_length=100)
    in_person_attendees: int | None = Field(default=None, alias="inPersonAttendees", ge=0)
    activity_date: str | None = Field(default=None, alias="activityDate")
    activity_url: str | None = Field(default=None, alias="activityUrl")

    @field_validator("event_format", mode="before")
    @classmethod
    def _check_event_format(cls, value: Any) -> Any:
        return _validate_enum_choice(value, EventFormat, "eventFormat")

    @field_validator("activity_date", mode="before")
    @classmethod
    def _check_date(cls, value: Any) -> str | None:
        return _validate_activity_date(value)

    @field_validator("activity_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        return _validate_url(value)

    @model_validator(mode="after")
    def _check_event_conditionals(self) -> "_EventWrite":
        fmt = self.event_format
        location_fields = [
            name
            for name, val in (
                ("country", self.country),
                ("city", self.city),
                ("cityPlaceId", self.city_place_id),
                ("cityState", self.city_state),
            )
            if val is not None
        ]
        if fmt == EventFormat.VIRTUAL.value and location_fields:
            raise ValueError(
                f"{', '.join(location_fields)} are only accepted when eventFormat is 'In-Person' or 'Hybrid'"
            )
        if fmt is not None and fmt != EventFormat.HYBRID.value and self.in_person_attendees is not None:
            raise ValueError("inPersonAttendees is only accepted when eventFormat is 'Hybrid'")
        return self


class ContentCreationWrite(_CommonWrite):
    """Draft and PATCH payload for ``content-creation`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.CONTENT_CREATION

    content_type: ContentType | None = Field(default=None, alias="contentType")
    metrics: ReadersMetricsWrite | None = None
    activity_date: str | None = Field(default=None, alias="activityDate")
    activity_url: str | None = Field(default=None, alias="activityUrl")

    @field_validator("content_type", mode="before")
    @classmethod
    def _check_content_type(cls, value: Any) -> Any:
        return _validate_enum_choice(value, ContentType, "contentType")

    @field_validator("activity_date", mode="before")
    @classmethod
    def _check_date(cls, value: Any) -> str | None:
        return _validate_activity_date(value)

    @field_validator("activity_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        return _validate_url(value)


class InteractionWithGooglersWrite(_CommonWrite):
    """Draft and PATCH payload for ``interaction-with-googlers`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.INTERACTION_WITH_GOOGLERS

    format: InteractionFormat | None = None
    interaction_type: InteractionType | None = Field(default=None, alias="interactionType")
    metrics: TimeSpentMetricsWrite | None = None
    activity_date: str | None = Field(default=None, alias="activityDate")
    additional_links: str | None = Field(default=None, alias="additionalLinks", max_length=2000)

    @field_validator("format", mode="before")
    @classmethod
    def _check_format(cls, value: Any) -> Any:
        return _validate_enum_choice(value, InteractionFormat, "format")

    @field_validator("interaction_type", mode="before")
    @classmethod
    def _check_interaction_type(cls, value: Any) -> Any:
        return _validate_enum_choice(value, InteractionType, "interactionType")

    @field_validator("activity_date", mode="before")
    @classmethod
    def _check_date(cls, value: Any) -> str | None:
        return _validate_activity_date(value)


class MentoringWrite(_EventWrite):
    """Draft and PATCH payload for ``mentoring`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.MENTORING


class ProductFeedbackGivenWrite(_CommonWrite):
    """Draft and PATCH payload for ``product-feedback-given`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.PRODUCT_FEEDBACK_GIVEN

    content_type: ProductFeedbackContentType | None = Field(default=None, alias="contentType")
    product_description: str | None = Field(default=None, alias="productDescription", max_length=500)
    metrics: TimeSpentMetricsWrite | None = None
    activity_date: str | None = Field(default=None, alias="activityDate")

    @field_validator("content_type", mode="before")
    @classmethod
    def _check_content_type(cls, value: Any) -> Any:
        return _validate_enum_choice(value, ProductFeedbackContentType, "contentType")

    @field_validator("activity_date", mode="before")
    @classmethod
    def _check_date(cls, value: Any) -> str | None:
        return _validate_activity_date(value)


class PublicSpeakingWrite(_EventWrite):
    """Draft and PATCH payload for ``public-speaking`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.PUBLIC_SPEAKING


class StoriesWrite(_CommonWrite):
    """Draft and PATCH payload for ``stories`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.STORIES

    why_is_significant: str | None = Field(default=None, alias="whyIsSignificant", max_length=2000)
    significance_type: SignificanceType | None = Field(default=None, alias="significanceType")
    activity_url: str | None = Field(default=None, alias="activityUrl")
    metrics: ImpactMetricsWrite | None = None

    @field_validator("significance_type", mode="before")
    @classmethod
    def _check_significance_type(cls, value: Any) -> Any:
        return _validate_enum_choice(value, SignificanceType, "significanceType")

    @field_validator("activity_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        return _validate_url(value)


class WorkshopWrite(_EventWrite):
    """Draft and PATCH payload for ``workshop`` activities."""

    activity_type: ClassVar[WritableActivityType] = WritableActivityType.WORKSHOP


WRITE_MODELS: dict[WritableActivityType, type[AdvocuWriteModel]] = {
    WritableActivityType.CONTENT_CREATION: ContentCreationWrite,
    WritableActivityType.INTERACTION_WITH_GOOGLERS: InteractionWithGooglersWrite,
    WritableActivityType.MENTORING: MentoringWrite,
    WritableActivityType.PRODUCT_FEEDBACK_GIVEN: ProductFeedbackGivenWrite,
    WritableActivityType.PUBLIC_SPEAKING: PublicSpeakingWrite,
    WritableActivityType.STORIES: StoriesWrite,
    WritableActivityType.WORKSHOP: WorkshopWrite,
}


def validate_activity_type_slug(activity_type: str) -> str:
    """Validate a custom Advocu activity type slug for safe use in URL paths."""
    slug = activity_type.strip()
    if not slug or not ACTIVITY_TYPE_SLUG_RE.match(slug):
        raise ValueError(f"Invalid activity type slug {activity_type!r}: use lowercase letters, digits, '-' or '_'")
    return slug


def resolve_writable_type(activity_type: WritableActivityType | str) -> WritableActivityType:
    """Return a ``WritableActivityType`` or raise ``ValueError`` with valid options."""
    if isinstance(activity_type, WritableActivityType):
        return activity_type
    try:
        return WritableActivityType(activity_type)
    except ValueError:
        valid_values = [t.value for t in WritableActivityType]
        hint = format_did_you_mean(str(activity_type), valid_values)
        valid = ", ".join(valid_values)
        raise ValueError(
            f"Unsupported writable activity type {activity_type!r}.{hint} Choose one of: {valid}"
        ) from None


def describe_enums() -> dict[str, Any]:
    """Return all GDE activity types and field enumerations from the local models.

    Pure local lookup (no API calls). Explicitly notes that the types, enums,
    and tag vocabularies are specific to the GDE (``gde``) community.
    """
    return {
        "community": "gde",
        "note": (
            "These activity types, field enumerations, and tag vocabularies are specific to the GDE ('gde') "
            "community. Non-GDE communities may use different activity type slugs, fields, and tags."
        ),
        "activity_types": {
            "all": [t.value for t in ActivityType],
            "writable": [t.value for t in WritableActivityType],
            "read_only": sorted(READ_ONLY_ACTIVITY_TYPES),
        },
        "enums": {
            "contentType": {
                "field": "contentType",
                "activity_types": [WritableActivityType.CONTENT_CREATION.value],
                "values": [e.value for e in ContentType],
            },
            "eventFormat": {
                "field": "eventFormat",
                "activity_types": [
                    WritableActivityType.MENTORING.value,
                    WritableActivityType.PUBLIC_SPEAKING.value,
                    WritableActivityType.WORKSHOP.value,
                ],
                "values": [e.value for e in EventFormat],
            },
            "format": {
                "field": "format",
                "activity_types": [WritableActivityType.INTERACTION_WITH_GOOGLERS.value],
                "values": [e.value for e in InteractionFormat],
            },
            "interactionType": {
                "field": "interactionType",
                "activity_types": [WritableActivityType.INTERACTION_WITH_GOOGLERS.value],
                "values": [e.value for e in InteractionType],
            },
            "productFeedbackContentType": {
                "field": "contentType",
                "activity_types": [WritableActivityType.PRODUCT_FEEDBACK_GIVEN.value],
                "values": [e.value for e in ProductFeedbackContentType],
            },
            "significanceType": {
                "field": "significanceType",
                "activity_types": [WritableActivityType.STORIES.value],
                "values": [e.value for e in SignificanceType],
            },
        },
        "tags": {
            "community": "gde",
            "draft_count": len(TAGS_DRAFT),
            "all_count": len(TAGS_ALL),
            "resources": ["advocu://tags/draft", "advocu://tags/all"],
        },
    }


def describe_write_schema(activity_type: WritableActivityType | str) -> dict[str, Any]:
    """Return a structured schema description for a writable activity type.

    Includes JSON schema properties, allowed enum values, metric field name,
    and conditional rules — useful for CLI discovery and MCP agents.
    """
    resolved = resolve_writable_type(activity_type)
    model_cls = WRITE_MODELS[resolved]
    json_schema = model_cls.model_json_schema(by_alias=True)
    notes: list[str] = [
        "All fields are optional on both draft creation and PATCH.",
        f"Draft creation uses TAGS_DRAFT ({len(TAGS_DRAFT)} tags); PATCH uses TAGS_ALL ({len(TAGS_ALL)} tags).",
    ]
    if issubclass(model_cls, _EventWrite):
        notes.append("country, city, cityPlaceId and cityState are accepted when eventFormat is In-Person or Hybrid.")
        notes.append("inPersonAttendees is accepted only when eventFormat is Hybrid.")
    if resolved == WritableActivityType.STORIES:
        notes.append("stories has no activityDate field.")
    return {
        "type": resolved.value,
        "draft_endpoint": f"POST /activity-drafts/{resolved.value}",
        "patch_endpoint": 'PATCH /activities/{activityId} (wrapped in {"data": ...})',
        "notes": notes,
        "schema": json_schema,
    }
