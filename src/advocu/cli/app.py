"""advocu: the Advocu Personal API on the command line.

``create_app()`` builds the command line and ``run()`` runs it with advocu's
error handling, so other tools can build their own command line on top of
advocu's.
"""

import sys
from typing import Annotated
from typing import Any
from typing import Optional

import httpx
import pydantic
import typer
from rich.markup import escape

from advocu import AdvocuAuthenticationError
from advocu import AdvocuHTTPError
from advocu import AdvocuNotFoundError
from advocu import AdvocuParseError
from advocu import AdvocuRateLimitError
from advocu import AdvocuValidationError
from advocu import __version__
from advocu.cli import activities
from advocu.cli import drafts
from advocu.cli import mcp_cmd
from advocu.cli import output
from advocu.cli import settings
from advocu.cli.config import Config
from advocu.cli.state import COMMUNITY_ENV
from advocu.cli.state import PROFILE_ENV
from advocu.cli.state import TOKEN_ENV
from advocu.cli.state import state

DEFAULT_NAME = "advocu"
DEFAULT_HELP = """Manage your Advocu activities and drafts from the command line.

Authenticate once with [bold]{name} auth login[/bold] using your Personal API
token from Advocu (Settings -> Integrations -> Personal API), or set {env}.
"""


def create_app(
    name: str = DEFAULT_NAME,
    help: str | None = None,
    version: str | None = None,
    **typer_kwargs: Any,
) -> typer.Typer:
    """Return a new Typer app with every advocu command.

    Each call returns an independent app. ``name`` and ``help`` set the
    command name and its help, ``version`` is what ``--version`` prints
    (advocu's version by default), and other keyword arguments are passed to
    ``typer.Typer``.
    """
    settings_kwargs: dict[str, Any] = {
        "name": name,
        "no_args_is_help": True,
        "rich_markup_mode": "rich",
        "pretty_exceptions_enable": False,
        "context_settings": {"help_option_names": ["-h", "--help"]},
    }
    settings_kwargs.update(typer_kwargs)
    app = typer.Typer(**settings_kwargs)
    help_text = help or DEFAULT_HELP.format(name=name, env=TOKEN_ENV)
    version_text = f"{name} {version or __version__}"

    def version_callback(value: bool) -> None:
        if value:
            typer.echo(version_text)
            raise typer.Exit()

    @app.callback(help=help_text)
    def root(
        profile: Annotated[
            Optional[str],
            typer.Option("--profile", "-p", envvar=PROFILE_ENV, help="Profile to use for this command."),
        ] = None,
        token: Annotated[
            Optional[str],
            typer.Option(
                "--token",
                help=(
                    f"Advocu Personal API bearer token (avoid on shared machines as it appears in shell "
                    f"history and process lists; prefer `advocu auth login`, {TOKEN_ENV}, or `--from-file`)."
                ),
                show_default=False,
            ),
        ] = None,
        community: Annotated[
            Optional[str],
            typer.Option(
                "--community",
                "-c",
                envvar=COMMUNITY_ENV,
                help="Advocu community slug (default: gde).",
                show_default=False,
            ),
        ] = None,
        fmt: output.FormatOption = None,
        version: Annotated[
            bool,
            typer.Option("--version", callback=version_callback, is_eager=True, help="Show the version."),
        ] = False,
    ) -> None:
        state.config = Config()
        state.profile = profile
        state.token = token
        state.community = community
        output.default_format = fmt or state.config.get(state.active_profile, "format")

    app.add_typer(activities.build_activities_app(), name="activities")
    app.add_typer(drafts.build_drafts_app(), name="drafts")
    app.add_typer(drafts.build_tags_app(), name="tags")
    app.add_typer(drafts.build_enums_app(), name="enums")
    app.add_typer(mcp_cmd.build_mcp_app(), name="mcp")
    app.add_typer(settings.build_auth_app(), name="auth")
    app.add_typer(settings.build_config_app(), name="config")
    return app


def redact(text: str) -> str:
    """Remove any configured token from an error message."""
    token = state.resolve_token()[0]
    if token and len(token) >= 4:
        text = text.replace(token, "…")
    return text


def run(app: typer.Typer) -> None:
    """Run an app, turning Advocu errors into short messages and exit codes.

    Exits with 1 for Advocu/validation errors, 2 for usage errors and 130 for
    Ctrl-C.
    """
    name = app.info.name or DEFAULT_NAME
    try:
        app()
    except AdvocuAuthenticationError:
        output.err_console.print(
            "[red]Advocu rejected the request.[/red] Your Personal API token is missing or invalid. "
            f"Run [bold]{name} auth login[/bold] or set {TOKEN_ENV}."
        )
        sys.exit(1)
    except AdvocuRateLimitError as err:
        wait = f" Try again in {err.retry_after:g} seconds." if err.retry_after else " Try again later."
        output.err_console.print(f"[red]Advocu is rate limiting requests (30/min/IP).[/red]{wait}")
        sys.exit(1)
    except AdvocuNotFoundError as err:
        output.err_console.print(f"[red]Not found.[/red] {escape(redact(str(err)))}")
        sys.exit(1)
    except AdvocuValidationError as err:
        output.err_console.print(f"[red]Advocu rejected the payload:[/red] {escape(redact(str(err)))}")
        sys.exit(1)
    except AdvocuParseError as err:
        output.err_console.print(f"[red]Couldn't read the response:[/red] {escape(redact(str(err)))}")
        sys.exit(1)
    except pydantic.ValidationError as err:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
            for e in err.errors(include_url=False, include_input=False)
        )
        output.err_console.print(f"[red]Invalid input:[/red] {escape(redact(details))}")
        sys.exit(1)
    except (AdvocuHTTPError, httpx.HTTPError) as err:
        output.err_console.print(f"[red]Request failed:[/red] {escape(redact(str(err)))}")
        sys.exit(1)
    except ValueError as err:
        output.err_console.print(f"[red]Invalid input:[/red] {escape(redact(str(err)))}")
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as err:  # noqa: BLE001 - never print a traceback that may contain tokens
        output.err_console.print(
            f"[red]Error:[/red] {type(err).__name__}: {escape(redact(str(err)))}",
            highlight=False,
        )
        sys.exit(1)


app = create_app()


def main() -> None:
    """Run advocu."""
    run(app)


if __name__ == "__main__":
    main()
