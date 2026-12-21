---
trigger: always_on
description: Rules for docstrings and inline comments across the repository.
---

# Comments and docstrings

This repo is public, and agents copy what they see. Keep comments rare, so the
code stays readable and the guidance lives in one place. Design and rationale
belong in `docs/`, agent workflows in skills, and history in commit messages,
PR descriptions and `CHANGELOG.md`. None of it belongs in the code.

## Docstrings: reference documentation only

Write docstrings for the public API as they would appear in generated reference
docs (pdoc, Sphinx, mkdocstrings), in Google style (`Args:`, `Returns:`,
`Raises:`): what it does, its parameters, what it returns, and what it raises.
The public API is everything in `advocu.__all__`, the public methods of
`AdvocuClient` and `AsyncAdvocuClient`, CLI commands and MCP tools. Everything
else gets a docstring only when its contract isn't obvious from the name and
signature; never add one just to have one.

A docstring may add one sentence of *why* when a caller would otherwise misuse
the function. It still never says how the code works, how it got that way, why
it changed, or which bug, client or conversation prompted it.

Good:

```python
def prepare_draft(self, activity_type, data) -> PreparedDraft:
    """Validate and serialize a draft payload without sending it.

    Raises:
        ValueError: if the activity type is read-only or the data fails validation.
    """
```

Bad:

```python
def prepare_draft(self, activity_type, data) -> PreparedDraft:
    """Validate a draft. We added this after the Gemini test showed raw dicts
    slipping through; it now also strips None values (previously it didn't),
    which fixes the 400s we saw from Advocu."""
```

MCP tool docstrings are the tool descriptions that models read. They may state
usage rules a model needs ("drafts are not submitted"), but the same
reference-only standard applies.

A test docstring may name the issue it guards (`"""#21: an unbound browser gets
400."""`). Everything else in this rule still applies to tests.

## Inline comments: only what the code can't say

The default is no comment. An inline comment is allowed only for a constraint
that a reader at that line would otherwise break, and that the code can't
express itself:

- a security invariant: `# never log the request body: it can carry client secrets`
- a workaround for an external bug or limitation, naming it: `# mcp 2.3 reads client_id only from the form body`
- a non-obvious ordering or protocol requirement: `# defined before the imports: advocu.client imports __version__`

Keep it to one or two lines, in the present tense. If it needs more, it belongs
in `docs/`.

Never write:

- history or narrative ("previously", "we changed", "per discussion", "fix for #12")
- a restatement of the next line (`# Parse the response`)
- facts that drift: lists of supported clients, counts or versions. Use a data structure or `docs/` instead.
- `TODO` without an issue link, or commented-out code
- `noqa`, `type: ignore` or similar for a rule that isn't enabled, or without a reason
- code that exists only to keep an unused import or variable alive

When you change code, update or delete any comment or docstring it makes wrong.
Delete a claim you can't verify rather than soften it.

## Enforced

- `ruff` checks docstring format with the Google convention (`D`, but not the
  `D100`–`D107` "missing docstring" rules, which would demand noise on internal
  code), plus `RUF100` (unused `noqa`), `ERA001` (commented-out code) and `TD003`
  (TODO needs an issue link).
- `tests/test_docstrings.py` checks that every public API object listed above
  has a docstring.
- Code review checks the rest of these rules on every PR.
