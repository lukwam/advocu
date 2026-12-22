"""Entry point for advocu-mcp, with a clear message when the mcp extra is missing."""

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> None:
    """Run the advocu MCP server (stdio by default, or Streamable HTTP)."""
    try:
        from advocu.mcp_server import main as run
    except ImportError as err:
        raise SystemExit(
            f"advocu-mcp needs the mcp extra ({err.name or 'mcp'} is missing). Install it with:\n"
            '    pip install "advocu[mcp]"'
        ) from None
    run(argv)
