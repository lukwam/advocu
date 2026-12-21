"""Advocu GDE tag lists and lookup/validation helpers.

Advocu exposes two tag vocabularies in its Personal API documentation:

- ``TAGS_DRAFT``: the draft vocabulary, accepted by ``POST /activity-drafts/*``.
  Two entries intentionally carry a trailing space as served by Advocu:
  ``"Cloud - BigQuery "`` and ``"Cloud - Conversational Data Analytics "``.
- ``TAGS_ALL``: the full vocabulary, accepted by ``PATCH /activities/{activityId}``
  and returned in ``GET /activities`` responses.

Because Advocu updates tag lists over time, write operations validate loosely
by default (normalizing trailing-space matches and issuing a warning for
unknown tags) unless ``strict_tags=True`` is requested.
"""

import difflib
import warnings
from collections.abc import Iterable

#: Draft tag vocabulary accepted by POST /activity-drafts/* (GDE community).
TAGS_DRAFT: tuple[str, ...] = (
    "AI",
    "AI - A2UI",
    "AI - AI Studio",
    "AI - Agent Development Kit (ADK)",
    "AI - Antigravity",
    "AI - Antigravity CLI",
    "AI - Colab",
    "AI - Gemini",
    "AI - Gemma",
    "AI - Genkit",
    "AI - JAX",
    "AI - Kaggle",
    "AI - Keras",
    "AI - LiteRT",
    "AI - MediaPipe",
    "AI - TPU",
    "AI - TorchTPU",
    "AI - vLLM",
    "Android",
    "Android - Adaptive",
    "Android - Developer Productivity",
    "Android - Differentiated",
    "Android - Intelligent",
    "Android - XR",
    "Angular",
    "Build with AI",
    "Cloud - Agent Sandbox",
    "Cloud - Agent Substrate",
    "Cloud - AlloyDB",
    "Cloud - BigQuery ",
    "Cloud - Cloud Developer Agent Plugin",
    "Cloud - Cloud Firestore",
    "Cloud - Cloud Run",
    "Cloud - Cloud SQL",
    "Cloud - CodeMender",
    "Cloud - Conversational Data Analytics ",
    "Cloud - Data Agent Kit",
    "Cloud - GKE",
    "Cloud - Gemini Platform",
    "Cloud - Lakehouse for Apache Iceberg",
    "Cloud - Model Armor",
    "Cloud - OneMCP",
    "Dart / Flutter",
    "DevFest",
    "Earth Engine",
    "Firebase",
    "Firebase - AI Logic",
    "Firebase - AI Monitoring",
    "Firebase - App Check",
    "Firebase - App Distribution",
    "Firebase - App Hosting",
    "Firebase - Authentication",
    "Firebase - Cloud Messaging",
    "Firebase - Crashlytics",
    "Firebase - Firestore",
    "Firebase - Functions",
    "Firebase - Performance",
    "Firebase - Realtime Database",
    "Firebase - Remote Config",
    "Firebase - SQL Connect",
    "Flutter - Gen UI",
    "Golang",
    "Google Cloud",
    "Google I/O Extended",
    "Google Maps Platform",
    "Google Workspace",
    "Identity",
    "Identity - Google OAuth",
    "Identity - Sign in with Google",
    "Open Source",
    "Payments",
    "Payments - Google Pay",
    "Payments - Google Wallet",
    "UX / UI Design",
    "Web",
    "Web - AI for Web Developers",
    "Web - Browser Extensions",
    "Web - CSS & UI",
    "Web - DevTools & Browser Automation",
    "Web - Fugu/PWA APIs",
    "Web - Identity",
    "Web - Performance",
    "Workspace - Add Ons",
    "Workspace - AppSheet",
    "Workspace - Google Apps Script",
    "Workspace - Google Workspace (REST) APIs",
)

#: Full tag vocabulary referenced by GET /activities and PATCH /activities/{id}.
TAGS_ALL: tuple[str, ...] = (
    "AI",
    "AI - A2UI",
    "AI - AI Studio",
    "AI - Agent Development Kit (ADK)",
    "AI - Agents",
    "AI - Antigravity",
    "AI - Antigravity CLI",
    "AI - Colab",
    "AI - Gemini",
    "AI - Gemini CLI",
    "AI - Gemma",
    "AI - Generative AI",
    "AI - Genkit",
    "AI - JAX",
    "AI - Kaggle",
    "AI - Keras",
    "AI - LLM",
    "AI - LiteRT",
    "AI - ML Engineering (MLOps)",
    "AI - MediaPipe",
    "AI - On-Device AI",
    "AI - Responsible AI",
    "AI - TPU",
    "AI - TensorFlow",
    "AI - TensorFlow Extended",
    "AI - Tensorflow.js",
    "AI - TorchTPU",
    "AI - Veo",
    "AI - vLLM",
    "AI Math Clubs",
    "AI Paper Reading Clubs",
    "AIY Kits",
    "AMP",
    "AMP Frontend",
    "AMP Performance",
    "AR/VR",
    "Accessibility on Android",
    "Actions on Google",
    "Android",
    "Android - ARCore",
    "Android - Adaptive",
    "Android - Android Auto",
    "Android - Android Dev Tools",
    "Android - Android Studio",
    "Android - Android TV",
    "Android - App Architecture & Arch Components",
    "Android - App Indexing",
    "Android - App Performance",
    "Android - App Quality",
    "Android - Camera",
    "Android - Composer",
    "Android - Developer Productivity",
    "Android - Differentiated",
    "Android - Form Factors",
    "Android - Gemini Nano",
    "Android - Intelligent",
    "Android - Jetpack",
    "Android - Jetpack Compose",
    "Android - Kotlin",
    "Android - Material Design",
    "Android - Media",
    "Android - Modern Android Development",
    "Android - Modern UI",
    "Android - NDK",
    "Android - Passkeys",
    "Android - Performance",
    "Android - Vulkan",
    "Android - Wear OS",
    "Android - Widgets",
    "Android - XR",
    "Android Things",
    "Angular",
    "Apache Beam",
    "App Engine (GAE)",
    "App Security",
    "Assistant",
    "Bigtable",
    "Billing APIs",
    "Branding",
    "Browser Extension",
    "Build with AI",
    "CSS",
    "Chat Apps",
    "Chrome",
    "Client Libraries",
    "Cloud - AI Tools",
    "Cloud - API Gateways",
    "Cloud - Agent Sandbox",
    "Cloud - Agent Substrate",
    "Cloud - AlloyDB",
    "Cloud - App Development",
    "Cloud - BigQuery",
    "Cloud - Cloud Developer Agent Plugin",
    "Cloud - Cloud Firestore",
    "Cloud - Cloud Run",
    "Cloud - Cloud SQL",
    "Cloud - CodeMender",
    "Cloud - Compute, Networking, Storage",
    "Cloud - Conversational Data Analytics",
    "Cloud - Data",
    "Cloud - Data Agent Kit",
    "Cloud - GKE",
    "Cloud - Gemini Platform",
    "Cloud - Lakehouse for Apache Iceberg",
    "Cloud - Model Armor",
    "Cloud - OneMCP",
    "Cloud - Operations & Management",
    "Cloud - Security",
    "Cloud - Serverless & Containers",
    "Cloud AutoML",
    "Cloud Build",
    "Cloud Conversational AI",
    "Cloud Endpoints",
    "Cloud Functions (GCF)",
    "Cloud IoT Core",
    "Cloud ML Engine",
    "Cloud ML Engineering",
    "Cloud NLP, Translation, and Documents",
    "Cloud Scheduler Services",
    "Cloud Spanner",
    "Cloud Storage",
    "Cloud Study Jam",
    "Cloud TPU",
    "Cloud Tabular Data",
    "Cloud Vision & Video",
    "CloudShell",
    "Community Leading",
    "Composer",
    "Compute Engine (GCE)",
    "Containers",
    "Conversational Design Workshop",
    "Convosprint",
    "Core Web Vitals",
    "Crashlytics",
    "Dart / Flutter",
    "Data Analysis",
    "Dataflow",
    "Datalab",
    "Dataprep",
    "Dataproc",
    "Datastore",
    "Daydream",
    "Deep Learning",
    "Dev Library",
    "Dev Ops",
    "DevFest",
    "Dialogflow",
    "Dialogflow Enterprise Edition",
    "Distribution",
    "Diversity & Inclusion",
    "Docker",
    "Duet AI",
    "EE Python API",
    "Earth Engine",
    "Firebase",
    "Firebase - A/B Testing",
    "Firebase - AI Logic",
    "Firebase - AI Monitoring",
    "Firebase - Analytics",
    "Firebase - App Check",
    "Firebase - App Distribution",
    "Firebase - App Hosting",
    "Firebase - Authentication",
    "Firebase - Cloud Messaging",
    "Firebase - Crashlytics",
    "Firebase - Firebase Studio",
    "Firebase - Firestore",
    "Firebase - Functions",
    "Firebase - Performance",
    "Firebase - Realtime Database",
    "Firebase - Remote Config",
    "Firebase - SQL Connect",
    "Firebase - Test Lab",
    "Firebase Performance",
    "Firebase Real Time DB",
    "Flutter - Gen UI",
    "Forseti",
    "Framework",
    "GCP credit supported",
    "GPU",
    "Geemap",
    "Generic Android",
    "Genomics",
    "Go",
    "Golang",
    "Google API",
    "Google APIs for iOS",
    "Google Analytics",
    "Google App Maker",
    "Google Cloud",
    "Google Cloud Skills Boost credit supported",
    "Google Design Sprints",
    "Google DevRel",
    "Google Drive",
    "Google I/O Extended",
    "Google Maps Platform",
    "Google Play",
    "Google Workspace",
    "Google Workspace APIs",
    "Google Workspace EDU",
    "Google Workspace Product",
    "HTML5",
    "Hangouts Chat",
    "Identity",
    "Identity - Google OAuth",
    "Identity - Sign in with Google",
    "Identity and Access Management",
    "Interaction Design",
    "International Women's Day",
    "Internet of Things",
    "IoT Core",
    "Istio",
    "JAX/Flax",
    "Java",
    "Javascript",
    "Jump Start Solutions",
    "Kaggle",
    "Kaggle Models",
    "Kubernetes",
    "ML APIs",
    "ML Campaign - ML Olympiad",
    "ML Focus Area - Applied ML",
    "ML Focus Area - ML Engineering(MLOps)",
    "ML Focus Area - ML Research",
    "ML Focus Area - On-Device ML",
    "ML Focus Area - Responsible ML/AI",
    "ML Kit",
    "ML Products - Bard",
    "ML Products - BigQuery ML",
    "ML Products - Cloud AI",
    "ML Products - JAX/Flax",
    "ML Products - Kaggle",
    "ML Products - Keras",
    "ML Products - MakerSuite",
    "ML Products - MediaPipe",
    "ML Products - PaLM API",
    "ML Products - TFLite",
    "ML Products - TFX",
    "ML Products - TPU",
    "ML Products - TensorFlow Core",
    "ML Products - TensorFlow Recommendations",
    "ML Products - TensorFlow.js",
    "ML Products - Tensorflow Lite",
    "ML Products - Vertex AI",
    "ML Study Jams",
    "Machine Learning",
    "Marketing",
    "Material 3",
    "Meet Apps",
    "Memorystore",
    "Mentoring",
    "Modern Architecture",
    "Monetization",
    "Native Development Kit",
    "On-Device ML",
    "Open Source",
    "OpenCensus",
    "PWA",
    "Payments",
    "Payments - Google Pay",
    "Payments - Google Wallet",
    "Play Instant Apps",
    "Polymer",
    "Prediction",
    "Product Strategy",
    "Progressive Web Apps and Project Fugu",
    "Pub/Sub",
    "Python",
    "RAG",
    "Resource Manager",
    "Road to Google Developers Certification",
    "RxJS",
    "SRE",
    "Security & Networking",
    "Security, Privacy, Payments, and Identity",
    "Sensors",
    "Serverless App Development",
    "Social Impact",
    "Speaking",
    "Speech to Text API",
    "Spinnaker",
    "Sprint Master",
    "Stackdriver",
    "Startup Mentoring",
    "Startup Talks",
    "Startup Training",
    "Storage",
    "TFX",
    "TensorFlow Core",
    "Text to Speech API",
    "Training",
    "Translate API",
    "Tuning",
    "UI Toolkit",
    "UI and Tooling",
    "UX / UI Design",
    "UX App Review",
    "User Research",
    "V8",
    "Video Intelligence API",
    "Vision API",
    "Visual Design",
    "Wearables",
    "Web",
    "Web - AI for Web Developers",
    "Web - Browser Extensions",
    "Web - CSS & UI",
    "Web - DevTools & Browser Automation",
    "Web - Fugu/PWA APIs",
    "Web - Identity",
    "Web - Performance",
    "Web Assembly",
    "Web Capabilities",
    "Web Components",
    "Web Installability",
    "Web Media Technologies",
    "Web Navigation",
    "Web Offline",
    "Web Privacy",
    "Web RTC",
    "Web Security",
    "Web Technologies",
    "Web UX",
    "WebAssembly",
    "Workspace - Add Ons",
    "Workspace - AppSheet",
    "Workspace - Google Apps Script",
    "Workspace - Google Workspace (REST) APIs",
    "dotNet",
    "gRPC",
    "gVisor",
)

TAGS_DRAFT_SET: frozenset[str] = frozenset(TAGS_DRAFT)
TAGS_ALL_SET: frozenset[str] = frozenset(TAGS_ALL)

# Maps stripped lowercase tag -> exact canonical string in each vocabulary.
_DRAFT_BY_NORM: dict[str, str] = {tag.strip().casefold(): tag for tag in TAGS_DRAFT}
_ALL_BY_NORM: dict[str, str] = {tag.strip().casefold(): tag for tag in TAGS_ALL}


def should_validate_gde_tags(community: str) -> bool:
    """Return True when tags should be checked against the GDE tag vocabularies.

    Built-in tag lists are specific to the ``gde`` community; non-GDE
    communities always skip GDE tag checks because GDE tag names do not apply
    to other Advocu communities.
    """
    # Literal "gde" (instead of transport.DEFAULT_COMMUNITY) keeps tags.py free of transport imports.
    return community.lower() == "gde"


def normalize_tag(tag: str, *, for_draft: bool = True) -> tuple[str, bool]:
    """Return ``(canonical_tag, known)`` for ``tag`` in the chosen vocabulary.

    Handles exact matches as well as stripped/case-insensitive matches (which
    also maps ``"Cloud - BigQuery"`` to ``"Cloud - BigQuery "`` for drafts).
    Unknown tags are returned unchanged with ``known=False``.
    """
    exact = TAGS_DRAFT_SET if for_draft else TAGS_ALL_SET
    if tag in exact:
        return tag, True
    lookup = _DRAFT_BY_NORM if for_draft else _ALL_BY_NORM
    matched = lookup.get(tag.strip().casefold())
    if matched is not None:
        return matched, True
    return tag, False


def suggest_close_matches(
    value: str,
    candidates: Iterable[str],
    *,
    limit: int = 3,
    cutoff: float = 0.55,
) -> list[str]:
    """Return case-insensitive close matches from ``candidates`` preserving canonical casing."""
    needle = value.strip().casefold()
    if not needle:
        return []
    by_norm: dict[str, str] = {}
    for candidate in candidates:
        by_norm.setdefault(candidate.strip().casefold(), candidate)
    close_norms = difflib.get_close_matches(needle, list(by_norm), n=limit, cutoff=cutoff)
    return [by_norm[norm] for norm in close_norms]


def suggest_tags(tag: str, *, for_draft: bool = True, limit: int = 3) -> list[str]:
    """Return close canonical GDE tag matches for ``tag`` (pure, side-effect free)."""
    source = TAGS_DRAFT if for_draft else TAGS_ALL
    return suggest_close_matches(tag, source, limit=limit)


def check_tags(
    tags: Iterable[str],
    *,
    for_draft: bool = True,
    strict: bool = False,
) -> tuple[list[str], list[str]]:
    """Normalize and validate tags without mutating global warning state.

    Returns ``(normalized_tags, warning_messages)``. Known tags are normalized
    to the exact string Advocu expects (including trailing spaces where
    required on draft tags). Unknown tags raise ``ValueError`` when
    ``strict=True`` and are returned in ``warning_messages`` when
    ``strict=False``, including close-match suggestions when available.
    """
    normalized: list[str] = []
    unknown: list[str] = []
    for tag in tags:
        canonical, known = normalize_tag(tag, for_draft=for_draft)
        normalized.append(canonical)
        if not known:
            unknown.append(tag)
    warning_messages: list[str] = []
    if unknown:
        scope = "draft" if for_draft else "activity"
        parts: list[str] = []
        for tag in unknown:
            suggestions = suggest_tags(tag, for_draft=for_draft)
            if suggestions:
                sugg_text = ", ".join(repr(s) for s in suggestions)
                parts.append(f"{tag!r} (did you mean: {sugg_text}?)")
            else:
                parts.append(repr(tag))
        message = f"Unknown Advocu {scope} tag(s): {', '.join(parts)}"
        if strict:
            raise ValueError(message)
        warning_messages.append(message)
    return normalized, warning_messages


def validate_tags(
    tags: Iterable[str],
    *,
    for_draft: bool = True,
    strict: bool = False,
) -> list[str]:
    """Normalize and validate tags for a draft or activity update.

    Known tags are normalized to the exact string Advocu expects (including
    trailing spaces where required on draft tags). Unknown tags trigger a
    ``UserWarning`` when ``strict=False`` and raise ``ValueError`` when
    ``strict=True``.
    """
    normalized, warning_messages = check_tags(tags, for_draft=for_draft, strict=strict)
    for message in warning_messages:
        warnings.warn(message, UserWarning, stacklevel=3)
    return normalized


def search_tags(query: str | None = None, *, scope: str = "draft") -> list[str]:
    """Return Advocu tags matching ``query`` (case-insensitive substring).

    ``scope`` is ``"draft"`` (the draft vocabulary, accepted when creating
    drafts) or ``"all"`` (the full vocabulary, used when reading and updating).
    """
    if scope not in ("draft", "all"):
        raise ValueError(f"Unknown tag scope {scope!r}: expected 'draft' or 'all'")
    source = TAGS_DRAFT if scope == "draft" else TAGS_ALL
    if not query:
        return list(source)
    needle = query.strip().casefold()
    return [tag for tag in source if needle in tag.casefold()]
