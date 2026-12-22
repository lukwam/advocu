# OpenAI Codex CLI & ChatGPT

## Local `stdio` Setup (Codex CLI)

Generate a ready-to-run command or TOML block:

```bash
advocu mcp config --client codex
# Or zero-install via uvx:
advocu mcp config --client codex --uvx
```

Register via CLI:

```bash
codex mcp add advocu -- /full/path/to/advocu-mcp
```

Or add to `~/.codex/config.toml` (or a trusted project `.codex/config.toml`):

```toml
[mcp_servers.advocu]
command = "/full/path/to/advocu-mcp"
```

## Remote Streamable HTTP Setup (ChatGPT & Codex CLI)

After deploying your single-owner server following
[Deploying to Google Cloud Run](../deploy-gcp.md):

- **ChatGPT (web, iOS, & macOS app):** ChatGPT's connector callbacks
  (`https://chatgpt.com/connector_platform_oauth_redirect` and
  `https://chatgpt.com/connector/oauth/*`) are built in and automatic
  registration works out of the box. Add a custom MCP connector in ChatGPT on
  the web pointing at `https://<your-service-url>/mcp`, approve the consent
  screen, and sign in with Google. The connector syncs automatically to the
  ChatGPT iOS and macOS apps.
- **OpenAI Codex CLI:** uses a loopback callback (built in). Point your remote
  MCP entry in `~/.codex/config.toml` at `https://<your-service-url>/mcp` and
  complete the browser sign-in flow when prompted.
