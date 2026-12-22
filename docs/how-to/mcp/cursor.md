# Cursor

## Local `stdio` Setup

Generate a snippet with your detected `advocu-mcp` path:

```bash
advocu mcp config --client cursor
# Or zero-install via uvx:
advocu mcp config --client cursor --uvx
```

Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):

```json
{
  "mcpServers": {
    "advocu": {
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

Authenticate once with `advocu auth login` so you do not need to store a
plaintext token in `mcp.json`.
