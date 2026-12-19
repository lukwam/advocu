"""Public API for building command lines on top of advocu.

Requires the ``cli`` extra. Everything here is a stable, documented interface;
the other modules in ``advocu.cli`` are internal and may change.

Example::

    import typer
    from advocu.cli.extension import FormatOption, create_app, emit, get_client, run

    app = create_app(name="my-gde", help="My GDE tools.")

    @app.command("recent")
    def recent(fmt: FormatOption = None) -> None:
        with get_client() as client:
            items = client.activities(from_date="2026-01-01")
        emit([{"id": a.activityId, "title": a.title} for a in items], fmt)

    def main() -> None:
        run(app)
"""

from typing import Any

from advocu import AdvocuClient
from advocu.cli.app import create_app
from advocu.cli.app import run
from advocu.cli.output import FormatOption
from advocu.cli.output import TableRenderer
from advocu.cli.output import console
from advocu.cli.output import emit as _emit
from advocu.cli.output import err_console
from advocu.cli.output import key_value_table
from advocu.cli.state import state

__all__ = [
    "FormatOption",
    "TableRenderer",
    "active_profile",
    "console",
    "create_app",
    "emit",
    "err_console",
    "get_client",
    "get_setting",
    "key_value_table",
    "resolve_community",
    "resolve_token",
    "run",
]


def emit(data: Any, fmt: str | None = None, table: TableRenderer | None = None) -> None:
    """Print JSON-compatible data in the requested ``--format``."""
    _emit(data, fmt, table)


def get_client() -> AdvocuClient:
    """Return an ``AdvocuClient`` with the token and community advocu would use."""
    return state.client()


def resolve_token() -> tuple[str | None, str]:
    """Return the token advocu would use and where it came from."""
    return state.resolve_token()


def resolve_community() -> tuple[str, str]:
    """Return the community slug advocu would use and where it came from."""
    return state.resolve_community()


def active_profile() -> str:
    """Return the profile in use: ``--profile``, then ``ADVOCU_PROFILE``, then active."""
    return state.active_profile


def get_setting(key: str) -> str | None:
    """Return a setting from the active profile's config."""
    return state.config.get(state.active_profile, key)
