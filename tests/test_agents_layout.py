"""Validate the shared .agents/ rules/skills layout and .claude/ symlinks."""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
AGENTS_DIR = REPO_ROOT / ".agents"
AGENTS_RULES_DIR = AGENTS_DIR / "rules"
AGENTS_SKILLS_DIR = AGENTS_DIR / "skills"
CLAUDE_DIR = REPO_ROOT / ".claude"
CLAUDE_RULES_DIR = CLAUDE_DIR / "rules"
CLAUDE_SKILLS_DIR = CLAUDE_DIR / "skills"

_CLAUDE_SKILL_ENTRIES = sorted(CLAUDE_SKILLS_DIR.iterdir()) if CLAUDE_SKILLS_DIR.is_dir() else []
_SYMLINKS_AVAILABLE = bool(_CLAUDE_SKILL_ENTRIES) and _CLAUDE_SKILL_ENTRIES[0].is_symlink()


def _parse_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} must start with YAML frontmatter"
    _, fm_raw, _ = text.split("---\n", 2)
    meta = yaml.safe_load(fm_raw)
    assert isinstance(meta, dict), f"{path} frontmatter must be a mapping"
    return meta


@pytest.mark.skipif(not _SYMLINKS_AVAILABLE, reason="Symlinks are not checked out as links in this environment")
def test_claude_rules_and_skills_symlinks_match_agents():
    assert not CLAUDE_RULES_DIR.is_symlink(), ".claude/rules must be a directory, not a symlink"
    assert not CLAUDE_SKILLS_DIR.is_symlink(), ".claude/skills must be a directory, not a symlink"

    expected_rules = {p.name: p.resolve() for p in AGENTS_RULES_DIR.glob("*.md")}
    assert expected_rules, "Expected at least one rule under .agents/rules/"

    actual_rules = sorted(CLAUDE_RULES_DIR.iterdir())
    assert {p.name for p in actual_rules} == set(expected_rules)
    for link in actual_rules:
        assert link.is_symlink(), f"{link} must be a symlink"
        assert link.readlink() == Path("../../.agents/rules") / link.name
        assert link.resolve() == expected_rules[link.name]

    expected_skills = {p.name: p.resolve() for p in AGENTS_SKILLS_DIR.iterdir() if p.is_dir()}
    assert expected_skills, "Expected at least one skill under .agents/skills/"

    actual_skills = sorted(CLAUDE_SKILLS_DIR.iterdir())
    assert {p.name for p in actual_skills} == set(expected_skills)
    for link in actual_skills:
        assert link.is_symlink(), f"{link} must be a symlink"
        assert link.readlink() == Path("../../.agents/skills") / link.name
        assert link.resolve() == expected_skills[link.name]


@pytest.mark.skipif(not AGENTS_DIR.is_dir(), reason=".agents/ is not present in this checkout")
def test_agents_rules_frontmatter():
    rule_files = sorted(AGENTS_RULES_DIR.glob("*.md"))
    assert rule_files, "Expected at least one rule under .agents/rules/"

    for rule_path in rule_files:
        meta = _parse_frontmatter(rule_path)
        assert isinstance(meta.get("description"), str) and meta["description"].strip(), (
            f"{rule_path} must define a non-empty description"
        )
        trigger = meta.get("trigger")
        assert trigger in ("always_on", "glob"), f"{rule_path} has unexpected trigger {trigger!r}"
        if trigger == "glob":
            globs = meta.get("globs")
            paths = meta.get("paths")
            assert isinstance(globs, str) and globs.strip(), f"{rule_path} with trigger: glob must define globs"
            assert isinstance(paths, list) and paths and all(isinstance(p, str) and p.strip() for p in paths), (
                f"{rule_path} with trigger: glob must define a non-empty paths list"
            )


@pytest.mark.skipif(not AGENTS_DIR.is_dir(), reason=".agents/ is not present in this checkout")
def test_agents_skills_frontmatter():
    skill_dirs = sorted(p for p in AGENTS_SKILLS_DIR.iterdir() if p.is_dir())
    assert skill_dirs, "Expected at least one skill under .agents/skills/"

    for skill_dir in skill_dirs:
        skill_file = skill_dir / "SKILL.md"
        assert skill_file.is_file(), f"Missing {skill_file}"
        meta = _parse_frontmatter(skill_file)
        assert meta.get("name") == skill_dir.name, (
            f"{skill_file} name {meta.get('name')!r} must match folder {skill_dir.name!r}"
        )
        assert isinstance(meta.get("description"), str) and meta["description"].strip(), (
            f"{skill_file} must define a non-empty description"
        )
