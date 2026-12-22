# Explanation

Background on how `advocu` is structured, why write operations enforce specific
safety checks, and how versioning and compatibility work.

- [Architecture](architecture.md): Sans-IO sync/async client design, read/write
  models, tag vocabularies, shared CLI/MCP views, and secret storage.
- [PATCH Safety & Non-GDE Communities](patch-safety.md): Centralized pre-flight
  checks, read-only guards, HTML-downgrade protection, and community passthrough.
- [Compatibility and Versioning](compatibility.md): Versioning rules, Python
  support policy, public API scope, and deprecation process.
