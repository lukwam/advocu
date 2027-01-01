# Antigravity (App & `agy` CLI)

The Antigravity app (and IDE) and the `agy` CLI share
`~/.gemini/config/mcp_config.json`, so configuring `advocu` once makes it
available in both. For remote OAuth connections, the Antigravity app and `agy`
CLI maintain separate token stores, so sign in once in each surface you use
(Antigravity IDE shares config and authentication with the App).

## Local `stdio` Setup

Generate a snippet with your detected path:

```bash
advocu mcp config --client antigravity
# Or zero-install via uvx:
advocu mcp config --client antigravity --uvx
```

Register via `agy` CLI:

```bash
agy mcp add advocu /full/path/to/advocu-mcp
```

Or open **Additional Options (`...`) → MCP Servers → Manage MCP Servers → View
raw config** (`~/.gemini/config/mcp_config.json`) and add:

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

## Remote Streamable HTTP Setup (Cloud Run)

Antigravity does **not** use a loopback callback: it registers with
`https://antigravity.google/oauth-callback` (built in, along with
`https://antigravity.google.com/oauth/callback` for Remote Agents), which opens
a Google page displaying the authorization code to paste back into Antigravity.

1. Deploy your single-owner server following
   [Deploying to Google Cloud Run](../deploy-gcp.md).
2. Add the server via the `agy` CLI (it auto-detects `https://` and writes to
   `~/.gemini/config/mcp_config.json`):

   ```bash
   agy mcp add advocu https://<your-service-url>/mcp
   ```

   Or edit `~/.gemini/config/mcp_config.json` directly using `serverUrl`
   (Antigravity's documented field; `url` also works):

   ```json
   {
     "mcpServers": {
       "advocu": {
         "serverUrl": "https://<your-service-url>/mcp"
       }
     }
   }
   ```

3. Trigger OAuth sign-in and paste the code back:
   - **Antigravity app:** open **Plugins → Installed → MCP Servers →
     Authenticate** for `advocu`.
   - **`agy` CLI:** run `/mcp` → **Authenticate**.
   - Approve the consent screen and sign in with your allowlisted Google
     account. Copy the authorization code shown on
     `https://antigravity.google/oauth-callback` and paste it into the
     Antigravity prompt.

## Interactive UI (MCP Apps)

In the Antigravity app, `advocu-mcp` renders all three MCP Apps inline inside
conversations (**Draft & Update Review Card**, **Activity Stats & History
Explorer**, and **Batch Draft Triage Queue**) and also registers two persistent
entrypoints for the Activity Explorer:

- **Advocu (left sidebar, `global` entrypoint):** Open your full-page Activity
  Explorer directly from the Antigravity left navigation bar without starting a
  chat turn.
- **Advocu Explorer (side pane, `aux_pane` entrypoint):** Open the Activity
  Explorer beside your conversation from the side pane `+` menu, and click
  **Attach for Update** or **Use as Draft Template** on any writable activity
  (or **Attach to Chat** on read-only `github-repository` / `youtube-video`
  entries) to feed it into your next chat turn.

The `agy` CLI receives the same structured JSON and text tool output without an
HTML iframe.
