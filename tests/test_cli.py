"""CLI tests for advocu (offline, mocking the AdvocuClient)."""

import json
from unittest import mock

import pytest
import yaml
from typer.testing import CliRunner

from advocu import AdvocuAuthenticationError
from advocu import AdvocuRateLimitError
from advocu import DraftCreated
from advocu import PreparedDraft
from advocu import PreparedUpdate
from advocu import WritableActivityType
from advocu.cli import app as cli_main
from advocu.cli import extension
from advocu.cli import output
from advocu.cli.state import State
from tests.conftest import sample_activity

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Use a temporary config dir and clear Advocu env vars."""
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("ADVOCU_TOKEN", raising=False)
    monkeypatch.delenv("ADVOCU_COMMUNITY", raising=False)
    monkeypatch.delenv("ADVOCU_PROFILE", raising=False)
    output.default_format = None


@pytest.fixture
def fake_client(monkeypatch):
    fake = mock.MagicMock()
    fake.__enter__.return_value = fake
    monkeypatch.setattr(State, "client", lambda self: fake)
    return fake


def invoke(*args, **kwargs):
    return runner.invoke(cli_main.app, list(args), **kwargs)


def test_version_and_help():
    res = invoke("--version")
    assert res.exit_code == 0
    assert "advocu" in res.stdout


def test_auth_login_status_logout_and_config(tmp_path, monkeypatch):
    token_file = tmp_path / "tok.txt"
    token_file.write_text("super-secret-token-xyz\n")

    fake_verify = mock.MagicMock()
    fake_verify.__enter__.return_value = fake_verify
    monkeypatch.setattr("advocu.cli.settings.AdvocuClient", lambda **kw: fake_verify)

    res = invoke("auth", "login", "--from-file", str(token_file), "--community", "gde")
    assert res.exit_code == 0, res.output
    assert "super-secret-token-xyz" not in res.output
    fake_verify.verify_token.assert_called_once()

    # Config list masks token
    cfg = invoke("config", "list", "-f", "json")
    assert cfg.exit_code == 0
    cfg_data = json.loads(cfg.stdout)
    assert cfg_data["token"] == "…"
    assert cfg_data["community"] == "gde"

    profs = invoke("config", "profiles", "list", "-f", "json")
    assert profs.exit_code == 0
    assert json.loads(profs.stdout)[0]["token"] is True

    monkeypatch.setattr(State, "client", lambda self: fake_verify)
    st = invoke("auth", "status", "-f", "json")
    assert st.exit_code == 0
    assert json.loads(st.stdout)["authenticated"] is True

    out = invoke("auth", "logout")
    assert out.exit_code == 0
    st2 = invoke("auth", "status", "-f", "json")
    assert st2.exit_code == 1
    assert json.loads(st2.stdout)["authenticated"] is False


def test_activities_list_get_stats_and_formats(fake_client):
    items = [
        sample_activity("content-creation", "a1"),
        sample_activity("public-speaking", "a2"),
    ]
    fake_client.activities.return_value = items
    fake_client.activity.return_value = items[0]

    res_json = invoke("activities", "list", "-f", "json")
    assert res_json.exit_code == 0, res_json.output
    rows = json.loads(res_json.stdout)
    assert [r["id"] for r in rows] == ["a1", "a2"]

    res_yaml = invoke("activities", "list", "-f", "yaml")
    assert res_yaml.exit_code == 0
    assert len(yaml.safe_load(res_yaml.stdout)) == 2

    res_csv = invoke("activities", "list", "-f", "csv")
    assert res_csv.exit_code == 0
    assert "id,type,date,title" in res_csv.stdout

    res_val = invoke("activities", "list", "-f", "value(id,type)")
    assert res_val.exit_code == 0
    assert res_val.stdout.splitlines() == ["a1\tcontent-creation", "a2\tpublic-speaking"]

    res_tbl = invoke("activities", "list")
    assert res_tbl.exit_code == 0
    assert "Typed Firestore models" in res_tbl.stdout

    # Get (raw HTML preserved by default + rich_text_fields flagged)
    res_get = invoke("activities", "get", "a1", "-f", "json")
    assert res_get.exit_code == 0
    detail = json.loads(res_get.stdout)
    assert detail["id"] == "a1"
    assert detail["rich_text_fields"] == ["description"]
    assert detail["data"]["description"] == "<p>How to type Firestore models.</p>"
    assert detail["data"]["description_plain_text"] == "How to type Firestore models."

    # Get with --plain-text collapses rich text
    res_plain = invoke("activities", "get", "a1", "--plain-text", "-f", "json")
    assert res_plain.exit_code == 0
    assert json.loads(res_plain.stdout)["data"]["description"] == "How to type Firestore models."

    res_stats = invoke("activities", "stats", "-f", "json")
    assert res_stats.exit_code == 0
    st = json.loads(res_stats.stdout)
    assert st["total"] == 2
    assert st["metrics"]["readers"] == 250


def test_drafts_create_dry_run_from_file_and_schema(monkeypatch, tmp_path):
    from advocu import AdvocuClient

    monkeypatch.setattr(State, "client", lambda self: AdvocuClient(token="tok", rate_limit=None))

    # Dry run with CLI flags
    dry = invoke(
        "drafts",
        "create",
        "content-creation",
        "--title",
        "My Great Article",
        "--content-type",
        "Articles",
        "--date",
        "2026-12-18",
        "--readers",
        "500",
        "--tag",
        "Cloud - BigQuery",
        "--dry-run",
        "-f",
        "json",
    )
    assert dry.exit_code == 0, dry.output
    data = json.loads(dry.stdout)
    assert data["dry_run"] is True
    assert data["payload"]["tags"] == ["Cloud - BigQuery "]
    assert data["payload"]["metrics"] == {"readers": 500}

    # Non-GDE community raw passthrough dry-run
    monkeypatch.setattr(State, "client", lambda self: AdvocuClient(token="tok", community="docker", rate_limit=None))
    non_gde = invoke(
        "--community",
        "docker",
        "drafts",
        "create",
        "resources",
        "--json",
        '{"title": "Docker Guide", "customField": 1}',
        "--dry-run",
        "-f",
        "json",
    )
    assert non_gde.exit_code == 0, non_gde.output
    non_gde_data = json.loads(non_gde.stdout)
    assert non_gde_data["type"] == "resources"
    assert any("unvalidated" in w for w in non_gde_data["warnings"])

    # Actual create from YAML file + flag override + --check-duplicates
    fake = mock.MagicMock()
    fake.__enter__.return_value = fake
    fake.prepare_draft.return_value = PreparedDraft(
        activity_type=WritableActivityType.STORIES,
        payload={"title": "Overridden Title", "metrics": {"impact": 100}},
        warnings=[],
    )
    fake.create_draft.return_value = DraftCreated(id="draft-77")
    fake.activities.return_value = [sample_activity("stories", "s1", data={"title": "Overridden Title"})]
    monkeypatch.setattr(State, "client", lambda self: fake)

    yaml_file = tmp_path / "draft.yaml"
    yaml_file.write_text("title: Original Title\nmetrics:\n  impact: 100\n")

    # Duplicate check refuses without --force
    blocked = invoke(
        "drafts",
        "create",
        "stories",
        "--from-file",
        str(yaml_file),
        "--title",
        "Overridden Title",
        "--check-duplicates",
        "-f",
        "json",
    )
    assert blocked.exit_code == 1
    fake.create_draft.assert_not_called()

    # Duplicate check with --force creates draft
    created = invoke(
        "drafts",
        "create",
        "stories",
        "--from-file",
        str(yaml_file),
        "--title",
        "Overridden Title",
        "--check-duplicates",
        "--force",
        "-f",
        "json",
    )
    assert created.exit_code == 0, created.output
    assert json.loads(created.stdout) == {"id": "draft-77", "type": "stories"}
    fake.create_draft.assert_called_once()

    # Ambiguous draft errors (5xx / transport / decoding) warn before exiting; 4xx does not
    import httpx

    from advocu import AdvocuHTTPError
    from advocu import AdvocuValidationError

    fake.create_draft.side_effect = AdvocuHTTPError("HTTP 502", status_code=502)
    err_502 = invoke("drafts", "create", "stories", "--title", "Uncertain Draft")
    assert err_502.exit_code == 1
    assert "may have been created" in err_502.output

    fake.create_draft.side_effect = httpx.DecodingError("corrupt body")
    err_dec = invoke("drafts", "create", "stories", "--title", "Uncertain Draft")
    assert err_dec.exit_code == 1
    assert "may have been created" in err_dec.output

    fake.create_draft.side_effect = AdvocuValidationError("bad payload", status_code=400)
    err_400 = invoke("drafts", "create", "stories", "--title", "Invalid Draft")
    assert err_400.exit_code == 1
    assert "may have been created" not in err_400.output

    schema = invoke("drafts", "schema", "public-speaking", "-f", "json")
    assert schema.exit_code == 0
    assert json.loads(schema.stdout)["type"] == "public-speaking"


def test_activities_update_and_tags_list(fake_client):
    act = sample_activity("content-creation", "a1", data={"title": "New Title"})
    fake_client.update_activity.return_value = act
    fake_client.prepare_update.return_value = PreparedUpdate(
        activity_id="a1",
        activity_type=WritableActivityType.CONTENT_CREATION,
        payload={"title": "New Title"},
        warnings=[],
    )
    fake_client.activity.return_value = act
    fake_client.activities.return_value = [act]

    dry = invoke(
        "activities",
        "update",
        "a1",
        "--type",
        "content-creation",
        "--title",
        "New Title",
        "--dry-run",
        "-f",
        "json",
    )
    assert dry.exit_code == 0
    assert json.loads(dry.stdout)["body"] == {"data": {"title": "New Title"}}

    res = invoke("activities", "update", "a1", "--type", "content-creation", "--title", "New Title", "-f", "json")
    assert res.exit_code == 0
    assert json.loads(res.stdout)["data"]["title"] == "New Title"

    tags = invoke("tags", "list", "--scope", "draft", "--search", "bigquery", "-f", "json")
    assert tags.exit_code == 0
    rows = json.loads(tags.stdout)
    assert rows == [{"tag": "Cloud - BigQuery ", "trailing_space": True}]

    # Table rendering smoke tests
    assert invoke("tags", "list", "--search", "bigquery").exit_code == 0
    assert invoke("drafts", "schema", "public-speaking").exit_code == 0
    assert invoke("activities", "get", "a1").exit_code == 0
    assert invoke("activities", "stats").exit_code == 0

    # Enums discovery (offline, no API calls, GDE-specific, no countries)
    enums_res = invoke("enums", "list", "-f", "json")
    assert enums_res.exit_code == 0, enums_res.output
    enums_data = json.loads(enums_res.stdout)
    assert enums_data["community"] == "gde"
    assert "GDE" in enums_data["note"]
    assert "eventFormat" in enums_data["enums"]
    assert "country" not in enums_data["enums"]

    enums_filtered = invoke("enums", "list", "--search", "hybrid", "-f", "json")
    assert enums_filtered.exit_code == 0
    assert list(json.loads(enums_filtered.stdout)["enums"]) == ["eventFormat"]
    assert invoke("enums", "list").exit_code == 0


def test_config_set_get_unset_path_and_profiles():
    assert invoke("config", "set", "community", "gde").exit_code == 0
    get_res = invoke("config", "get", "community")
    assert get_res.exit_code == 0 and get_res.stdout.strip() == "gde"
    assert invoke("config", "path").exit_code == 0
    assert invoke("config", "profiles", "activate", "work").exit_code == 0
    assert invoke("config", "set", "format", "json").exit_code == 0
    assert invoke("config", "profiles", "list").exit_code == 0
    assert invoke("config", "unset", "format").exit_code == 0
    assert invoke("config", "profiles", "delete", "default").exit_code == 0


def test_redact_and_run_error_handling(monkeypatch):
    from advocu import AdvocuHTTPError
    from advocu import AdvocuNotFoundError
    from advocu import AdvocuParseError
    from advocu import AdvocuValidationError
    from advocu import ContentCreationWrite
    from advocu import cli as cli_pkg
    from advocu import mcp_cli

    monkeypatch.setenv("ADVOCU_TOKEN", "very-secret-token-999")
    assert cli_main.redact("failed with very-secret-token-999 in msg") == "failed with … in msg"

    custom = extension.create_app(name="my-advocu")

    @custom.command("boom-auth")
    def boom_auth():
        raise AdvocuAuthenticationError("bad token")

    @custom.command("boom-rate")
    def boom_rate():
        raise AdvocuRateLimitError("slow down", retry_after=15)

    @custom.command("boom-notfound")
    def boom_notfound():
        raise AdvocuNotFoundError("not here")

    @custom.command("boom-validation")
    def boom_validation():
        raise AdvocuValidationError("invalid field")

    @custom.command("boom-parse")
    def boom_parse():
        raise AdvocuParseError("bad json")

    @custom.command("boom-pydantic")
    def boom_pydantic():
        ContentCreationWrite(title="x")

    @custom.command("boom-http")
    def boom_http():
        raise AdvocuHTTPError("server error", status_code=500)

    @custom.command("boom-value")
    def boom_value():
        raise ValueError("bad value very-secret-token-999")

    @custom.command("boom-ctrlc")
    def boom_ctrlc():
        raise KeyboardInterrupt

    @custom.command("boom-other")
    def boom_other():
        raise RuntimeError("boom very-secret-token-999")

    for cmd, expected_code in (
        ("boom-auth", 1),
        ("boom-rate", 1),
        ("boom-notfound", 1),
        ("boom-validation", 1),
        ("boom-parse", 1),
        ("boom-pydantic", 1),
        ("boom-http", 1),
        ("boom-value", 1),
        ("boom-ctrlc", 130),
        ("boom-other", 1),
    ):
        monkeypatch.setattr("sys.argv", ["my-advocu", cmd])
        with pytest.raises(SystemExit) as exc:
            extension.run(custom)
        assert exc.value.code == expected_code

    # Lazy exports & entry points in advocu.cli and advocu.mcp_cli
    assert cli_pkg.create_app is extension.create_app
    assert cli_pkg.run is extension.run
    with pytest.raises(AttributeError):
        getattr(cli_pkg, "nonexistent_symbol")
    assert "advocu[cli]" in str(cli_pkg._missing_extra(ImportError("no typer", name="typer")))

    ran = []
    monkeypatch.setattr("advocu.cli.app.main", lambda: ran.append("cli"))
    cli_pkg.main()
    assert ran == ["cli"]

    monkeypatch.setattr("advocu.mcp_server.main", lambda argv=None: ran.append("mcp"))
    mcp_cli.main()
    assert ran == ["cli", "mcp"]

    # Missing mcp extra yields clean SystemExit
    with mock.patch.dict("sys.modules", {"advocu.mcp_server": None}):
        with pytest.raises(SystemExit) as mcp_exc:
            mcp_cli.main()
        assert "advocu[mcp]" in str(mcp_exc.value)


def test_update_auto_lookup_and_html_downgrade_cli(monkeypatch):
    import httpx
    import respx

    from advocu import AdvocuClient

    base = "https://api.advocu.com/personal-api/v1/gde"
    monkeypatch.setattr(State, "client", lambda self: AdvocuClient(token="tok", rate_limit=None))

    with respx.mock:
        from tests.conftest import sample_activity_payload

        existing = sample_activity_payload("content-creation", "a1")
        gh = sample_activity_payload("github-repository", "gh-1")
        respx.get(f"{base}/activities").mock(return_value=httpx.Response(200, json={"content": [existing, gh]}))

        # Without --type, client looks up activity and validates dry-run
        res = invoke("activities", "update", "a1", "--title", "Valid Title", "--dry-run", "-f", "json")
        assert res.exit_code == 0, res.output
        assert json.loads(res.stdout)["type"] == "content-creation"

        # Replacing HTML description with plain text is refused by client without --allow-html-downgrade
        refused = invoke("activities", "update", "a1", "--description", "Plain text only")
        assert refused.exit_code != 0

        # Allowed with --allow-html-downgrade
        allowed = invoke(
            "activities",
            "update",
            "a1",
            "--description",
            "Plain text only",
            "--allow-html-downgrade",
            "--dry-run",
            "-f",
            "json",
        )
        assert allowed.exit_code == 0, allowed.output

        # Read-only activity refused
        ro = invoke("activities", "update", "gh-1", "--title", "Nope")
        assert ro.exit_code != 0


def test_mcp_config_command(monkeypatch):
    import sys

    monkeypatch.setenv("ADVOCU_TOKEN", "do-not-print-this-secret")

    all_clients = ("claude-desktop", "claude-code", "codex", "cursor", "vscode", "antigravity")
    for client_name in all_clients:
        res = invoke("mcp", "config", "--client", client_name, "--command", "/opt/advocu-mcp", "-f", "json")
        assert res.exit_code == 0, res.output
        assert "do-not-print-this-secret" not in res.stdout
        payload = json.loads(res.stdout)
        assert payload["client"] == client_name
        if client_name == "antigravity":
            assert "~/.gemini/config/mcp_config.json" in payload["location"]
            assert "agy" in payload["location"]

    # claude-code puts server name before -e flags, quotes paths with spaces, and avoids < > in placeholder
    cc = invoke(
        "--community",
        "docker",
        "mcp",
        "config",
        "--client",
        "claude-code",
        "--command",
        "/Users/First Last/.venv/bin/advocu-mcp",
        "--include-env",
        "-f",
        "json",
    )
    assert cc.exit_code == 0, cc.output
    cc_cmd = json.loads(cc.stdout)["command"]
    assert cc_cmd == (
        "claude mcp add advocu -e ADVOCU_TOKEN=YOUR_ADVOCU_TOKEN "
        "-e ADVOCU_COMMUNITY=docker -- '/Users/First Last/.venv/bin/advocu-mcp'"
    )
    assert "<" not in cc_cmd and ">" not in cc_cmd

    # Codex CLI stdio: both `codex mcp add` and valid TOML snippet
    codex_stdio = invoke(
        "--community",
        "docker",
        "mcp",
        "config",
        "--client",
        "codex",
        "--command",
        "/Users/First Last/.venv/bin/advocu-mcp",
        "--include-env",
        "-f",
        "json",
    )
    assert codex_stdio.exit_code == 0, codex_stdio.output
    assert "do-not-print-this-secret" not in codex_stdio.stdout
    codex_data = json.loads(codex_stdio.stdout)
    assert codex_data["command"] == (
        "codex mcp add advocu --env ADVOCU_TOKEN=YOUR_ADVOCU_TOKEN "
        "--env ADVOCU_COMMUNITY=docker -- '/Users/First Last/.venv/bin/advocu-mcp'"
    )
    assert "[mcp_servers.advocu]" in codex_data["toml"]
    assert "[mcp_servers.advocu.env]" in codex_data["toml"]
    if sys.version_info >= (3, 11):
        import tomllib

        parsed_toml = tomllib.loads(codex_data["toml"])
        assert parsed_toml["mcp_servers"]["advocu"]["command"] == "/Users/First Last/.venv/bin/advocu-mcp"
        assert parsed_toml["mcp_servers"]["advocu"]["env"]["ADVOCU_COMMUNITY"] == "docker"

    # Zero-install --uvx exact command assertions for claude-code and codex (+ valid TOML)
    cc_uvx = invoke("mcp", "config", "--client", "claude-code", "--uvx", "-f", "json")
    assert cc_uvx.exit_code == 0, cc_uvx.output
    assert json.loads(cc_uvx.stdout)["command"] == "claude mcp add advocu -- uvx --from 'advocu[mcp]' advocu-mcp"

    codex_uvx = invoke("mcp", "config", "--client", "codex", "--uvx", "-f", "json")
    assert codex_uvx.exit_code == 0, codex_uvx.output
    codex_uvx_data = json.loads(codex_uvx.stdout)
    assert codex_uvx_data["command"] == "codex mcp add advocu -- uvx --from 'advocu[mcp]' advocu-mcp"
    if sys.version_info >= (3, 11):
        import tomllib

        parsed_uvx = tomllib.loads(codex_uvx_data["toml"])
        assert parsed_uvx["mcp_servers"]["advocu"]["command"] == "uvx"
        assert parsed_uvx["mcp_servers"]["advocu"]["args"] == [
            "--from",
            "advocu[mcp]",
            "advocu-mcp",
        ]

    vs_uvx = invoke("mcp", "config", "--client", "vscode", "--uvx", "-f", "json")
    assert vs_uvx.exit_code == 0, vs_uvx.output
    vs_server = json.loads(vs_uvx.stdout)["config"]["servers"]["advocu"]
    assert vs_server["type"] == "stdio"
    assert vs_server["command"] == "uvx"
    assert vs_server["args"][-1] == "advocu-mcp"

    # Table output smoke tests
    tbl = invoke("mcp", "config", "--client", "antigravity", "--include-env")
    assert tbl.exit_code == 0
    assert "YOUR_ADVOCU_TOKEN" in tbl.stdout
    assert "do-not-print-this-secret" not in tbl.stdout
    assert invoke("mcp", "config", "--client", "codex", "--uvx").exit_code == 0

    # Validation errors (including Did you mean? suggestion and --uvx/--command mutual exclusion)
    bad_client = invoke("mcp", "config", "--client", "codx")
    assert bad_client.exit_code != 0
    assert "Did you mean: 'codex'" in bad_client.output
    assert invoke("mcp", "config", "--client", "codex", "--command", "/opt/advocu-mcp", "--uvx").exit_code != 0


def test_mcp_register_client_command():
    import httpx
    import respx

    callback = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-owner123"
    with respx.mock:
        reg_route = respx.post("https://advocu-mcp.example.com/register").mock(
            return_value=httpx.Response(
                201,
                json={
                    "client_id": "jwt.client.id",
                    "client_secret": "derived-secret-value",
                    "client_name": "Gemini",
                    "token_endpoint_auth_method": "client_secret_post",
                    "redirect_uris": [callback],
                },
            )
        )
        res = invoke(
            "mcp",
            "register-client",
            "--url",
            "https://advocu-mcp.example.com/mcp",
            "--redirect-uri",
            callback,
            "--client-name",
            "Gemini",
            "--auth-method",
            "client_secret_post",
            "-f",
            "json",
        )
        assert res.exit_code == 0, res.output
        assert reg_route.call_count == 1
        sent = json.loads(reg_route.calls[0].request.content)
        assert sent["redirect_uris"] == [callback]
        assert sent["token_endpoint_auth_method"] == "client_secret_post"
        out = json.loads(res.stdout)
        assert out["client_id"] == "jwt.client.id"
        assert out["client_secret"] == "derived-secret-value"
        assert out["registration_endpoint"] == "https://advocu-mcp.example.com/register"

        # Table output smoke test
        tbl = invoke("mcp", "register-client", "--url", "https://advocu-mcp.example.com", "-r", callback)
        assert tbl.exit_code == 0, tbl.output
        assert "jwt.client.id" in tbl.stdout
        assert "derived-secret-value" in tbl.stdout

        # Server rejection surfaces OAuth error cleanly
        respx.post("https://advocu-mcp.example.com/register").mock(
            return_value=httpx.Response(
                400,
                json={"error": "invalid_redirect_uri", "error_description": "None permitted"},
            )
        )
        rejected = invoke(
            "mcp", "register-client", "--url", "https://advocu-mcp.example.com", "-r", "https://evil.test"
        )
        assert rejected.exit_code != 0
        assert "invalid_redirect_uri" in rejected.output

    # Invalid auth method gives Did you mean? suggestion (Rich may wrap long lines inside its error box)
    bad_method = invoke(
        "mcp",
        "register-client",
        "--url",
        "https://advocu-mcp.example.com",
        "-r",
        callback,
        "--auth-method",
        "client_secret_pos",
    )
    assert bad_method.exit_code != 0
    assert "Did you mean:" in bad_method.output
    assert "'client_secret_post'" in bad_method.output


def test_mcp_email_id_matches_provider_and_requires_key(monkeypatch):
    """#25: advocu mcp email-id matches MCPAuth.email_log_id and never prints the key."""
    from advocu.mcp_auth import build_advocu_auth

    monkeypatch.delenv("ADVOCU_MCP_SIGNING_KEY", raising=False)
    monkeypatch.delenv("ADVOCU_MCP_SIGNING_KEYS", raising=False)
    missing = invoke("mcp", "email-id", "owner@example.com")
    assert missing.exit_code != 0
    assert "ADVOCU_MCP_SIGNING_KEY" in missing.output

    signing_key = "test-signing-key-with-at-least-32-bytes-length"
    older_key = "older-signing-key-with-at-least-32-bytes-length"
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEY", signing_key)
    auth = build_advocu_auth(
        env={
            "ADVOCU_MCP_BASE_URL": "https://advocu-mcp.example.com",
            "ADVOCU_MCP_GOOGLE_CLIENT_ID": "client-id",
            "ADVOCU_MCP_GOOGLE_CLIENT_SECRET": "client-secret",
            "ADVOCU_MCP_SIGNING_KEY": signing_key,
            "ADVOCU_MCP_ALLOWED_EMAILS": "owner@example.com",
        }
    )
    expected = auth.email_log_id("owner@example.com")
    assert len(expected) == 12

    for variant in ("owner@example.com", "Owner@Example.COM", "  Owner@Example.com  "):
        res = invoke("mcp", "email-id", variant)
        assert res.exit_code == 0, res.output
        assert res.stdout.strip() == expected
        assert signing_key not in res.output

    # ADVOCU_MCP_SIGNING_KEYS uses the primary (first) key and rejects setting both env vars
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEYS", f"{signing_key},{older_key}")
    both = invoke("mcp", "email-id", "owner@example.com")
    assert both.exit_code != 0
    assert "not both" in both.output

    monkeypatch.delenv("ADVOCU_MCP_SIGNING_KEY", raising=False)
    multi = invoke("mcp", "email-id", "owner@example.com")
    assert multi.exit_code == 0, multi.output
    assert multi.stdout.strip() == expected
    assert signing_key not in multi.output
    assert older_key not in multi.output

    # Too-short signing key fails cleanly
    monkeypatch.setenv("ADVOCU_MCP_SIGNING_KEYS", "too-short")
    short = invoke("mcp", "email-id", "owner@example.com")
    assert short.exit_code != 0
    assert "32" in short.output


def test_python_m_advocu_runs_cli_and_reports_missing_extra(monkeypatch):
    import runpy
    import subprocess
    import sys

    from advocu import __version__

    proc = subprocess.run(
        [sys.executable, "-m", "advocu", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert __version__ in proc.stdout

    monkeypatch.setitem(sys.modules, "advocu.cli.app", None)
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("advocu", run_name="__main__")
    msg = str(exc_info.value)
    assert "cli extra" in msg
    assert 'pip install "advocu[cli]"' in msg


def test_mcp_serve_runs_server_and_reports_missing_extra(monkeypatch):
    import sys

    import advocu.mcp_server as mcp_server

    called: list[object] = []
    monkeypatch.setattr(mcp_server, "main", lambda argv=None: called.append(argv))

    res = invoke("mcp", "serve")
    assert res.exit_code == 0, res.output
    assert called == [[]]

    monkeypatch.setitem(sys.modules, "advocu.mcp_server", None)
    missing = invoke("mcp", "serve")
    assert missing.exit_code != 0
    assert "mcp extra" in missing.output
    assert 'pip install "advocu[mcp]"' in missing.output
