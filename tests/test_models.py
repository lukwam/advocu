"""Tests for Advocu read/write models, validation rules and schema descriptions."""

import datetime

import pydantic
import pytest

from advocu.exceptions import AdvocuParseError
from advocu.models import Activity
from advocu.models import ActivityPage
from advocu.models import ActivityType
from advocu.models import ContentCreationData
from advocu.models import ContentCreationWrite
from advocu.models import GenericActivityData
from advocu.models import GitHubRepositoryData
from advocu.models import InteractionWithGooglersData
from advocu.models import InteractionWithGooglersWrite
from advocu.models import MentoringData
from advocu.models import MentoringWrite
from advocu.models import ProductFeedbackGivenData
from advocu.models import ProductFeedbackGivenWrite
from advocu.models import PublicSpeakingData
from advocu.models import PublicSpeakingWrite
from advocu.models import StoriesData
from advocu.models import StoriesWrite
from advocu.models import WorkshopData
from advocu.models import WorkshopWrite
from advocu.models import WritableActivityType
from advocu.models import YouTubeVideoData
from advocu.models import describe_enums
from advocu.models import describe_write_schema
from advocu.models import parse
from advocu.models import parse_list
from advocu.models import resolve_writable_type
from tests.conftest import sample_activity_payload


@pytest.mark.parametrize(
    "activity_type,expected_cls,expected_metric,writable",
    [
        ("content-creation", ContentCreationData, ("readers", 250), True),
        ("github-repository", GitHubRepositoryData, ("stars", 42), False),
        ("interaction-with-googlers", InteractionWithGooglersData, ("timeSpent", 60), True),
        ("mentoring", MentoringData, ("attendees", 4), True),
        ("product-feedback-given", ProductFeedbackGivenData, ("timeSpent", 90), True),
        ("public-speaking", PublicSpeakingData, ("attendees", 120), True),
        ("stories", StoriesData, ("impact", 1000), True),
        ("workshop", WorkshopData, ("attendees", 35), True),
        ("youtube-video", YouTubeVideoData, ("views", 5000), False),
    ],
)
def test_read_models_discriminate_all_nine_types(activity_type, expected_cls, expected_metric, writable):
    act = parse(Activity, sample_activity_payload(activity_type))
    assert isinstance(act.data, expected_cls)
    assert act.type_value == activity_type
    assert act.primary_metric == expected_metric
    assert act.is_writable is writable
    assert act.title


def test_read_model_fallback_for_unknown_future_type():
    raw = {
        "activityId": "future-1",
        "type": "podcast-guest",
        "data": {"title": "Future type", "extraField": 123},
        "submissionDate": "2026-12-18T00:00:00Z",
        "updatedDate": "2026-12-18T00:00:00Z",
        "archiveDate": "2026-12-19T00:00:00Z",
    }
    act = parse(Activity, raw)
    assert isinstance(act.data, GenericActivityData)
    assert act.is_archived is True
    assert act.is_writable is False
    assert act.data.extraField == 123


def test_activity_page_has_more():
    act = sample_activity_payload()
    assert ActivityPage.model_validate({"content": [act] * 10, "page": 0, "size": 10}).has_more is True
    assert ActivityPage.model_validate({"content": [act] * 3, "page": 0, "size": 10}).has_more is False
    assert ActivityPage.model_validate({"content": [act] * 10, "page": 0, "size": 10, "last": True}).has_more is False
    assert ActivityPage.model_validate({"content": [act] * 2, "page": 0, "size": 10, "last": False}).has_more is True
    assert ActivityPage.model_validate({"content": [act], "page": 1, "size": 10, "totalPages": 2}).has_more is False
    assert ActivityPage.model_validate({"content": [act], "page": 0, "size": 10, "totalPages": 2}).has_more is True


def test_write_models_accept_snake_and_camel_and_serialize_to_camel():
    draft = ContentCreationWrite(
        content_type="Articles",
        title="Typed Firestore models",
        description="A practical guide.",
        tags=["Cloud - BigQuery", "Open Source"],
        metrics={"readers": 250},
        activity_date=datetime.date(2026, 12, 1),
        activity_url="https://example.com/post",
        additional_info="Extra context",
        private=False,
    )
    payload = draft.to_payload(for_draft=True)
    assert payload == {
        "contentType": "Articles",
        "title": "Typed Firestore models",
        "description": "A practical guide.",
        "tags": ["Cloud - BigQuery ", "Open Source"],
        "metrics": {"readers": 250},
        "activityDate": "2026-12-01",
        "activityUrl": "https://example.com/post",
        "additionalInfo": "Extra context",
        "private": False,
    }

    camel = InteractionWithGooglersWrite(
        title="Feedback session",
        format="Survey",
        interactionType="GitHub",
        metrics={"timeSpent": 30},
        additionalLinks="https://github.com/example/issue/1",
    )
    assert camel.to_payload(for_draft=True)["metrics"] == {"timeSpent": 30}


def test_write_model_constraints_and_event_conditionals():
    # Title too short
    with pytest.raises(pydantic.ValidationError):
        ContentCreationWrite(title="ab")

    # Bad date
    with pytest.raises(pydantic.ValidationError):
        ContentCreationWrite(activity_date="2026-02-30")
    with pytest.raises(pydantic.ValidationError):
        ContentCreationWrite(activity_date="12/01/2026")

    # Bad URL
    with pytest.raises(pydantic.ValidationError):
        ContentCreationWrite(activity_url="ftp://example.com")

    # Unknown extra field forbidden
    with pytest.raises(pydantic.ValidationError):
        ContentCreationWrite(imageUrl="https://example.com/img.png")

    # Virtual event rejects location fields
    with pytest.raises(pydantic.ValidationError, match="In-Person"):
        PublicSpeakingWrite(eventFormat="Virtual", city="Stockholm")

    # In-Person event rejects inPersonAttendees
    with pytest.raises(pydantic.ValidationError, match="Hybrid"):
        WorkshopWrite(eventFormat="In-Person", country="Sweden", city="Stockholm", inPersonAttendees=10)

    # Hybrid event accepts both
    hybrid = MentoringWrite(
        event_format="Hybrid",
        country="Sweden",
        city="Stockholm",
        in_person_attendees=5,
        metrics={"attendees": 20},
    )
    assert hybrid.to_payload(for_draft=True)["inPersonAttendees"] == 5

    # Patch without eventFormat still allows updating city alone
    patch = WorkshopWrite(city="Gothenburg")
    assert patch.to_payload(for_draft=False) == {"city": "Gothenburg"}

    # Product feedback max length 500
    with pytest.raises(pydantic.ValidationError):
        ProductFeedbackGivenWrite(productDescription="x" * 501)

    # Stories has no activityDate
    with pytest.raises(pydantic.ValidationError):
        StoriesWrite(activityDate="2026-12-01")


def test_parse_errors_hide_values():
    with pytest.raises(AdvocuParseError) as exc:
        parse(Activity, {"activityId": "secret-id-value", "type": "content-creation"})
    assert "secret-id-value" not in str(exc.value)
    assert "submissionDate" in str(exc.value)

    with pytest.raises(AdvocuParseError):
        parse(Activity, ["not-a-dict"])

    with pytest.raises(AdvocuParseError):
        parse_list(Activity, {"not": "a-list"})


def test_describe_write_schema_for_all_types():
    for t in WritableActivityType:
        schema = describe_write_schema(t)
        assert schema["type"] == t.value
        assert f"/activity-drafts/{t.value}" in schema["draft_endpoint"]
        assert "properties" in schema["schema"]

    with pytest.raises(ValueError, match="Unsupported writable activity type"):
        describe_write_schema(ActivityType.GITHUB_REPOSITORY.value)


def test_fuzzy_suggestions_on_types_and_enums_and_describe_enums():
    with pytest.raises(ValueError, match=r"Did you mean: 'public-speaking'\?"):
        resolve_writable_type("public-speeking")

    with pytest.raises(pydantic.ValidationError, match=r"Did you mean: 'Articles'\?"):
        ContentCreationWrite(content_type="Articels")  # type: ignore[arg-type]

    with pytest.raises(pydantic.ValidationError, match=r"Did you mean: 'In-Person'\?"):
        PublicSpeakingWrite(event_format="In Person")  # type: ignore[arg-type]

    # Wrong-case-only enum values normalize automatically, matching tag behavior
    assert PublicSpeakingWrite(event_format="in-person").to_payload()["eventFormat"] == "In-Person"  # type: ignore[arg-type]
    assert ContentCreationWrite(content_type="articles").to_payload()["contentType"] == "Articles"  # type: ignore[arg-type]

    enums = describe_enums()
    assert enums["community"] == "gde"
    assert "GDE" in enums["note"]
    assert len(enums["activity_types"]["all"]) == 9
    assert len(enums["activity_types"]["writable"]) == 7
    assert enums["activity_types"]["read_only"] == ["github-repository", "youtube-video"]
    assert set(enums["enums"]) == {
        "contentType",
        "eventFormat",
        "format",
        "interactionType",
        "productFeedbackContentType",
        "significanceType",
    }
    assert "country" not in enums["enums"]
    assert "countries" not in enums["enums"]
    assert enums["tags"]["draft_count"] == 86
    assert enums["tags"]["all_count"] == 331
