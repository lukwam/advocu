"""advocu: the Advocu Personal API on the command line.

Requires the ``cli`` extra::

    pip install "advocu[cli] @ git+https://github.com/lukwam/advocu.git"

To build your own command line on top of advocu, use the public API in
``advocu.cli.extension``: ``create_app()``, ``run()``, ``emit()``,
``FormatOption`` and ``get_client()``. ``create_app`` and ``run`` can also be
imported from here.
"""

from typing import Any

_EXTENSION_NAMES = {"create_app", "run"}


def _missing_extra(err: ImportError) -> SystemExit:
    return SystemExit(
        f"advocu needs the cli extra ({err.name} is missing). Install it with:\n"
        '    pip install "advocu[cli] @ git+https://github.com/lukwam/advocu.git"'
    )


def main() -> None:
    """Entry point for the advocu command."""
    try:
        from advocu.cli.app import main as run_advocu
    except ImportError as err:
        raise _missing_extra(err) from None
    run_advocu()


def __getattr__(name: str) -> Any:
    """Import create_app and run lazily so the base install doesn't need Typer."""
    if name in _EXTENSION_NAMES:
        from advocu.cli import extension

        return getattr(extension, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
