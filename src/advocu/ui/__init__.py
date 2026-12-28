"""Bundled single-file HTML assets for Advocu MCP Apps."""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path

DRAFT_EDITOR_URI = "ui://advocu/draft-editor.html"
DASHBOARD_URI = "ui://advocu/dashboard.html"
BATCH_TRIAGE_URI = "ui://advocu/batch-triage.html"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def _load_ui_html(filename: str, env_override: str) -> str:
    override = os.environ.get(env_override, "").strip()
    if override:
        return Path(override).read_text(encoding="utf-8")
    return resources.files("advocu.ui").joinpath(filename).read_text(encoding="utf-8")


def load_draft_editor_html() -> str:
    """Return the bundled single-file HTML for the draft and update review MCP App.

    Honors ``ADVOCU_MCP_DRAFT_EDITOR_HTML`` when set for local UI iteration.
    """
    return _load_ui_html("draft-editor.html", "ADVOCU_MCP_DRAFT_EDITOR_HTML")


def load_dashboard_html() -> str:
    """Return the bundled single-file HTML for the activity stats and history explorer MCP App.

    Honors ``ADVOCU_MCP_DASHBOARD_HTML`` when set for local UI iteration.
    """
    return _load_ui_html("dashboard.html", "ADVOCU_MCP_DASHBOARD_HTML")


def load_batch_triage_html() -> str:
    """Return the bundled single-file HTML for the batch draft triage queue MCP App.

    Honors ``ADVOCU_MCP_BATCH_TRIAGE_HTML`` when set for local UI iteration.
    """
    return _load_ui_html("batch-triage.html", "ADVOCU_MCP_BATCH_TRIAGE_HTML")
