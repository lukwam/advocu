"""Ensure every public API object, MCP tool, and CLI command has documentation."""

import asyncio
import inspect

import typer
from mcp.client.client import Client

import advocu
from advocu import AdvocuClient
from advocu import AsyncAdvocuClient
from advocu import mcp_server
from advocu.cli.app import app as cli_app


def _has_own_doc(obj: object) -> bool:
    doc = getattr(obj, "__doc__", None)
    return isinstance(doc, str) and bool(doc.strip())


def test_public_exports_have_docstrings():
    missing: list[str] = []
    for name in advocu.__all__:
        obj = getattr(advocu, name)
        if (inspect.isclass(obj) or inspect.isfunction(obj)) and not _has_own_doc(obj):
            missing.append(f"advocu.{name}")
    assert not missing, f"Missing docstrings on public exports: {missing}"


def test_client_public_methods_and_properties_have_docstrings():
    missing: list[str] = []
    for cls in (AdvocuClient, AsyncAdvocuClient):
        for name, member in cls.__dict__.items():
            if name.startswith("_"):
                continue
            target = member.fget if isinstance(member, property) else member
            if not _has_own_doc(target):
                missing.append(f"{cls.__name__}.{name}")
    assert not missing, f"Missing docstrings on client public API: {missing}"


def test_mcp_tools_have_descriptions():
    async def list_tools():
        async with Client(mcp_server.server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(list_tools())
    assert tools, "Expected at least one registered MCP tool"
    missing = [tool.name for tool in tools if not (tool.description and tool.description.strip())]
    assert not missing, f"MCP tools missing descriptions: {missing}"


def test_cli_commands_have_help():
    root = typer.main.get_command(cli_app)
    checked = 0
    missing: list[str] = []

    def walk(cmd: object, path: str) -> None:
        nonlocal checked
        subcommands = getattr(cmd, "commands", None)
        if subcommands:
            for name, sub in sorted(subcommands.items()):
                walk(sub, f"{path} {name}")
            return
        checked += 1
        help_text = getattr(cmd, "help", None)
        if not (isinstance(help_text, str) and help_text.strip()):
            missing.append(path)

    walk(root, "advocu")
    assert checked > 0, "Expected at least one Typer CLI command"
    assert not missing, f"CLI commands missing help text: {missing}"
