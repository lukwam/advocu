"""Check that the package, or an extra, works when installed alone.

Run in CI after ``pip install .`` (core) or ``pip install ".[EXTRA]"``::

    python scripts/check_extra.py core|cli|mcp
"""

import sys

MODULES = {
    "core": "advocu",
    "cli": "advocu.cli.app",
    "mcp": "advocu.mcp_server",
}


def main() -> None:
    extra = sys.argv[1]
    mod = __import__(MODULES[extra], fromlist=["*"])
    print(f"{extra}: {MODULES[extra]} imported cleanly ({mod.__name__})")


if __name__ == "__main__":
    main()
