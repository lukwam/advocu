# How-to Guides

Task-focused guides for configuring MCP clients, running the Streamable HTTP
server, and deploying to Google Cloud Run.

## Local & Remote MCP Client Setup

- [MCP Overview & Client Matrix](mcp/index.md): Install, authenticate, pick a
  client, install the companion Agent Skill, and troubleshoot common issues.
- [Antigravity (App & `agy` CLI)](mcp/antigravity.md)
- [Claude Code](mcp/claude-code.md)
- [Claude Desktop & claude.ai](mcp/claude-desktop.md)
- [OpenAI Codex CLI & ChatGPT](mcp/codex.md)
- [Cursor](mcp/cursor.md)
- [VS Code](mcp/vscode.md)
- [Google Gemini (Desktop Web & macOS App)](mcp/gemini.md)

## Hosted Server & Deployment

- [Running over Streamable HTTP](streamable-http.md): Single-owner Google
  sign-in, OAuth 2.1 configuration, security model, and local testing.
- [Deploying to Google Cloud Run](deploy-gcp.md): Guided Cloud Shell script,
  step-by-step `gcloud` commands, Secret Manager, Terraform, operations, and
  troubleshooting.
