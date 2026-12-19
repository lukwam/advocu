"""Shared fixtures and sample payloads for offline advocu tests."""

from typing import Any

from advocu.models import Activity


def sample_activity_payload(
    activity_type: str = "content-creation",
    activity_id: str = "act-1",
    **overrides: Any,
) -> dict[str, Any]:
    """Return a realistic Advocu Activity JSON object for any of the 9 types."""
    by_type: dict[str, dict[str, Any]] = {
        "content-creation": {
            "contentType": "Articles",
            "title": "Typed Firestore models with firedantic",
            "description": "<p>How to type Firestore models.</p>",
            "description_plain_text": "How to type Firestore models.",
            "tags": ["Firebase - Firestore", "Open Source"],
            "metrics": {"readers": 250},
            "activityDate": "2026-12-01",
            "activityUrl": "https://medium.com/@example/post",
            "private": False,
        },
        "github-repository": {
            "title": "lukwam/advocu",
            "description": "Advocu client library",
            "activityUrl": "https://github.com/lukwam/advocu",
            "activityDate": "2026-12-18",
            "metrics": {"stars": 42, "forks": 5, "watching": 3},
            "labels": ["python", "gde"],
            "repositoryData": {"id": "123", "repository": "advocu", "owner": "lukwam"},
            "available": True,
        },
        "interaction-with-googlers": {
            "title": "Cloud Run roadmap feedback",
            "description": "<p>Shared production feedback.</p>",
            "description_plain_text": "Shared production feedback.",
            "format": "Online feedback sessions",
            "interactionType": "Product feedback (research studies, roadmap input, Customer Advisory Boards, EAP)",
            "tags": ["Cloud - Cloud Run"],
            "metrics": {"timeSpent": 60},
            "activityDate": "2026-11-15",
            "additionalLinks": "<p>https://example.com/notes</p>",
            "additionalLinks_plain_text": "https://example.com/notes",
            "private": True,
        },
        "mentoring": {
            "title": "Startup Cloud Architecture Mentoring",
            "description": "<p>Reviewed Kubernetes workloads.</p>",
            "description_plain_text": "Reviewed Kubernetes workloads.",
            "tags": ["Cloud - GKE"],
            "metrics": {"attendees": 4},
            "eventFormat": "Virtual",
            "activityDate": "2026-10-10",
            "private": False,
        },
        "product-feedback-given": {
            "title": "Gemini API Early Access Feedback",
            "description": "<p>Evaluated tool calling.</p>",
            "description_plain_text": "Evaluated tool calling.",
            "contentType": "Early access program",
            "productDescription": "<p>Gemini API</p>",
            "productDescription_plain_text": "Gemini API",
            "tags": ["AI - Gemini"],
            "metrics": {"timeSpent": 90},
            "activityDate": "2026-09-20",
            "private": True,
        },
        "public-speaking": {
            "title": "Building MCP Servers in Python",
            "description": "<p>Live coding session at DevFest.</p>",
            "description_plain_text": "Live coding session at DevFest.",
            "tags": ["DevFest", "AI"],
            "metrics": {"attendees": 120},
            "eventFormat": "Hybrid",
            "country": "United States",
            "countryIso": "US",
            "city": "San Francisco",
            "cityState": "California",
            "inPersonAttendees": 80,
            "activityDate": "2026-11-01",
            "activityUrl": "https://gdg.community.dev/events/example",
            "private": False,
        },
        "stories": {
            "title": "Open source community impact",
            "description": "<p>Adopted by 100 teams.</p>",
            "description_plain_text": "Adopted by 100 teams.",
            "whyIsSignificant": "<p>Saved thousands of hours.</p>",
            "whyIsSignificant_plain_text": "Saved thousands of hours.",
            "significanceType": "Technology / Open source",
            "activityUrl": "https://example.com/story",
            "tags": ["Open Source"],
            "metrics": {"impact": 1000},
            "private": False,
        },
        "workshop": {
            "title": "Hands-on Cloud Run Workshop",
            "description": "<p>Deployed Python services.</p>",
            "description_plain_text": "Deployed Python services.",
            "tags": ["Cloud - Cloud Run", "Build with AI"],
            "metrics": {"attendees": 35},
            "eventFormat": "In-Person",
            "country": "Sweden",
            "countryIso": "SE",
            "city": "Stockholm",
            "activityDate": "2026-08-15",
            "private": False,
        },
        "youtube-video": {
            "title": "Python Packaging Deep Dive",
            "description": "Walkthrough video",
            "description_plain_text": "Walkthrough video",
            "activityUrl": "https://youtube.com/watch?v=abc123",
            "activityDate": "2026-07-01",
            "metrics": {"views": 5000, "likes": 200, "comments": 18},
            "videoData": {"id": "abc123"},
            "available": True,
        },
    }
    data = dict(by_type[activity_type])
    if "data" in overrides:
        data.update(overrides.pop("data"))
    payload: dict[str, Any] = {
        "activityId": activity_id,
        "type": activity_type,
        "data": data,
        "submissionDate": "2026-12-02T10:00:00Z",
        "updatedDate": "2026-12-03T12:00:00Z",
    }
    payload.update(overrides)
    return payload


def sample_activity(activity_type: str = "content-creation", activity_id: str = "act-1", **overrides: Any) -> Activity:
    return Activity.model_validate(sample_activity_payload(activity_type, activity_id, **overrides))
