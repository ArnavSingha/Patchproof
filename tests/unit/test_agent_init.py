"""Unit tests for AI Agent configuration initializers (Aider, Cursor, Claude Code)."""

from __future__ import annotations

import json
import pathlib

from patchproof.core.agent_init import (
    MARK_END,
    MARK_START,
    detect_agents,
    init_aider_config,
    init_all_agents,
    init_antigravity_config,
    init_auto_agents,
    init_claude_config,
    init_codex_config,
    init_cursor_config,
    init_gemini_config,
    init_opencode_config,
    init_windsurf_config,
)


def test_init_aider_config(tmp_path: pathlib.Path) -> None:
    """Test generating .aider.conf.yml in target repository."""
    created = init_aider_config(tmp_path)
    assert len(created) == 1
    config_file = tmp_path / ".aider.conf.yml"
    assert config_file.is_file()
    content = config_file.read_text(encoding="utf-8")
    assert 'test-cmd: "patchproof verify --git"' in content

    # Calling without force should not overwrite existing
    created_again = init_aider_config(tmp_path, force=False)
    assert len(created_again) == 0

    # Calling with force should succeed
    created_forced = init_aider_config(tmp_path, force=True)
    assert len(created_forced) == 1


def test_init_cursor_config(tmp_path: pathlib.Path) -> None:
    """Test generating .cursor/mcp.json and .cursorrules."""
    created = init_cursor_config(tmp_path)
    assert len(created) == 2

    mcp_file = tmp_path / ".cursor" / "mcp.json"
    assert mcp_file.is_file()
    mcp_data = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert "patchproof" in mcp_data["mcpServers"]
    assert "patchproof" in mcp_data["mcpServers"]["patchproof"]["args"]

    rules_file = tmp_path / ".cursorrules"
    assert rules_file.is_file()
    assert "PatchProof" in rules_file.read_text(encoding="utf-8")


def test_init_claude_config(tmp_path: pathlib.Path) -> None:
    """Test generating Claude Code configuration and instructions."""
    created = init_claude_config(tmp_path)
    assert len(created) == 2

    claude_mcp = tmp_path / ".mcp.json"
    assert claude_mcp.is_file()
    mcp_data = json.loads(claude_mcp.read_text(encoding="utf-8"))
    assert "patchproof" in mcp_data["mcpServers"]

    claude_doc = tmp_path / "CLAUDE.md"
    assert claude_doc.is_file()
    assert "patchproof verify" in claude_doc.read_text(encoding="utf-8")


def test_init_all_agents(tmp_path: pathlib.Path) -> None:
    """Test initializing all AI agent configurations at once."""
    created = init_all_agents(tmp_path)
    assert len(created) >= 5
    assert (tmp_path / ".aider.conf.yml").is_file()
    assert (tmp_path / ".cursor" / "mcp.json").is_file()
    assert (tmp_path / ".mcp.json").is_file()
    assert (tmp_path / ".agents" / "mcp_config.json").is_file()
    assert (tmp_path / ".agents" / "rules" / "patchproof.md").is_file()
    assert (tmp_path / "opencode.json").is_file()
    assert (tmp_path / "AGENTS.md").is_file()


def test_init_antigravity_config_has_always_on_frontmatter(tmp_path: pathlib.Path) -> None:
    """Antigravity preset writes MCP config and an always_on YAML frontmatter rule."""
    created = init_antigravity_config(tmp_path)
    assert len(created) == 2

    mcp_data = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    assert mcp_data["mcpServers"]["patchproof"]["args"] == ["-m", "patchproof", "mcp"]

    rule_text = (tmp_path / ".agents" / "rules" / "patchproof.md").read_text(encoding="utf-8")
    assert rule_text.startswith("---\ntrigger: always_on\n")
    assert "patchproof_verify_git" in rule_text


def test_init_opencode_config_and_safe_merge(tmp_path: pathlib.Path) -> None:
    """OpenCode preset merges into existing opencode.json and AGENTS.md without clobbering."""
    (tmp_path / "opencode.json").write_text(
        json.dumps({"mcp": {"other": {"type": "local", "command": ["echo"]}}}),
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text("# Team Rules\nKeep commits small.\n", encoding="utf-8")

    created = init_opencode_config(tmp_path)
    assert len(created) == 2

    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert "other" in data["mcp"]
    assert data["mcp"]["patchproof"]["type"] == "local"
    assert data["mcp"]["patchproof"]["command"] == ["python", "-m", "patchproof", "mcp"]

    agents_text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "# Team Rules\nKeep commits small." in agents_text
    assert MARK_START in agents_text
    assert MARK_END in agents_text

    # Repeat run without force is idempotent.
    assert init_opencode_config(tmp_path, force=False) == []


def test_merge_mcp_json_preserves_siblings(tmp_path: pathlib.Path) -> None:
    """Cursor and Claude presets merge PatchProof alongside existing MCP servers."""
    (tmp_path / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}}),
        encoding="utf-8",
    )
    init_claude_config(tmp_path)
    merged = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert "github" in merged["mcpServers"]
    assert "patchproof" in merged["mcpServers"]
    assert init_claude_config(tmp_path, force=False) == []


def test_detect_and_init_auto_agents(tmp_path: pathlib.Path) -> None:
    """Auto-detection initializes only agents found in the repo or on PATH."""
    (tmp_path / ".agents").mkdir()
    (tmp_path / "AGENTS.md").write_text("# Existing\n", encoding="utf-8")

    detected = detect_agents(tmp_path, path_lookup=lambda _name: None)
    assert detected == ["antigravity", "opencode"]

    created = init_auto_agents(tmp_path, path_lookup=lambda _name: None)
    created_names = {p.name for p in created}
    assert {"mcp_config.json", "patchproof.md", "opencode.json", "AGENTS.md"} == created_names
    assert not (tmp_path / ".aider.conf.yml").exists()
    assert not (tmp_path / ".cursor").exists()
    assert not (tmp_path / ".mcp.json").exists()


def test_init_codex_gemini_windsurf_presets(tmp_path: pathlib.Path) -> None:
    """Codex, Gemini CLI, and Windsurf presets write valid configs and merge safely."""
    codex_created = init_codex_config(tmp_path)
    assert (tmp_path / ".codex" / "config.toml").is_file()
    assert "[mcp_servers.patchproof]" in (tmp_path / ".codex" / "config.toml").read_text(
        encoding="utf-8"
    )
    assert (tmp_path / "AGENTS.md").is_file()
    assert len(codex_created) == 2

    (tmp_path / ".gemini").mkdir()
    (tmp_path / ".gemini" / "settings.json").write_text(
        json.dumps({"mcpServers": {"existing": {"command": "other"}}}),
        encoding="utf-8",
    )
    init_gemini_config(tmp_path)
    gemini_cfg = json.loads((tmp_path / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert "existing" in gemini_cfg["mcpServers"]
    assert "patchproof" in gemini_cfg["mcpServers"]
    assert (tmp_path / "GEMINI.md").is_file()

    init_windsurf_config(tmp_path)
    windsurf_cfg = json.loads(
        (tmp_path / ".windsurf" / "mcp_config.json").read_text(encoding="utf-8")
    )
    assert windsurf_cfg["mcpServers"]["patchproof"]["args"] == ["-m", "patchproof", "mcp"]
    assert (tmp_path / ".windsurfrules").is_file()

    detected = detect_agents(tmp_path, path_lookup=lambda _name: None)
    assert {"codex", "gemini", "windsurf"}.issubset(set(detected))
