# VS Code

## Local `stdio` Setup

Generate a snippet with your detected `advocu-mcp` path:

```bash
advocu mcp config --client vscode
# Or zero-install via uvx:
advocu mcp config --client vscode --uvx
```

Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "advocu": {
      "type": "stdio",
      "command": "/full/path/to/advocu-mcp"
    }
  }
}
```

Authenticate once with `advocu auth login` so you do not need to store a
plaintext token in `.vscode/mcp.json`.
