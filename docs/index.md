# Advocu Python Client, CLI, and MCP Server

`advocu` is an unofficial Python client library (sync and async), Typer CLI
(`advocu`), and Model Context Protocol server (`advocu-mcp` / `advocu mcp serve`)
for the Advocu Personal API (default community: Google Developer Experts / `gde`).

> **Disclaimer:** This is an unofficial, independent project and is not
> affiliated with, endorsed by, or supported by Advocu.

## Install

```bash
pip install advocu               # core library (sync + async)
pip install "advocu[cli]"        # adds the `advocu` CLI
pip install "advocu[mcp]"        # adds the `advocu-mcp` stdio MCP server
pip install "advocu[server]"     # adds Streamable HTTP + Google sign-in
pip install "advocu[cli,mcp]"    # CLI + stdio MCP server
```

Or run zero-install via `uvx` (`io.github.lukwam/advocu` in the official MCP Registry):

```bash
uvx --with "advocu[cli,mcp]" advocu mcp serve
```

## Interactive MCP Apps

In MCP Apps–compatible hosts (**Antigravity**, **Claude**, **ChatGPT**),
`advocu-mcp` renders three self-contained views—the **Draft & Update Review
Card**, the **Activity Stats & History Explorer** (including Antigravity
left-sidebar and side-pane entrypoints), and the **Batch Draft Triage
Queue**—while degrading cleanly to structured text/JSON in terminal and non-UI
clients. See [Interactive UI (MCP Apps)](how-to/mcp/index.md#3-interactive-ui-mcp-apps).

## Documentation Map

- **[Tutorials](tutorials/index.md):** Learn `advocu` end-to-end from installation
  to listing activities, drafting submissions, and connecting an AI assistant.
- **[How-to Guides](how-to/index.md):** Step-by-step setup for each MCP client
  (Antigravity, Claude Code, Claude Desktop / claude.ai, Codex / ChatGPT, Cursor,
  VS Code, Gemini), Streamable HTTP, and Google Cloud Run deployment.
- **[Reference](reference/index.md):** Python API (`mkdocstrings`), generated CLI
  and MCP references (with `mcp-schema.json`), and interactive OpenAPI explorer.
- **[Explanation](explanation/index.md):** Architecture, PATCH safety guards, and
  compatibility & versioning policy.
