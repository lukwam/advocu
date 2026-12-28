"""CLI commands for running the MCP server, configuring clients, registering OAuth clients, and hashing log emails."""

import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Optional
from urllib.parse import urlparse

import httpx
import typer
from rich.syntax import Syntax

from advocu.cli.output import FormatOption
from advocu.cli.output import console
from advocu.cli.output import emit
from advocu.cli.state import state
from advocu.models import format_did_you_mean
from advocu.transport import DEFAULT_COMMUNITY

CLIENTS = ("claude-desktop", "claude-code", "codex", "cursor", "vscode", "antigravity")
AUTH_METHODS = ("client_secret_post", "client_secret_basic", "none")

UVX_PACKAGE_SPEC = "advocu[mcp]"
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
    "vscode": ".vscode/mcp.json",
    "antigravity": (
        "~/.gemini/config/mcp_config.json (Antigravity app and `agy` CLI; "
        "or Additional Options -> MCP Servers -> View raw config)"
    ),
}


def detect_mcp_command() -> str:
    """Return the best path to the ``advocu-mcp`` executable."""
    sibling = Path(sys.executable).parent / "advocu-mcp"
    if sibling.is_file():
        return str(sibling)
    found = shutil.which("advocu-mcp")
    return found or "advocu-mcp"


def _toml_str(value: str) -> str:
    """Format a Python string as a valid double-quoted TOML basic string."""
    return json.dumps(value)


def _render_codex_toml(entry: dict[str, Any]) -> str:
    """Render a `[mcp_servers.advocu]` TOML snippet for OpenAI Codex CLI."""
    lines = ["[mcp_servers.advocu]", f"command = {_toml_str(entry['command'])}"]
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
    uvx: bool = False,
    community: str = DEFAULT_COMMUNITY,
    include_env: bool = False,
) -> dict[str, Any]:
    """Return a structured local stdio config payload for ``client_name``."""
    if client_name not in CLIENTS:
        hint = format_did_you_mean(client_name, CLIENTS)
        raise ValueError(f"Unknown client {client_name!r}.{hint} Choose one of: {', '.join(CLIENTS)}")

    if uvx and command is not None:
        raise ValueError("--uvx cannot be combined with --command")

    cmd_bin = "uvx" if uvx else (command or detect_mcp_command())
    cmd_args = list(UVX_ARGS) if uvx else []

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
            "location": CLIENT_PATHS[client_name],
            "command": " ".join(parts),
            "toml": _render_codex_toml(entry),
            "config": {"mcp_servers": {"advocu": entry}},
        }

    if client_name == "vscode":
        server_entry: dict[str, Any] = {"type": "stdio", "command": cmd_bin}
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
    uvx: Annotated[
        bool,
        typer.Option(
            "--uvx",
            help="Generate a zero-install `uvx` stdio command instead of using a local advocu-mcp binary path.",
        ),
    ] = False,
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
    community = state.resolve_community()[0]
    try:
        snippet = build_mcp_snippet(
            client_name,
            command=command,
            uvx=uvx,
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
        if "toml" in data:
            yield Syntax(data["toml"], "toml", theme="ansi_dark", background_color="default")
        elif "config" in data:
            text = json.dumps(data["config"], indent=2)
            yield Syntax(text, "json", theme="ansi_dark", background_color="default")
        if not include_env:
            console.print("[dim]Auth: uses `advocu auth login` profile (or pass --include-env for ADVOCU_TOKEN).[/dim]")

    emit(snippet, fmt, table)


def _normalize_server_base_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    if cleaned.endswith("/mcp"):
        cleaned = cleaned[: -len("/mcp")]
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid server URL {raw_url!r}: expected an https:// URL (or http://localhost)")
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(f"Server URL must use https:// (got {raw_url!r}); http:// is only allowed on loopback")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"Server URL must not contain query parameters, fragments, or credentials: {raw_url!r}")
    return cleaned


def register_oauth_client(
    server_url: str,
    redirect_uris: list[str],
    *,
    client_name: str = "advocu-manual-client",
    auth_method: str = "client_secret_post",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Call ``POST /register`` on a hosted ``advocu-mcp`` server and return client credentials."""
    if auth_method not in AUTH_METHODS:
        hint = format_did_you_mean(auth_method, AUTH_METHODS)
        raise ValueError(f"Unknown auth method {auth_method!r}.{hint} Choose one of: {', '.join(AUTH_METHODS)}")
    clean_uris = [u.strip() for u in redirect_uris if u.strip()]
    if not clean_uris:
        raise ValueError("At least one --redirect-uri is required")

    base_url = _normalize_server_base_url(server_url)
    registration_url = f"{base_url}/register"
    body: dict[str, Any] = {
        "client_name": client_name.strip() or "advocu-manual-client",
        "redirect_uris": clean_uris,
        "token_endpoint_auth_method": auth_method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    try:
        resp = httpx.post(registration_url, json=body, timeout=timeout)
    except httpx.HTTPError as err:
        raise ValueError(f"Failed to reach {registration_url}: {err}") from None

    if resp.status_code >= 400:
        detail = resp.text.strip()
        try:
            err_json = resp.json()
            if isinstance(err_json, dict) and err_json.get("error"):
                desc = err_json.get("error_description")
                detail = f"{err_json['error']}: {desc}" if desc else str(err_json["error"])
        except ValueError:
            pass
        raise ValueError(f"Registration failed (HTTP {resp.status_code}): {detail}")

    try:
        payload = resp.json()
    except ValueError:
        raise ValueError(f"Unexpected non-JSON response from {registration_url}") from None

    return {
        "registration_endpoint": registration_url,
        "client_name": payload.get("client_name"),
        "client_id": payload.get("client_id"),
        "client_secret": payload.get("client_secret"),
        "token_endpoint_auth_method": payload.get("token_endpoint_auth_method"),
        "redirect_uris": payload.get("redirect_uris", []),
    }


def mcp_register_client(
    url: Annotated[
        str,
        typer.Option(
            "--url",
            "-u",
            help="Hosted advocu-mcp server URL (base URL or /mcp connector URL).",
        ),
    ],
    redirect_uri: Annotated[
        list[str],
        typer.Option(
            "--redirect-uri",
            "-r",
            help="Callback URL to register (repeat for multiple URIs). Must be allowed by the server.",
        ),
    ],
    client_name: Annotated[
        str,
        typer.Option(
            "--client-name",
            "-n",
            help="Display name shown on the server's consent screen.",
        ),
    ] = "advocu-manual-client",
    auth_method: Annotated[
        str,
        typer.Option(
            "--auth-method",
            help=f"Token endpoint auth method: {', '.join(AUTH_METHODS)}.",
        ),
    ] = "client_secret_post",
    fmt: FormatOption = None,
) -> None:
    """Register a manual OAuth client against a hosted advocu-mcp server and print its ID and secret.

    Useful as a fallback for MCP clients that ask for pasted OAuth Client ID / Client Secret
    credentials instead of completing automatic dynamic client registration.
    """
    try:
        registered = register_oauth_client(
            url,
            redirect_uri,
            client_name=client_name,
            auth_method=auth_method,
        )
    except ValueError as err:
        raise typer.BadParameter(str(err)) from None

    def table(data: dict[str, Any]):
        console.print(f"[bold]Registration endpoint:[/bold] {data['registration_endpoint']}")
        console.print(f"[bold]Client name:[/bold] {data.get('client_name') or ''}")
        console.print(f"[bold]Auth method:[/bold] {data.get('token_endpoint_auth_method') or ''}")
        console.print(f"[bold]Redirect URIs:[/bold] {', '.join(data.get('redirect_uris') or [])}")
        console.print(f"[bold]Client ID:[/bold] {data.get('client_id') or ''}")
        if data.get("client_secret"):
            console.print(f"[bold]Client Secret:[/bold] {data['client_secret']}")
            console.print(
                "[dim]Treat client_secret like a password; paste it only into your MCP client's OAuth settings.[/dim]"
            )
        return []

    emit(registered, fmt, table)


def mcp_email_id(
    email: Annotated[
        str,
        typer.Argument(help="Email address to hash using ADVOCU_MCP_SIGNING_KEY (or primary ADVOCU_MCP_SIGNING_KEYS)."),
    ],
) -> None:
    """Print the 12-character ``email_hash`` logged by hosted ``advocu-mcp`` for an email address."""
    cleaned = email.strip()
    if not cleaned:
        raise typer.BadParameter("Email address must not be empty.")
    raw_key = os.environ.get("ADVOCU_MCP_SIGNING_KEY", "").strip()
    raw_keys = os.environ.get("ADVOCU_MCP_SIGNING_KEYS", "").strip()
    if raw_key and raw_keys:
        typer.echo(
            "Error: set either ADVOCU_MCP_SIGNING_KEY or ADVOCU_MCP_SIGNING_KEYS, not both.",
            err=True,
        )
        raise typer.Exit(code=1)
    if raw_keys:
        keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
        signing_key = keys[0] if keys else ""
    else:
        signing_key = raw_key
    if not signing_key:
        typer.echo(
            "Error: ADVOCU_MCP_SIGNING_KEY (or ADVOCU_MCP_SIGNING_KEYS) must be set to compute the email hash.",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        from advocu.mcp_auth import email_log_id
    except ImportError as err:
        typer.echo(f"Error: {err}", err=True)
        raise typer.Exit(code=1) from None
    try:
        digest = email_log_id(cleaned, signing_key)
    except ValueError as err:
        typer.echo(f"Error: {err}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(digest)


def mcp_serve() -> None:
    """Start the advocu MCP server, the same as advocu-mcp (stdio by default)."""
    from advocu import mcp_cli

    # Pass [] so argparse ignores Typer's `mcp serve` arguments in sys.argv.
    mcp_cli.main([])


def build_mcp_app() -> typer.Typer:
    """Return a new ``mcp`` command group."""
    app = typer.Typer(
        help="Run the MCP server, configure clients, register manual OAuth clients, and inspect auth log hashes.",
        no_args_is_help=True,
    )
    app.command("serve")(mcp_serve)
    app.command("config")(mcp_config)
    app.command("register-client")(mcp_register_client)
    app.command("email-id")(mcp_email_id)
    return app
