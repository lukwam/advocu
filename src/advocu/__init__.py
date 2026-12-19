"""Python client, CLI, and MCP server for the Advocu Personal API."""

__version__ = "0.1.0"

from advocu.client import AdvocuClient  # noqa: E402
from advocu.client import AsyncAdvocuClient  # noqa: E402
from advocu.client import PreparedDraft  # noqa: E402
from advocu.client import PreparedUpdate  # noqa: E402
from advocu.client import filter_activities  # noqa: E402
from advocu.client import find_possible_duplicates  # noqa: E402
from advocu.exceptions import AdvocuAuthenticationError  # noqa: E402
from advocu.exceptions import AdvocuError  # noqa: E402
from advocu.exceptions import AdvocuHTTPError  # noqa: E402
from advocu.exceptions import AdvocuNotFoundError  # noqa: E402
from advocu.exceptions import AdvocuParseError  # noqa: E402
from advocu.exceptions import AdvocuRateLimitError  # noqa: E402
from advocu.exceptions import AdvocuValidationError  # noqa: E402
from advocu.models import Activity  # noqa: E402
from advocu.models import ActivityPage  # noqa: E402
from advocu.models import ActivityType  # noqa: E402
from advocu.models import AttendeesMetricsWrite  # noqa: E402
from advocu.models import ContentCreationWrite  # noqa: E402
from advocu.models import ContentType  # noqa: E402
from advocu.models import DraftCreated  # noqa: E402
from advocu.models import EventFormat  # noqa: E402
from advocu.models import ImpactMetricsWrite  # noqa: E402
from advocu.models import InteractionFormat  # noqa: E402
from advocu.models import InteractionType  # noqa: E402
from advocu.models import InteractionWithGooglersWrite  # noqa: E402
from advocu.models import MentoringWrite  # noqa: E402
from advocu.models import ProductFeedbackContentType  # noqa: E402
from advocu.models import ProductFeedbackGivenWrite  # noqa: E402
from advocu.models import PublicSpeakingWrite  # noqa: E402
from advocu.models import ReadersMetricsWrite  # noqa: E402
from advocu.models import SignificanceType  # noqa: E402
from advocu.models import StoriesWrite  # noqa: E402
from advocu.models import TimeSpentMetricsWrite  # noqa: E402
from advocu.models import WorkshopWrite  # noqa: E402
from advocu.models import WritableActivityType  # noqa: E402
from advocu.models import describe_enums  # noqa: E402
from advocu.stats import ActivityStats  # noqa: E402
from advocu.stats import summarize_activities  # noqa: E402
from advocu.tags import TAGS_ALL  # noqa: E402
from advocu.tags import TAGS_DRAFT  # noqa: E402
from advocu.tags import search_tags  # noqa: E402
from advocu.tags import suggest_tags  # noqa: E402
from advocu.transport import RateLimiter  # noqa: E402

__all__ = [
    "Activity",
    "ActivityPage",
    "ActivityStats",
    "ActivityType",
    "AdvocuAuthenticationError",
    "AdvocuClient",
    "AdvocuError",
    "AdvocuHTTPError",
    "AdvocuNotFoundError",
    "AdvocuParseError",
    "AdvocuRateLimitError",
    "AdvocuValidationError",
    "AsyncAdvocuClient",
    "AttendeesMetricsWrite",
    "ContentCreationWrite",
    "ContentType",
    "DraftCreated",
    "EventFormat",
    "ImpactMetricsWrite",
    "InteractionFormat",
    "InteractionType",
    "InteractionWithGooglersWrite",
    "MentoringWrite",
    "PreparedDraft",
    "PreparedUpdate",
    "ProductFeedbackContentType",
    "ProductFeedbackGivenWrite",
    "PublicSpeakingWrite",
    "RateLimiter",
    "ReadersMetricsWrite",
    "SignificanceType",
    "StoriesWrite",
    "TAGS_ALL",
    "TAGS_DRAFT",
    "TimeSpentMetricsWrite",
    "WorkshopWrite",
    "WritableActivityType",
    "__version__",
    "describe_enums",
    "filter_activities",
    "find_possible_duplicates",
    "search_tags",
    "suggest_tags",
    "summarize_activities",
]
