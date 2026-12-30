""".github/CODEOWNERS: a file that steers an agent's tools needs the owner's review."""
from pathlib import Path

import pytest

OWNERS = Path(__file__).resolve().parent.parent / ".github/CODEOWNERS"


def owned(path):
    """The last matching line wins. Covers the forms this file uses: a rooted file or directory, and a bare name of either."""
    owner = None
    for line in OWNERS.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pattern, *owners = line.split()
        if pattern.startswith("/"):
            hit = path.startswith(pattern[1:]) if pattern.endswith("/") else path == pattern[1:]
        elif pattern.endswith("/"):
            hit = pattern[:-1] in path.split("/")[:-1]
        else:
            hit = path.split("/")[-1] == pattern
        if hit:
            owner = owners
    return bool(owner)


@pytest.mark.parametrize("path", [
    "AGENTS.md", "CLAUDE.md", "stack/CLAUDE.md", ".cursor/rules/agent-coding-packs.mdc", ".cursor/mcp.json",
    ".cursor/hooks.json", ".cursorrules", ".claude/settings.json", ".claude/skills/x/SKILL.md", ".mcp.json",
    "stack/.cursor/rules/x.mdc", "stack/demo/.cursor/mcp.json", "web/.cursorrules", "web/.claude/settings.json",
    "stack/.claude/skills/x/SKILL.md", "scripts/.mcp.json",
    "CLAUDE.local.md", "AGENTS.override.md", ".codex/config.toml", "GEMINI.md", "web/GEMINI.md", ".gemini/settings.json",
    ".agent/rules/x.md", ".agents/skills/x/SKILL.md", ".windsurfrules", ".windsurf/rules/x.md", ".clinerules",
    ".clinerules/x.md", ".aider.conf.yml", ".continue/config.yaml", ".vscode/tasks.json", "stack/.vscode/mcp.json",
    ".github/workflows/terraform.yml", ".github/CODEOWNERS",
])
def test_agent_config_and_the_review_gate_have_an_owner(path):
    assert owned(path)


def test_an_ordinary_file_has_none():
    assert not owned("docs/tape.md")
