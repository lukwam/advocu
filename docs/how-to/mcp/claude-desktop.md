# Claude Desktop & `claude.ai`

## Local `stdio` Setup (Claude Desktop)

Generate a config snippet with your detected `advocu-mcp` path:

```bash
advocu mcp config --client claude-desktop
# Or zero-install via uvx:
advocu mcp config --client claude-desktop --uvx
```

Edit `claude_desktop_config.json`, then fully quit and reopen Claude Desktop:

- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Linux:** `~/.config/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

## Remote Streamable HTTP Setup (`claude.ai`, Mobile, & Desktop)

After deploying your single-owner server following
[Deploying to Google Cloud Run](../deploy-gcp.md):

1. Open **Customize → Connectors → Add custom connector** in `claude.ai`.
2. Enter `https://<your-service-url>/mcp` and click **Connect**.
3. On the `advocu-mcp` **per-client consent screen** (`Claude` / `claude.ai`),
   **only approve a connection you started yourself**—the consent screen looks
   identical if someone else added your server URL in their own `claude.ai`
   account and sent you the authorization link. Click **Approve & Continue to
   Google**, then sign in with your allowlisted Google account.
4. Once connected in `claude.ai`, the account connector automatically syncs to
   the Claude iOS/Android app, Claude Desktop, and Claude Code.
