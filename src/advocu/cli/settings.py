"""advocu auth and config commands."""

from pathlib import Path
from typing import Annotated
from typing import Optional

import typer
from rich.table import Table

from advocu import AdvocuAuthenticationError
from advocu import AdvocuClient
from advocu.cli.config import KEYS
from advocu.cli.output import FormatOption
from advocu.cli.output import console
from advocu.cli.output import emit
from advocu.cli.output import key_value_table
from advocu.cli.state import TOKEN_ENV
from advocu.cli.state import state
from advocu.client import validate_community


def mask_token(value: str) -> str:
    """Hide a token value completely when displaying settings."""
    return "…" if value else ""


def login(
    token_file: Annotated[
        Optional[Path],
        typer.Option(
            "--from-file",
            help="Read the Personal API token from a file.",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    community: Annotated[
        Optional[str],
        typer.Option(
            "--community",
            "-c",
            help="Community slug to save with this profile (default: gde).",
            show_default=False,
        ),
    ] = None,
    verify: Annotated[bool, typer.Option(help="Check the token with Advocu before saving.")] = True,
) -> None:
    """Save your Advocu Personal API token to the active profile.

    Generate your token in Advocu under Settings -> Integrations -> Personal API
    and paste it when prompted, or pass --from-file.
    """
    if token_file:
        token = token_file.read_text().strip()
    else:
        token = typer.prompt("Advocu Personal API token", hide_input=True).strip()
    if not token:
        raise typer.BadParameter("Token cannot be empty.")

    resolved_community = validate_community(community) if community else state.resolve_community()[0]
    if verify:
        try:
            with AdvocuClient(token=token, community=resolved_community) as client:
                client.verify_token()
        except AdvocuAuthenticationError:
            console.print("[red]Advocu rejected this token.[/red] Nothing was saved.")
            raise typer.Exit(1) from None
        console.print(f"Verified token against Advocu community [bold]{resolved_community}[/bold].")

    profile = state.active_profile
    state.config.set(profile, "token", token)
    if community:
        state.config.set(profile, "community", resolved_community)
    console.print(f"Saved token to profile [bold]{profile}[/bold] in {state.config.path}")


def status(fmt: FormatOption = None) -> None:
    """Show which token and community are in use and whether Advocu accepts the token."""
    token, source = state.resolve_token()
    community, community_source = state.resolve_community()
    data: dict[str, object] = {
        "profile": state.active_profile,
        "community": community,
        "community_source": community_source,
        "token_source": source,
        "authenticated": False,
    }
    if token:
        try:
            with state.client() as client:
                client.verify_token()
            data["authenticated"] = True
        except AdvocuAuthenticationError:
            data["error"] = "Advocu rejected the token; it may have been regenerated or revoked"
    else:
        data["error"] = f"no token configured; run `advocu auth login` or set {TOKEN_ENV}"

    def table(d: dict[str, object]):
        title = "[green]authenticated[/green]" if d["authenticated"] else "[red]not authenticated[/red]"
        yield key_value_table({k: v for k, v in d.items() if k != "authenticated"}, title=title)

    emit(data, fmt, table)
    if not data["authenticated"]:
        raise typer.Exit(1)


def logout() -> None:
    """Remove the saved token from the active profile."""
    profile = state.active_profile
    if state.config.unset(profile, "token"):
        console.print(f"Removed token from profile [bold]{profile}[/bold].")
    else:
        console.print(f"Profile [bold]{profile}[/bold] has no saved token.")


def check_key(key: str) -> str:
    if key not in KEYS:
        raise typer.BadParameter(f"Unknown setting {key!r}. Settings: {', '.join(KEYS)}.")
    return key


def config_list(fmt: FormatOption = None) -> None:
    """Show the settings in the active profile."""
    profile = state.active_profile
    data = {"profile": profile, **state.config.items(profile)}
    if "token" in data:
        data["token"] = mask_token(data["token"])
    emit(data, fmt, lambda d: [key_value_table(d)])


def config_get(key: Annotated[str, typer.Argument(help=", ".join(KEYS))]) -> None:
    """Print one setting from the active profile."""
    value = state.config.get(state.active_profile, check_key(key))
    if value is None:
        raise typer.Exit(1)
    typer.echo(value)


def config_set(
    key: Annotated[str, typer.Argument(help=", ".join(KEYS))],
    value: Annotated[Optional[str], typer.Argument(help="Prompted for (hidden for token) if omitted.")] = None,
) -> None:
    """Save a setting to the active profile."""
    check_key(key)
    if value is None:
        value = typer.prompt(key, hide_input=key == "token")
    if key == "community":
        value = validate_community(value)
    state.config.set(state.active_profile, key, value)
    console.print(f"Set [cyan]{key}[/cyan] in profile [bold]{state.active_profile}[/bold].")


def config_unset(key: Annotated[str, typer.Argument(help=", ".join(KEYS))]) -> None:
    """Remove a setting from the active profile."""
    if not state.config.unset(state.active_profile, check_key(key)):
        console.print(f"[cyan]{key}[/cyan] isn't set in profile [bold]{state.active_profile}[/bold].")


def config_path() -> None:
    """Print the path of the config file."""
    typer.echo(state.config.path)


def profiles_list(fmt: FormatOption = None) -> None:
    """List profiles and show which one is active."""
    active = state.active_profile
    names = sorted(set(state.config.profiles()) | {active})
    data = [
        {
            "name": name,
            "active": name == active,
            "token": bool(state.config.get(name, "token")),
            "community": state.config.get(name, "community") or "gde",
        }
        for name in names
    ]

    def table(rows: list[dict[str, object]]):
        t = Table(header_style="bold")
        t.add_column("")
        t.add_column("Profile")
        t.add_column("Community")
        t.add_column("Token")
        for row in rows:
            t.add_row(
                "*" if row["active"] else "",
                str(row["name"]),
                str(row["community"]),
                "yes" if row["token"] else "",
            )
        yield t

    emit(data, fmt, table)


def profiles_activate(name: str) -> None:
    """Make a profile the default for future commands."""
    state.config.activate(name)
    console.print(f"Activated profile [bold]{name}[/bold].")


def profiles_delete(name: str) -> None:
    """Delete a profile and its settings."""
    if not state.config.delete_profile(name):
        console.print(f"No profile named [bold]{name}[/bold].")
        raise typer.Exit(1)
    console.print(f"Deleted profile [bold]{name}[/bold].")


def build_auth_app() -> typer.Typer:
    """Return a new ``auth`` command group."""
    app = typer.Typer(
        help=f"Log in with your Advocu Personal API token (or set {TOKEN_ENV}) and check it.",
        no_args_is_help=True,
    )
    app.command("login")(login)
    app.command("status")(status)
    app.command("logout")(logout)
    return app


def build_config_app() -> typer.Typer:
    """Return a new ``config`` command group, with its ``profiles`` subgroup."""
    app = typer.Typer(help="View and change settings.", no_args_is_help=True)
    app.command("list")(config_list)
    app.command("get")(config_get)
    app.command("set")(config_set)
    app.command("unset")(config_unset)
    app.command("path")(config_path)
    profiles = typer.Typer(help="Manage named profiles, such as one per Advocu community.", no_args_is_help=True)
    profiles.command("list")(profiles_list)
    profiles.command("activate")(profiles_activate)
    profiles.command("delete")(profiles_delete)
    app.add_typer(profiles, name="profiles")
    return app
