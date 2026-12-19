"""CLI helper for generating MCP client configuration snippets."""

import json
import shlex
import shutil
import sys
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Optional

import typer
from rich.syntax import Syntax

from advocu.cli.output import FormatOption
from advocu.cli.output import console
from advocu.cli.output import emit
from advocu.cli.state import state
from advocu.transport import DEFAULT_COMMUNITY

CLIENTS = ("claude-desktop", "claude-code", "cursor", "vscode", "antigravity")

CLIENT_PATHS: dict[str, str] = {
    "claude-desktop": (
        "macOS: ~/Library/Application Support/Claude/claude_desktop_config.json | "
        "Linux: ~/.config/Claude/claude_desktop_config.json | "
        "Windows: %APPDATA%\\Claude\\claude_desktop_config.json"
    ),
    "claude-code": "Run the command in your terminal (registers in Claude Code).",
    "cursor": "~/.cursor/mcp.json (or project .cursor/mcp.json)",
    "vscode": ".vscode/mcp.json",
    "antigravity": "~/.gemini/config/mcp_config.json (or Additional Options -> MCP Servers -> View raw config)",
}


def detect_mcp_command() -> str:
    """Return the best path to the ``advocu-mcp`` executable."""
    sibling = Path(sys.executable).parent / "advocu-mcp"
    if sibling.is_file():
        return str(sibling)
    found = shutil.which("advocu-mcp")
    return found or "advocu-mcp"


def build_mcp_snippet(
    client_name: str,
    *,
    command: str,
    community: str = DEFAULT_COMMUNITY,
    include_env: bool = False,
) -> dict[str, Any]:
    """Return a structured config payload for ``client_name``."""
    if client_name not in CLIENTS:
        raise ValueError(f"Unknown client {client_name!r}. Choose one of: {', '.join(CLIENTS)}")

    env: dict[str, str] = {}
    if include_env:
        env["ADVOCU_TOKEN"] = "YOUR_ADVOCU_TOKEN"
    if community != DEFAULT_COMMUNITY:
        env["ADVOCU_COMMUNITY"] = community

    if client_name == "claude-code":
        parts = ["claude", "mcp", "add", "advocu"]
        for key, value in env.items():
            parts.extend(["-e", f"{key}={shlex.quote(value)}"])
        parts.extend(["--", shlex.quote(command)])
        return {
            "client": client_name,
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
        }

    if client_name == "vscode":
        server_entry: dict[str, Any] = {"type": "stdio", "command": command}
        if env:
            server_entry["env"] = env
        config_obj: dict[str, Any] = {"servers": {"advocu": server_entry}}
    else:
        server_entry = {"command": command}
        if env:
            server_entry["env"] = env
        config_obj = {"mcpServers": {"advocu": server_entry}}

    return {
        "client": client_name,
        "location": CLIENT_PATHS[client_name],
        "config": config_obj,
    }


def mcp_config(
    client_name: Annotated[
        str,
        typer.Option(
            "--client",
            "-C",
            help=f"Target MCP client: {', '.join(CLIENTS)}.",
        ),
    ] = "claude-desktop",
    command: Annotated[
        Optional[str],
        typer.Option("--command", help="Path to advocu-mcp executable (auto-detected by default)."),
    ] = None,
    include_env: Annotated[
        bool,
        typer.Option(
            "--include-env",
            help="Include an ADVOCU_TOKEN placeholder in env (not needed if you ran `advocu auth login`).",
        ),
    ] = False,
    fmt: FormatOption = None,
) -> None:
    """Print ready-to-paste MCP server configuration for your AI client.

    Never prints your saved API token: by default advocu-mcp reads credentials
    from `advocu auth login` (~/.config/advocu/config.ini).
    """
    resolved_cmd = command or detect_mcp_command()
    community = state.resolve_community()[0]
    try:
        snippet = build_mcp_snippet(
            client_name,
            command=resolved_cmd,
            community=community,
            include_env=include_env,
        )
    except ValueError as err:
        raise typer.BadParameter(str(err)) from None

    def table(data: dict[str, Any]):
        console.print(f"[bold]Client:[/bold] {data['client']}")
        console.print(f"[dim]Config location:[/dim] {data['location']}")
        if "command" in data:
            yield Syntax(data["command"], "bash", theme="ansi_dark", background_color="default")
        else:
            text = json.dumps(data["config"], indent=2)
            yield Syntax(text, "json", theme="ansi_dark", background_color="default")
        if not include_env:
            console.print("[dim]Auth: uses `advocu auth login` profile (or pass --include-env for ADVOCU_TOKEN).[/dim]")

    emit(snippet, fmt, table)


def build_mcp_app() -> typer.Typer:
    """Return a new ``mcp`` command group."""
    app = typer.Typer(help="Generate MCP client configuration snippets for advocu-mcp.", no_args_is_help=True)
    app.command("config")(mcp_config)
    return app
