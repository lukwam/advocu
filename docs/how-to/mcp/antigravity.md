# Antigravity (App & `agy` CLI)

Both the Antigravity app and the `agy` CLI share
`~/.gemini/config/mcp_config.json` and the OAuth token store
(`~/.gemini/antigravity/mcp_oauth_tokens.json`), so configuring or
authenticating once covers both.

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
