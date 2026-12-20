"""CLI helper for generating MCP client configuration snippets."""

import json
import shlex
import shutil
import sys
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Optional
from urllib.parse import urlsplit

import typer
from rich.syntax import Syntax

from advocu.cli.output import FormatOption
from advocu.cli.output import console
from advocu.cli.output import emit
from advocu.cli.state import state
from advocu.models import format_did_you_mean
from advocu.transport import DEFAULT_COMMUNITY

CLIENTS = ("claude-desktop", "claude-code", "codex", "cursor", "gemini", "vscode", "antigravity")

UVX_PACKAGE_SPEC = "advocu[mcp] @ git+https://github.com/lukwam/advocu.git"
UVX_ARGS: list[str] = ["--from", UVX_PACKAGE_SPEC, "advocu-mcp"]

CLIENT_PATHS: dict[str, str] = {
    "claude-desktop": (
        "macOS: ~/Library/Application Support/Claude/claude_desktop_config.json | "
        "Linux: ~/.config/Claude/claude_desktop_config.json | "
        "Windows: %APPDATA%\\Claude\\claude_desktop_config.json"
    ),
    "claude-code": "Run the command in your terminal (registers in Claude Code).",
    "codex": "~/.codex/config.toml (or project .codex/config.toml, or run the `codex mcp add` command)",
    "cursor": "~/.cursor/mcp.json (or project .cursor/mcp.json)",
    "gemini": "~/.gemini/settings.json (or project .gemini/settings.json, or run the `gemini mcp add` command)",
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


def _validate_http_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid Streamable HTTP URL {url!r}: expected http:// or https:// with a host")
    return cleaned


def _toml_str(value: str) -> str:
    """Format a Python string as a valid double-quoted TOML basic string."""
    return json.dumps(value)


def _render_codex_toml(entry: dict[str, Any]) -> str:
    """Render a `[mcp_servers.advocu]` TOML snippet for OpenAI Codex CLI."""
    lines = ["[mcp_servers.advocu]"]
    if "url" in entry:
        lines.append(f"url = {_toml_str(entry['url'])}")
        if "bearer_token_env_var" in entry:
            lines.append(f"bearer_token_env_var = {_toml_str(entry['bearer_token_env_var'])}")
        if "http_headers" in entry:
            pairs = ", ".join(f"{_toml_str(k)} = {_toml_str(v)}" for k, v in entry["http_headers"].items())
            lines.append(f"http_headers = {{ {pairs} }}")
    else:
        lines.append(f"command = {_toml_str(entry['command'])}")
        if entry.get("args"):
            items = ", ".join(_toml_str(arg) for arg in entry["args"])
            lines.append(f"args = [{items}]")
        if entry.get("env"):
            lines.append("")
            lines.append("[mcp_servers.advocu.env]")
            for key, value in entry["env"].items():
                lines.append(f"{key} = {_toml_str(value)}")
    return "\n".join(lines)


def build_mcp_snippet(
    client_name: str,
    *,
    command: str | None = None,
    url: str | None = None,
    uvx: bool = False,
    community: str = DEFAULT_COMMUNITY,
    include_env: bool = False,
) -> dict[str, Any]:
    """Return a structured config payload for ``client_name`` (stdio or Streamable HTTP)."""
    if client_name not in CLIENTS:
        hint = format_did_you_mean(client_name, CLIENTS)
        raise ValueError(f"Unknown client {client_name!r}.{hint} Choose one of: {', '.join(CLIENTS)}")

    if url is not None and (uvx or command is not None):
        raise ValueError("--url cannot be combined with --command or --uvx")
    if uvx and command is not None:
        raise ValueError("--uvx cannot be combined with --command")

    if url is not None:
        return _build_http_snippet(
            client_name, url=_validate_http_url(url), community=community, include_env=include_env
        )

    cmd_bin = "uvx" if uvx else (command or detect_mcp_command())
    cmd_args = list(UVX_ARGS) if uvx else []
    return _build_stdio_snippet(
        client_name,
        cmd_bin=cmd_bin,
        cmd_args=cmd_args,
        community=community,
        include_env=include_env,
    )


def _build_stdio_snippet(
    client_name: str,
    *,
    cmd_bin: str,
    cmd_args: list[str],
    community: str,
    include_env: bool,
) -> dict[str, Any]:
    env: dict[str, str] = {}
    if include_env:
        env["ADVOCU_TOKEN"] = "YOUR_ADVOCU_TOKEN"
    if community != DEFAULT_COMMUNITY:
        env["ADVOCU_COMMUNITY"] = community

    quoted_cmd = [shlex.quote(cmd_bin), *(shlex.quote(arg) for arg in cmd_args)]

    if client_name == "claude-code":
        parts = ["claude", "mcp", "add", "advocu"]
        for key, value in env.items():
            parts.extend(["-e", f"{key}={shlex.quote(value)}"])
        parts.extend(["--", *quoted_cmd])
        return {
            "client": client_name,
            "transport": "stdio",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
        }

    if client_name == "codex":
        parts = ["codex", "mcp", "add", "advocu"]
        for key, value in env.items():
            parts.extend(["--env", f"{key}={shlex.quote(value)}"])
        parts.extend(["--", *quoted_cmd])
        entry: dict[str, Any] = {"command": cmd_bin}
        if cmd_args:
            entry["args"] = cmd_args
        if env:
            entry["env"] = env
        return {
            "client": client_name,
            "transport": "stdio",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
            "toml": _render_codex_toml(entry),
            "config": {"mcp_servers": {"advocu": entry}},
        }

    if client_name == "gemini":
        parts = ["gemini", "mcp", "add", "advocu"]
        for key, value in env.items():
            parts.extend(["-e", f"{key}={shlex.quote(value)}"])
        if cmd_args:
            parts.append("--")
        parts.extend(quoted_cmd)
        server_entry: dict[str, Any] = {"command": cmd_bin}
        if cmd_args:
            server_entry["args"] = cmd_args
        if env:
            server_entry["env"] = env
        return {
            "client": client_name,
            "transport": "stdio",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
            "config": {"mcpServers": {"advocu": server_entry}},
        }

    if client_name == "vscode":
        server_entry = {"type": "stdio", "command": cmd_bin}
        if cmd_args:
            server_entry["args"] = cmd_args
        if env:
            server_entry["env"] = env
        config_obj: dict[str, Any] = {"servers": {"advocu": server_entry}}
    else:
        server_entry = {"command": cmd_bin}
        if cmd_args:
            server_entry["args"] = cmd_args
        if env:
            server_entry["env"] = env
        config_obj = {"mcpServers": {"advocu": server_entry}}

    return {
        "client": client_name,
        "transport": "stdio",
        "location": CLIENT_PATHS[client_name],
        "config": config_obj,
    }


def _build_http_snippet(
    client_name: str,
    *,
    url: str,
    community: str,
    include_env: bool,
) -> dict[str, Any]:
    headers: dict[str, str] = {}
    if include_env:
        headers["Authorization"] = "Bearer YOUR_ADVOCU_TOKEN"
    if community != DEFAULT_COMMUNITY:
        headers["X-Advocu-Community"] = community

    if client_name == "claude-code":
        parts = ["claude", "mcp", "add", "--transport", "http", "advocu", shlex.quote(url)]
        for key, value in headers.items():
            parts.extend(["-H", shlex.quote(f"{key}: {value}")])
        return {
            "client": client_name,
            "transport": "http",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
        }

    if client_name == "codex":
        parts = ["codex", "mcp", "add", "advocu", "--url", shlex.quote(url)]
        entry: dict[str, Any] = {"url": url}
        if include_env:
            parts.extend(["--bearer-token-env-var", "ADVOCU_TOKEN"])
            entry["bearer_token_env_var"] = "ADVOCU_TOKEN"
        if community != DEFAULT_COMMUNITY:
            entry["http_headers"] = {"X-Advocu-Community": community}
        return {
            "client": client_name,
            "transport": "http",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
            "toml": _render_codex_toml(entry),
            "config": {"mcp_servers": {"advocu": entry}},
        }

    if client_name == "gemini":
        parts = ["gemini", "mcp", "add", "--transport", "http", "advocu", shlex.quote(url)]
        for key, value in headers.items():
            parts.extend(["-H", shlex.quote(f"{key}: {value}")])
        server_entry: dict[str, Any] = {"httpUrl": url}
        if headers:
            server_entry["headers"] = headers
        return {
            "client": client_name,
            "transport": "http",
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
            "config": {"mcpServers": {"advocu": server_entry}},
        }

    if client_name == "vscode":
        server_entry = {"type": "http", "url": url}
        if headers:
            server_entry["headers"] = headers
        return {
            "client": client_name,
            "transport": "http",
            "location": CLIENT_PATHS[client_name],
            "config": {"servers": {"advocu": server_entry}},
        }

    if client_name == "claude-desktop":
        bridge_args = ["-y", "mcp-remote", url]
        for key, value in headers.items():
            bridge_args.extend(["--header", f"{key}: {value}"])
        return {
            "client": client_name,
            "transport": "http",
            "location": CLIENT_PATHS[client_name],
            "config": {"mcpServers": {"advocu": {"command": "npx", "args": bridge_args}}},
            "note": (
                "Claude Desktop's config file spawns local commands; this bridges to Streamable HTTP via "
                "`mcp-remote` (or add the remote URL directly in Claude Desktop under Settings -> Connectors)."
            ),
        }

    # cursor and antigravity both use mcpServers.advocu.url (+ optional headers) for Streamable HTTP.
    server_entry = {"url": url}
    if headers:
        server_entry["headers"] = headers
    result: dict[str, Any] = {
        "client": client_name,
        "transport": "http",
        "location": CLIENT_PATHS[client_name],
        "config": {"mcpServers": {"advocu": server_entry}},
    }
    if client_name == "antigravity":
        result["note"] = "Antigravity supports Streamable HTTP (not legacy HTTP+SSE); point `url` at the /mcp endpoint."
    return result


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
    uvx: Annotated[
        bool,
        typer.Option(
            "--uvx",
            help="Generate a zero-install `uvx` stdio command instead of using a local advocu-mcp binary path.",
        ),
    ] = False,
    url: Annotated[
        Optional[str],
        typer.Option(
            "--url",
            help="Generate a remote Streamable HTTP client config pointing at this MCP endpoint URL (e.g. https://.../mcp).",
        ),
    ] = None,
    include_env: Annotated[
        bool,
        typer.Option(
            "--include-env",
            help="Include an ADVOCU_TOKEN placeholder (env var for stdio, or Bearer header / env var for --url).",
        ),
    ] = False,
    fmt: FormatOption = None,
) -> None:
    """Print ready-to-paste MCP server configuration for your AI client.

    Never prints your saved API token: by default local stdio setups read
    credentials from `advocu auth login` (~/.config/advocu/config.ini).
    """
    community = state.resolve_community()[0]
    try:
        snippet = build_mcp_snippet(
            client_name,
            command=command,
            url=url,
            uvx=uvx,
            community=community,
            include_env=include_env,
        )
    except ValueError as err:
        raise typer.BadParameter(str(err)) from None

    def table(data: dict[str, Any]):
        console.print(f"[bold]Client:[/bold] {data['client']} ({data['transport']})")
        console.print(f"[dim]Config location:[/dim] {data['location']}")
        if "command" in data:
            yield Syntax(data["command"], "bash", theme="ansi_dark", background_color="default")
        if "toml" in data:
            yield Syntax(data["toml"], "toml", theme="ansi_dark", background_color="default")
        elif "config" in data:
            text = json.dumps(data["config"], indent=2)
            yield Syntax(text, "json", theme="ansi_dark", background_color="default")
        if "note" in data:
            console.print(f"[dim]Note:[/dim] {data['note']}")
        if not include_env:
            if data["transport"] == "http":
                console.print("[dim]Auth: pass --include-env to include a Bearer token placeholder.[/dim]")
            else:
                console.print(
                    "[dim]Auth: uses `advocu auth login` profile (or pass --include-env for ADVOCU_TOKEN).[/dim]"
                )

    emit(snippet, fmt, table)


def build_mcp_app() -> typer.Typer:
    """Return a new ``mcp`` command group."""
    app = typer.Typer(help="Generate MCP client configuration snippets for advocu-mcp.", no_args_is_help=True)
    app.command("config")(mcp_config)
    return app
