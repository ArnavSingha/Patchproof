"""Tests for concurrent staging and sparse tree integration in comparative execution."""

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from patchproof.models.sandbox import (
    ContainerConfig,
    ExecutionResult,
    PatchVerdict,
    SandboxFailureReason,
)
from patchproof.sandbox.comparative import ComparativeRunner


@pytest.fixture
def dummy_config(tmp_path: pathlib.Path) -> ContainerConfig:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_dummy.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    return ContainerConfig(
        image="python:3.11-slim",
        host_repo_path=str(repo),
        entrypoint_command=("pytest", "-q"),
    )


def test_concurrent_staging_git_repo(
    dummy_config: ContainerConfig, tmp_path: pathlib.Path
) -> None:
    """Verify that export_git_tree can run concurrently for baseline and patched workspaces."""
    mock_runner = MagicMock()
    mock_runner.run.return_value = ExecutionResult(
        exit_code=0,
        stdout="1 passed in 0.05s",
        stderr="",
        duration_seconds=0.1,
    )

    engine = ComparativeRunner(runner=mock_runner)

    patch_str = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-X = 1\n"
        "+X = 2\n"
    )

    with (
        patch("patchproof.sandbox.comparative.is_git_repository", return_value=True),
        patch("patchproof.sandbox.comparative.export_git_tree", return_value=True) as mock_export,
        patch("patchproof.sandbox.comparative.apply_patch") as mock_apply,
    ):
        result = engine.run(
            patch=patch_str,
            config=dummy_config,
        )

        assert mock_export.call_count == 2
        assert mock_apply.call_count == 1
        assert mock_runner.run.call_count == 2
        assert result.patched_result.failure_reason == SandboxFailureReason.NONE
        assert result.verdict in (
            PatchVerdict.ACCEPTED,
            PatchVerdict.REJECTED,
            PatchVerdict.INCONCLUSIVE,
        )


def test_sparse_staging_when_common_ancestor_detected(dummy_config: ContainerConfig) -> None:
    """Verify that when patch modified files share a common ancestor, subtree is passed."""
    repo_root = pathlib.Path(dummy_config.host_repo_path)
    (repo_root / "test_dummy.py").unlink(missing_ok=True)
    (repo_root / "services" / "auth" / "tests").mkdir(parents=True, exist_ok=True)
    (repo_root / "services" / "auth" / "tests" / "test_auth.py").write_text(
        "def test_auth(): assert True\n", encoding="utf-8"
    )
    mock_runner = MagicMock()
    mock_runner.run.return_value = ExecutionResult(
        exit_code=0,
        stdout="1 passed in 0.05s",
        stderr="",
        duration_seconds=0.1,
    )

    engine = ComparativeRunner(runner=mock_runner)

    patch_str = (
        "diff --git a/services/auth/models.py b/services/auth/models.py\n"
        "--- a/services/auth/models.py\n"
        "+++ b/services/auth/models.py\n"
        "@@ -1 +1 @@\n"
        "-x = 1\n"
        "+x = 2\n"
    )

    with patch("patchproof.sandbox.comparative.is_git_repository", return_value=True), \
         patch("patchproof.sandbox.comparative.export_git_tree", return_value=True) as mock_export:

        engine.run(
            patch=patch_str,
            config=dummy_config,
        )

        assert mock_export.call_count == 2
        # Check that subtree was passed as 'services/auth'
        for call_args in mock_export.call_args_list:
            assert call_args.kwargs.get("subtree") == "services/auth"


def test_baseline_ref_head_tilde_one_used_for_both_trees(
    dummy_config: ContainerConfig,
) -> None:
    """Verify baseline_ref='HEAD~1' exports HEAD~1 for both baseline and patched trees."""
    mock_runner = MagicMock()
    mock_runner.run.return_value = ExecutionResult(
        exit_code=0,
        stdout="1 passed in 0.05s",
        stderr="",
        duration_seconds=0.1,
    )
    engine = ComparativeRunner(runner=mock_runner)
    patch_str = (
        "diff --git a/test_dummy.py b/test_dummy.py\n"
        "--- a/test_dummy.py\n"
        "+++ b/test_dummy.py\n"
        "@@ -1 +1 @@\n"
        "-def test_ok(): assert True\n"
        "+def test_ok(): assert 1 == 1\n"
    )

    with (
        patch("patchproof.sandbox.comparative.is_git_repository", return_value=True),
        patch("patchproof.sandbox.comparative.export_git_tree", return_value=True) as mock_export,
    ):
        engine.run(
            patch=patch_str,
            config=dummy_config,
            baseline_ref="HEAD~1",
        )

    assert mock_export.call_count == 2
    assert [call.args[1] for call in mock_export.call_args_list] == ["HEAD~1", "HEAD~1"]


def test_ensure_container_readable_grants_traverse_and_read_bits(
    tmp_path: pathlib.Path,
) -> None:
    """Verify _ensure_container_readable sets group/other read/traverse bits on POSIX."""
    import stat

    from patchproof.sandbox.comparative import _ensure_container_readable

    sub = tmp_path / "pkg"
    sub.mkdir()
    f = sub / "mod.py"
    f.write_text("x = 1\n", encoding="utf-8")

    chmod_calls: list[tuple[str, int]] = []

    def fake_chmod(path: pathlib.Path | str, mode: int) -> None:
        chmod_calls.append((str(path), mode))

    with (
        patch("patchproof.sandbox.comparative.os.name", "posix"),
        patch("patchproof.sandbox.comparative.os.chmod", side_effect=fake_chmod),
    ):
        _ensure_container_readable(tmp_path)

    paths_called = {p for p, _ in chmod_calls}
    assert str(tmp_path) in paths_called
    assert str(sub) in paths_called
    assert str(f) in paths_called

    dir_bits = stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
    file_bits = stat.S_IRGRP | stat.S_IROTH
    for p, mode in chmod_calls:
        if p in (str(tmp_path), str(sub)):
            assert (mode & dir_bits) == dir_bits
        elif p == str(f):
            assert (mode & file_bits) == file_bits


def test_comparative_runner_invokes_ensure_container_readable(
    dummy_config: ContainerConfig,
) -> None:
    """Verify ComparativeRunner calls _ensure_container_readable for baseline and patched."""
    mock_runner = MagicMock()
    mock_runner.run.return_value = ExecutionResult(
        exit_code=0,
        stdout="PASSED test_dummy.py::test_ok\n1 passed in 0.05s",
        stderr="",
        duration_seconds=0.1,
    )
    engine = ComparativeRunner(runner=mock_runner)
    repo = pathlib.Path(dummy_config.host_repo_path)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    patch_str = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 2\n"
    )

    with (
        patch("patchproof.sandbox.comparative.is_git_repository", return_value=False),
        patch("patchproof.sandbox.comparative._ensure_container_readable") as mock_readable,
    ):
        res = engine.run(patch=patch_str, config=dummy_config)

    assert res.patched_result.failure_reason == SandboxFailureReason.NONE
    assert mock_readable.call_count == 2


def test_comparative_runner_merges_static_and_dynamic_tampering_details(
    dummy_config: ContainerConfig,
) -> None:
    """Verify static AST and dynamic runtime tampering details are merged, not overwritten."""
    import json

    nonce = "testnonce1234"
    marker = f"__PATCHPROOF_RUNTIME_PROFILE_{nonce}__="

    base_profile = {
        "collected_count": 1,
        "executed_count": 1,
        "executed_assertions": 2,
        "assertions_by_test": {"test_ok": 2},
    }
    patched_profile = {
        "collected_count": 1,
        "executed_count": 1,
        "executed_assertions": 1,
        "assertions_by_test": {"test_ok": 1},
    }
    mock_runner = MagicMock()
    mock_runner.run.side_effect = [
        ExecutionResult(
            exit_code=0,
            stdout=f"PASSED test_dummy.py::test_ok\n{marker}{json.dumps(base_profile)}\n",
            stderr="",
            duration_seconds=0.1,
        ),
        ExecutionResult(
            exit_code=0,
            stdout=f"PASSED test_dummy.py::test_ok\n{marker}{json.dumps(patched_profile)}\n",
            stderr="",
            duration_seconds=0.1,
        ),
    ]
    repo = pathlib.Path(dummy_config.host_repo_path)
    (repo / "test_dummy.py").write_text("def test_ok(): assert 1 + 1 == 2\n", encoding="utf-8")
    engine = ComparativeRunner(runner=mock_runner)
    patch_str = (
        "diff --git a/test_dummy.py b/test_dummy.py\n"
        "--- a/test_dummy.py\n"
        "+++ b/test_dummy.py\n"
        "@@ -1 +1 @@\n"
        "-def test_ok(): assert 1 + 1 == 2\n"
        "+def test_ok(): pass\n"
    )

    with (
        patch("patchproof.sandbox.comparative.is_git_repository", return_value=False),
        patch("patchproof.sandbox.comparative.secrets.token_hex", return_value=nonce),
    ):
        res = engine.run(patch=patch_str, config=dummy_config)

    assert res.test_tampering_detected is True
    assert any("fewer assertion" in d for d in res.tampering_details)
    assert any("Test assertion count decreased" in d for d in res.tampering_details)
