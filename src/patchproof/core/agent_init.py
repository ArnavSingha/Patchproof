"""Configuration initializers for AI coding agents.

Supports Aider, Cursor, Claude Code, Antigravity, OpenCode, and auto-detection
with merge-safe JSON MCP registration and idempotent marked rule blocks.
"""

from __future__ import annotations

import json
import logging
import pathlib
import shutil
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

MARK_START = "<!-- patchproof:start -->"
MARK_END = "<!-- patchproof:end -->"

MCP_SERVER_ENTRY: dict[str, Any] = {
    "command": "python",
    "args": ["-m", "patchproof", "mcp"],
}

OPENCODE_MCP_ENTRY: dict[str, Any] = {
    "type": "local",
    "command": ["python", "-m", "patchproof", "mcp"],
    "enabled": True,
}

AIDER_CONFIG_CONTENT = """# Aider configuration with PatchProof deterministic verification
test-cmd: "patchproof verify --git"
auto-test: true
"""

CURSORRULES_CONTENT = """# PatchProof Invariant Rules for AI Assistance
Whenever modifying code or fixing bugs:
1. Always run `patchproof verify --git` or call the MCP tool `patchproof_verify_git`.
2. If verification returns REJECTED, inspect the `ai_feedback` diagnostics.
3. Fix the regression without modifying existing tests or weakening assertions.
"""

CLAUDE_MD_CONTENT = """# AI Assistant Engineering Rules
- **Patch Verification**: Before finalizing any code changes or bug fixes, always verify:
  `patchproof verify --git`
- If verification fails with regressions, review diagnostic output and fix the root cause.
- Never weaken, comment out, or delete existing tests to force a pass.
"""

ANTIGRAVITY_RULE_CONTENT = """---
trigger: always_on
description: "Verify code changes deterministically with PatchProof before finalizing."
---

# PatchProof Verification Rule
- Before finalizing non-trivial code changes or bug fixes, call `patchproof_verify_git`
  or run `patchproof verify --git`.
- Never weaken, skip, or delete existing tests to force a pass.
- Never commit, push, or modify files outside agreed scope without explicit human approval.
"""

OPENCODE_RULE_CONTENT = """# PatchProof Verification Rule
- Before finalizing non-trivial code changes or bug fixes, run `patchproof verify --git`
  or call `patchproof_verify_git`.
- Fix root causes reported in diagnostics without weakening existing tests or assertions.
"""

CODEX_CONFIG_CONTENT = """# Codex CLI configuration with PatchProof MCP server
[mcp_servers.patchproof]
command = "python"
args = ["-m", "patchproof", "mcp"]
"""

GEMINI_MD_CONTENT = """# PatchProof Verification Rule
- Before finalizing non-trivial code changes or bug fixes, call `patchproof_verify_git`
  or run `patchproof verify --git`.
- Fix root causes reported in diagnostics without weakening existing tests or assertions.
"""

WINDSURF_RULES_CONTENT = """# PatchProof Verification Rule
- Before finalizing non-trivial code changes or bug fixes, call `patchproof_verify_git`
  or run `patchproof verify --git`.
- Never weaken, skip, or delete existing tests to force a pass.
"""


def _safe_write_file(path: pathlib.Path, content: str, force: bool = False) -> bool:
    """Safely write content to file, creating parent directories. Returns True if written."""
    if path.is_file() and not force:
        logger.info("File already exists, skipping: %s", path)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def _merge_mcp_json(
    path: pathlib.Path,
    *,
    servers_key: str,
    entry: dict[str, Any],
    force: bool = False,
) -> bool:
    """Merge the PatchProof MCP server entry into a JSON config without clobbering siblings."""
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            if not force:
                logger.warning("Skipping unreadable/invalid JSON config: %s", path)
                return False
            loaded = {}
        if isinstance(loaded, dict):
            data = loaded
        elif not force:
            logger.warning("Skipping non-object JSON config: %s", path)
            return False

    servers = data.get(servers_key)
    if not isinstance(servers, dict):
        servers = {}
        data[servers_key] = servers

    if "patchproof" in servers and not force and servers["patchproof"] == entry:
        return False
    if "patchproof" in servers and not force:
        return False

    servers["patchproof"] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def _merge_marked_block(path: pathlib.Path, body: str, force: bool = False) -> bool:
    """Insert or update a PatchProof-managed markdown block without overwriting user content."""
    block = f"{MARK_START}\n{body.strip()}\n{MARK_END}\n"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(block, encoding="utf-8")
        return True

    existing = path.read_text(encoding="utf-8")
    if MARK_START in existing and MARK_END in existing:
        start_idx = existing.index(MARK_START)
        end_idx = existing.index(MARK_END, start_idx) + len(MARK_END)
        existing_block = existing[start_idx:end_idx]
        if existing_block == block.rstrip("\n") and not force:
            return False
        if not force:
            return False
        updated = existing[:start_idx] + block.rstrip("\n") + existing[end_idx:]
        path.write_text(updated, encoding="utf-8")
        return True

    if "patchproof verify" in existing.lower() and not force:
        return False

    separator = "\n\n" if existing.strip() else ""
    path.write_text(existing.rstrip() + separator + block, encoding="utf-8")
    return True


def init_aider_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate .aider.conf.yml configured with PatchProof test runner."""
    created: list[pathlib.Path] = []
    config_file = repo_path / ".aider.conf.yml"
    if _safe_write_file(config_file, AIDER_CONFIG_CONTENT, force=force):
        created.append(config_file)
    return created


def init_cursor_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge .cursor/mcp.json and .cursorrules for Cursor IDE."""
    created: list[pathlib.Path] = []
    mcp_file = repo_path / ".cursor" / "mcp.json"
    if _merge_mcp_json(
        mcp_file,
        servers_key="mcpServers",
        entry=dict(MCP_SERVER_ENTRY),
        force=force,
    ):
        created.append(mcp_file)

    rules_file = repo_path / ".cursorrules"
    if _merge_marked_block(rules_file, CURSORRULES_CONTENT, force=force):
        created.append(rules_file)

    return created


def init_claude_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge .mcp.json and CLAUDE.md for Claude Code."""
    created: list[pathlib.Path] = []
    mcp_file = repo_path / ".mcp.json"
    if _merge_mcp_json(
        mcp_file,
        servers_key="mcpServers",
        entry=dict(MCP_SERVER_ENTRY),
        force=force,
    ):
        created.append(mcp_file)

    claude_file = repo_path / "CLAUDE.md"
    if _merge_marked_block(claude_file, CLAUDE_MD_CONTENT, force=force):
        created.append(claude_file)

    return created


def init_antigravity_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge .agents/mcp_config.json and always-on rule for Antigravity."""
    created: list[pathlib.Path] = []
    mcp_file = repo_path / ".agents" / "mcp_config.json"
    if _merge_mcp_json(
        mcp_file,
        servers_key="mcpServers",
        entry=dict(MCP_SERVER_ENTRY),
        force=force,
    ):
        created.append(mcp_file)

    rule_file = repo_path / ".agents" / "rules" / "patchproof.md"
    if _safe_write_file(rule_file, ANTIGRAVITY_RULE_CONTENT, force=force):
        created.append(rule_file)

    return created


def init_opencode_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge opencode.json and AGENTS.md rule block for OpenCode."""
    created: list[pathlib.Path] = []
    config_file = repo_path / "opencode.json"
    if _merge_mcp_json(
        config_file,
        servers_key="mcp",
        entry=dict(OPENCODE_MCP_ENTRY),
        force=force,
    ):
        created.append(config_file)

    agents_md = repo_path / "AGENTS.md"
    if _merge_marked_block(agents_md, OPENCODE_RULE_CONTENT, force=force):
        created.append(agents_md)

    return created


def init_codex_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate .codex/config.toml and merge AGENTS.md rule block for Codex CLI."""
    created: list[pathlib.Path] = []
    config_file = repo_path / ".codex" / "config.toml"
    if _safe_write_file(config_file, CODEX_CONFIG_CONTENT, force=force):
        created.append(config_file)

    agents_md = repo_path / "AGENTS.md"
    if _merge_marked_block(agents_md, OPENCODE_RULE_CONTENT, force=force):
        created.append(agents_md)

    return created


def init_gemini_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge .gemini/settings.json and GEMINI.md rule block for Gemini CLI."""
    created: list[pathlib.Path] = []
    settings_file = repo_path / ".gemini" / "settings.json"
    if _merge_mcp_json(
        settings_file,
        servers_key="mcpServers",
        entry=dict(MCP_SERVER_ENTRY),
        force=force,
    ):
        created.append(settings_file)

    gemini_md = repo_path / "GEMINI.md"
    if _merge_marked_block(gemini_md, GEMINI_MD_CONTENT, force=force):
        created.append(gemini_md)

    return created


def init_windsurf_config(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge .windsurf/mcp_config.json and .windsurfrules for Windsurf."""
    created: list[pathlib.Path] = []
    mcp_file = repo_path / ".windsurf" / "mcp_config.json"
    if _merge_mcp_json(
        mcp_file,
        servers_key="mcpServers",
        entry=dict(MCP_SERVER_ENTRY),
        force=force,
    ):
        created.append(mcp_file)

    rules_file = repo_path / ".windsurfrules"
    if _merge_marked_block(rules_file, WINDSURF_RULES_CONTENT, force=force):
        created.append(rules_file)

    return created


def detect_agents(
    repo_path: pathlib.Path,
    *,
    path_lookup: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Detect coding agents present in the repository or installed on PATH."""
    detected: list[str] = []
    if (repo_path / ".agents").is_dir():
        detected.append("antigravity")
    if (repo_path / ".cursor").is_dir() or (repo_path / ".cursorrules").is_file():
        detected.append("cursor")
    if (
        (repo_path / "CLAUDE.md").is_file()
        or (repo_path / ".mcp.json").is_file()
        or path_lookup("claude") is not None
    ):
        detected.append("claude")
    if (repo_path / ".aider.conf.yml").is_file() or path_lookup("aider") is not None:
        detected.append("aider")
    if (
        (repo_path / "opencode.json").is_file()
        or (repo_path / "AGENTS.md").is_file()
        or path_lookup("opencode") is not None
    ):
        detected.append("opencode")
    if (repo_path / ".codex").is_dir() or path_lookup("codex") is not None:
        detected.append("codex")
    if (
        (repo_path / ".gemini").is_dir()
        or (repo_path / "GEMINI.md").is_file()
        or path_lookup("gemini") is not None
    ):
        detected.append("gemini")
    if (repo_path / ".windsurf").is_dir() or (repo_path / ".windsurfrules").is_file():
        detected.append("windsurf")
    return detected


def init_auto_agents(
    repo_path: pathlib.Path,
    force: bool = False,
    *,
    path_lookup: Callable[[str], str | None] = shutil.which,
) -> list[pathlib.Path]:
    """Initialize PatchProof configs only for auto-detected agents."""
    initializers: dict[str, Callable[[pathlib.Path, bool], list[pathlib.Path]]] = {
        "antigravity": init_antigravity_config,
        "cursor": init_cursor_config,
        "claude": init_claude_config,
        "aider": init_aider_config,
        "opencode": init_opencode_config,
        "codex": init_codex_config,
        "gemini": init_gemini_config,
        "windsurf": init_windsurf_config,
    }
    results: list[pathlib.Path] = []
    for name in detect_agents(repo_path, path_lookup=path_lookup):
        results.extend(initializers[name](repo_path, force))
    return results


def init_all_agents(repo_path: pathlib.Path, force: bool = False) -> list[pathlib.Path]:
    """Generate/merge configuration for all supported AI agents."""
    results: list[pathlib.Path] = []
    results.extend(init_aider_config(repo_path, force=force))
    results.extend(init_cursor_config(repo_path, force=force))
    results.extend(init_claude_config(repo_path, force=force))
    results.extend(init_antigravity_config(repo_path, force=force))
    results.extend(init_opencode_config(repo_path, force=force))
    results.extend(init_codex_config(repo_path, force=force))
    results.extend(init_gemini_config(repo_path, force=force))
    results.extend(init_windsurf_config(repo_path, force=force))
    return results
