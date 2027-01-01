"""Verify generated reference docs stay current and tutorial Python examples run cleanly."""

import importlib.util
import re
from pathlib import Path

import httpx
import respx

REPO_ROOT = Path(__file__).parent.parent
TUTORIAL_PATH = REPO_ROOT / "docs" / "tutorials" / "getting-started.md"
GEN_DOCS_PATH = REPO_ROOT / "scripts" / "gen_docs.py"

PYTHON_BLOCK_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)

SAMPLE_ACTIVITY = {
    "activityId": "act-doc-1",
    "type": "content-creation",
    "submissionDate": "2026-05-01T12:00:00Z",
    "updatedDate": "2026-05-01T12:00:00Z",
    "data": {
        "title": "Typed Advocu Client",
        "contentType": "Articles",
        "activityDate": "2026-05-01",
        "tags": ["Python"],
        "metrics": {"readers": 1200},
    },
}


def test_generated_reference_docs_and_mcp_schema_are_up_to_date():
    spec = importlib.util.spec_from_file_location("gen_docs", GEN_DOCS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    targets: dict[Path, str] = module.build_targets()
    stale = [
        str(path.relative_to(REPO_ROOT))
        for path, expected in targets.items()
        if not path.exists() or path.read_text(encoding="utf-8") != expected
    ]
    assert not stale, f"Generated docs are stale ({', '.join(stale)}). Run `uv run python scripts/gen_docs.py`."


def test_getting_started_python_examples_run_offline():
    markdown = TUTORIAL_PATH.read_text(encoding="utf-8")
    blocks = PYTHON_BLOCK_RE.findall(markdown)
    assert len(blocks) >= 4, f"Expected at least 4 Python example blocks in {TUTORIAL_PATH}"

    with respx.mock(assert_all_called=False) as router:
        router.get("https://api.advocu.com/personal-api/v1/gde/activities").mock(
            return_value=httpx.Response(200, json={"content": [SAMPLE_ACTIVITY]})
        )
        namespaces: list[dict[str, object]] = []
        for index, code in enumerate(blocks, start=1):
            namespace: dict[str, object] = {}
            try:
                exec(compile(code, f"{TUTORIAL_PATH.name}#example-{index}", "exec"), namespace)
            except Exception as err:  # pragma: no cover - surfaces failing doc block clearly
                raise AssertionError(f"Tutorial example #{index} failed: {err}") from err
            namespaces.append(namespace)

    activities = namespaces[0]["activities"]
    assert isinstance(activities, list) and len(activities) == 1
    assert activities[0].title == "Typed Advocu Client"
    assert activities[0].primary_metric == ("readers", 1200)

    summary = namespaces[1]["summary"]
    assert summary.total == 1
    assert summary.metrics["readers"] == 1200

    prepared = namespaces[2]["prepared"]
    assert prepared.payload["contentType"] == "Articles"
    assert prepared.payload["tags"] == ["Cloud - BigQuery "]

    assert namespaces[3]["count"] == 1
