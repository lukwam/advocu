# Claude Code

## Local `stdio` Setup

Generate a ready-to-run command with your detected `advocu-mcp` path:

```bash
advocu mcp config --client claude-code
# Or zero-install via uvx:
advocu mcp config --client claude-code --uvx
```

Or register directly:

```bash
claude mcp add advocu -- advocu-mcp
```

Make sure you have authenticated once with `advocu auth login` (or pass
`-e ADVOCU_TOKEN=...` after the server name: `claude mcp add advocu -e ADVOCU_TOKEN=... -- advocu-mcp`).

## Remote Streamable HTTP Setup (Cloud Run)

After deploying your single-owner server following
[Deploying to Google Cloud Run](../deploy-gcp.md):

```bash
claude mcp add --transport http advocu https://<your-service-url>/mcp
```

Run `/mcp` inside Claude Code to authenticate through your browser (loopback
callback is built in). If you already connected the server as a custom connector
in `claude.ai`, Claude Code can also use that account connector directly.
