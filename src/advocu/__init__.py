"""Python client, CLI, and MCP server for the Advocu Personal API."""

__version__ = "0.2.0"

# defined before the imports: advocu.client imports __version__
from advocu.client import AdvocuClient
from advocu.client import AsyncAdvocuClient
from advocu.client import PreparedDraft
from advocu.client import PreparedUpdate
from advocu.client import filter_activities
from advocu.client import find_possible_duplicates
from advocu.exceptions import AdvocuAuthenticationError
from advocu.exceptions import AdvocuError
from advocu.exceptions import AdvocuHTTPError
from advocu.exceptions import AdvocuNotFoundError
from advocu.exceptions import AdvocuParseError
from advocu.exceptions import AdvocuRateLimitError
from advocu.exceptions import AdvocuValidationError
from advocu.models import Activity
from advocu.models import ActivityPage
from advocu.models import ActivityType
from advocu.models import AttendeesMetricsWrite
from advocu.models import ContentCreationWrite
from advocu.models import ContentType
from advocu.models import DraftCreated
from advocu.models import EventFormat
from advocu.models import ImpactMetricsWrite
from advocu.models import InteractionFormat
from advocu.models import InteractionType
from advocu.models import InteractionWithGooglersWrite
from advocu.models import MentoringWrite
from advocu.models import ProductFeedbackContentType
from advocu.models import ProductFeedbackGivenWrite
from advocu.models import PublicSpeakingWrite
from advocu.models import ReadersMetricsWrite
from advocu.models import SignificanceType
from advocu.models import StoriesWrite
from advocu.models import TimeSpentMetricsWrite
from advocu.models import WorkshopWrite
from advocu.models import WritableActivityType
from advocu.models import describe_enums
from advocu.stats import ActivityStats
from advocu.stats import summarize_activities
from advocu.tags import TAGS_ALL
from advocu.tags import TAGS_DRAFT
from advocu.tags import search_tags
from advocu.tags import suggest_tags
from advocu.transport import RateLimiter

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
