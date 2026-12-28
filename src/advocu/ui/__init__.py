"""Bundled single-file HTML assets for Advocu MCP Apps."""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path

DRAFT_EDITOR_URI = "ui://advocu/draft-editor.html"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def load_draft_editor_html() -> str:
    """Return the bundled single-file HTML for the draft and update review MCP App.

    Honors ``ADVOCU_MCP_DRAFT_EDITOR_HTML`` when set for local UI iteration.
    """
    override = os.environ.get("ADVOCU_MCP_DRAFT_EDITOR_HTML", "").strip()
    if override:
        return Path(override).read_text(encoding="utf-8")
    return resources.files("advocu.ui").joinpath("draft-editor.html").read_text(encoding="utf-8")
