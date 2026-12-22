# Compatibility and Versioning

## Versioning

While `advocu` is in `0.x`, minor releases (`0.Y.0`) may include breaking
changes. Each breaking change is labeled `breaking-change` on its pull request
and listed in [CHANGELOG.md](https://github.com/lukwam/advocu/blob/main/CHANGELOG.md). Starting at `1.0.0`,
`advocu` follows [Semantic Versioning](https://semver.org/).

## Python Support

`advocu` supports the CPython versions listed in the `Programming Language ::
Python` classifiers in [pyproject.toml](https://github.com/lukwam/advocu/blob/main/pyproject.toml) (Python 3.11–3.15
today). Support for a Python version is dropped in a minor release after that
version reaches end of life upstream.

## Public API

The following interfaces are part of the public API and follow the versioning
and deprecation policies on this page:

- Everything exported in `advocu.__all__`
- Public methods and properties of `AdvocuClient` and `AsyncAdvocuClient`
- CLI commands, flags, and `--format` output formats (`advocu` and
  `python -m advocu`)
- The CLI extension module `advocu.cli.extension`
- MCP tool names, arguments, and result shapes; MCP resource URIs; and MCP
  prompt names
- Documented environment variables (`ADVOCU_*`)

Any name starting with `_`, and any module, helper, or behavior not listed
above, is internal and may change without notice.

## Deprecation

Before a public feature is removed, it emits a `DeprecationWarning` (or a CLI
warning on `stderr`) for at least one minor release and is noted in
[CHANGELOG.md](https://github.com/lukwam/advocu/blob/main/CHANGELOG.md).
