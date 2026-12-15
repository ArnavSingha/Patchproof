"""Unit tests for parallel baseline+patched container execution (--parallel)."""

from __future__ import annotations

import pathlib
import threading
from unittest.mock import MagicMock, patch

from patchproof.cli import build_parser
from patchproof.exceptions import DockerUnavailableError
from patchproof.models.sandbox import ContainerConfig, ExecutionResult, PatchVerdict
from patchproof.sandbox.comparative import ComparativeRunner


def _make_repo(tmp_path: pathlib.Path) -> pathlib.Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n")
    (repo / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add() -> None:\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    return repo


def test_parallel_mode_executes_containers_concurrently(tmp_path: pathlib.Path) -> None:
    """Verify parallel=True runs baseline and patched containers concurrently."""
    repo = _make_repo(tmp_path)
    barrier = threading.Barrier(2, timeout=3.0)

    def concurrent_run(cfg: ContainerConfig) -> ExecutionResult:
        barrier.wait()
        return ExecutionResult(
            exit_code=0,
            stdout="test_calc.py::test_add PASSED [100%]\n==== 1 passed in 0.01s ====\n",
            duration_seconds=0.01,
        )

    mock_runner = MagicMock()
    mock_runner.run.side_effect = concurrent_run

    config = ContainerConfig(host_repo_path=str(repo))
    patch_diff = (
        "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,3 @@\n"
        " def add(a: int, b: int) -> int:\n+    # comment\n     return a + b\n"
    )

    engine = ComparativeRunner(runner=mock_runner)
    with patch("patchproof.sandbox.comparative.is_git_repository", return_value=False):
        result = engine.run(config, patch_diff, parallel=True)

    assert result.verdict == PatchVerdict.ACCEPTED
    assert mock_runner.run.call_count == 2


def test_parallel_mode_handles_patch_application_failure(tmp_path: pathlib.Path) -> None:
    """Verify invalid patch target returns REJECTED cleanly when parallel=True."""
    repo = _make_repo(tmp_path)
    mock_runner = MagicMock()
    mock_runner.run.return_value = ExecutionResult(
        exit_code=0,
        stdout="test_calc.py::test_add PASSED [100%]\n==== 1 passed in 0.01s ====\n",
        duration_seconds=0.01,
    )

    config = ContainerConfig(host_repo_path=str(repo))
    bad_patch = (
        "--- a/nonexistent.py\n+++ b/nonexistent.py\n@@ -1 +1 @@\n-foo\n+bar\n"
    )

    engine = ComparativeRunner(runner=mock_runner)
    with patch("patchproof.sandbox.comparative.is_git_repository", return_value=False):
        result = engine.run(config, bad_patch, parallel=True)

    assert result.verdict == PatchVerdict.REJECTED
    assert "Patch application failed" in result.patched_result.stderr


def test_parallel_mode_handles_docker_unavailable(tmp_path: pathlib.Path) -> None:
    """Verify DockerUnavailableError maps to INFRASTRUCTURE_FAILURE when parallel=True."""
    repo = _make_repo(tmp_path)
    mock_runner = MagicMock()
    mock_runner.run.side_effect = DockerUnavailableError("Docker offline")

    config = ContainerConfig(host_repo_path=str(repo))
    patch_diff = (
        "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,3 @@\n"
        " def add(a: int, b: int) -> int:\n+    # comment\n     return a + b\n"
    )

    engine = ComparativeRunner(runner=mock_runner)
    with patch("patchproof.sandbox.comparative.is_git_repository", return_value=False):
        result = engine.run(config, patch_diff, parallel=True)

    assert result.verdict == PatchVerdict.INFRASTRUCTURE_FAILURE


def test_cli_parser_supports_parallel_flag() -> None:
    """Verify `patchproof verify --parallel` is parsed cleanly."""
    args = build_parser().parse_args(["verify", "--git", "--parallel"])
    assert args.parallel is True
