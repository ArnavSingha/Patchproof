"""Regression tests for merge-commit HEAD diffs and factory evaluate --json."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

from patchproof.core.git_provider import get_head_diff


def _child_env() -> dict[str, str]:
    src_dir = str(pathlib.Path(__file__).resolve().parents[3] / "src")
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    return env


def _git(repo: pathlib.Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(repo: pathlib.Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")


def test_get_head_diff_returns_diff_for_merge_commit(tmp_path: pathlib.Path) -> None:
    _init_repo(tmp_path)
    _git(tmp_path, "checkout", "-b", "feat")
    (tmp_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "commit", "-m", "change value")
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "--no-ff", "feat", "-m", "Merge pull request #1")

    diff = get_head_diff(tmp_path)
    assert "app.py" in diff
    assert "-VALUE = 1" in diff
    assert "+VALUE = 2" in diff


def test_factory_evaluate_head_json_on_merge_commit(
    tmp_path: pathlib.Path,
) -> None:
    _init_repo(tmp_path)
    _git(tmp_path, "checkout", "-b", "docs-change")
    (tmp_path / "README.md").write_text("# Hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "add readme")
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "--no-ff", "docs-change", "-m", "Merge docs PR")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "patchproof",
            "factory",
            "evaluate",
            "--head",
            "--repo",
            str(tmp_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        env=_child_env(),
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["lineage"] == "lineage_a"
    assert "README.md" in payload["touched_files"]


@pytest.mark.parametrize("flag", ["--git", "--head"])
def test_factory_evaluate_json_emits_valid_json_when_no_changes(
    tmp_path: pathlib.Path,
    flag: str,
) -> None:
    _init_repo(tmp_path)
    if flag == "--head":
        _git(tmp_path, "commit", "--allow-empty", "-m", "empty commit")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "patchproof",
            "factory",
            "evaluate",
            flag,
            "--repo",
            str(tmp_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        env=_child_env(),
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["lineage"] == "lineage_a"
    assert payload["is_contained"] is True
    assert payload["touched_files"] == []


def test_memory_limit_mb_config_and_validation(tmp_path: pathlib.Path) -> None:
    from unittest.mock import patch

    from patchproof.cli_parser import build_parser
    from patchproof.core.verification_service import (
        VerificationConfigurationError,
        VerificationRequest,
        VerificationService,
    )

    parser = build_parser()
    default_args = parser.parse_args(["verify", "--head"])
    assert default_args.memory_limit_mb == 1024
    custom_args = parser.parse_args(["verify", "--head", "--memory-limit-mb", "2048"])
    assert custom_args.memory_limit_mb == 2048

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        image="patchproof-runner-python:3.11",
        memory_limit_mb=2048,
    )
    with patch("patchproof.core.verification_service.ensure_dependency_image"):
        cfg, *_ = VerificationService().resolve_config(req)
    assert cfg.resources.memory_limit_mb == 2048

    for bad_val in (64, 8192, True):
        with pytest.raises(VerificationConfigurationError):
            VerificationRequest(
                repo_path=tmp_path,
                patch_content="",
                memory_limit_mb=bad_val,
            )
