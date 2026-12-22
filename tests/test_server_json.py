"""Validate server.json stays in sync with advocu.__version__, README.md, and MCP Registry rules."""

import json
from pathlib import Path

from advocu import __version__

REPO_ROOT = Path(__file__).parent.parent
SERVER_JSON_PATH = REPO_ROOT / "server.json"
README_PATH = REPO_ROOT / "README.md"
EXPECTED_NAME = "io.github.lukwam/advocu"


def test_server_json_metadata_and_version_sync():
    data = json.loads(SERVER_JSON_PATH.read_text(encoding="utf-8"))

    assert data["$schema"] == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    assert data["name"] == EXPECTED_NAME
    assert data["title"] == "Advocu"
    assert data["version"] == __version__
    assert 1 <= len(data["description"]) <= 100
    assert "not affiliated with advocu" in data["description"].lower()
    assert "remotes" not in data

    readme_lines = README_PATH.read_text(encoding="utf-8").splitlines()
    assert f"<!-- mcp-name: {EXPECTED_NAME} -->" in readme_lines

    packages = data["packages"]
    assert len(packages) == 1
    pkg = packages[0]
    assert pkg["registryType"] == "pypi"
    assert pkg["registryBaseUrl"] == "https://pypi.org"
    assert pkg["identifier"] == "advocu"
    assert pkg["version"] == __version__
    assert pkg["runtimeHint"] == "uvx"
    assert pkg["transport"] == {"type": "stdio"}

    runtime_args = pkg["runtimeArguments"]
    assert runtime_args == [
        {
            "type": "named",
            "name": "--with",
            "value": f"advocu[cli,mcp]=={__version__}",
        }
    ]
    assert pkg["packageArguments"] == [
        {"type": "positional", "value": "mcp"},
        {"type": "positional", "value": "serve"},
    ]

    env_by_name = {item["name"]: item for item in pkg["environmentVariables"]}
    assert set(env_by_name) == {"ADVOCU_TOKEN", "ADVOCU_COMMUNITY", "ADVOCU_PROFILE"}
    assert env_by_name["ADVOCU_TOKEN"]["isSecret"] is True
    assert env_by_name["ADVOCU_TOKEN"]["isRequired"] is False
    assert env_by_name["ADVOCU_COMMUNITY"]["default"] == "gde"
