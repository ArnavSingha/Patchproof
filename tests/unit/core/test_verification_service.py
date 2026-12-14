"""Unit tests for unified VerificationService."""

from __future__ import annotations

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from patchproof.core.detector import ProjectKind, ProjectProfile
from patchproof.core.verification_service import (
    VerificationConfigurationError,
    VerificationRequest,
    VerificationService,
)
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ExecutionResult,
    PatchVerdict,
)


def _dummy_result() -> ComparativeExecutionResult:
    exec_res = ExecutionResult(exit_code=0, duration_seconds=0.1)
    return ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=PatchVerdict.ACCEPTED,
        summary="Clean",
    )


def test_resolve_config_python_defaults(tmp_path: pathlib.Path) -> None:
    """resolve_config resolves Python default image and pytest entrypoint."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    service = VerificationService(runner=MagicMock())
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        auto_deps=False,
    )
    config, sliced_count, slice_ms, used_dep = service.resolve_config(req)
    assert config.host_repo_path == str(tmp_path)
    assert config.entrypoint_command[0] == "pytest"
    assert sliced_count is None
    assert slice_ms is None
    assert used_dep is False


@pytest.mark.parametrize("bad_timeout", [0.0, -1.0, 300.1])
def test_resolve_config_rejects_invalid_timeout(
    tmp_path: pathlib.Path, bad_timeout: float
) -> None:
    """resolve_config raises VerificationConfigurationError for out-of-range timeout."""
    service = VerificationService(runner=MagicMock())
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        timeout_seconds=bad_timeout,
        auto_deps=False,
    )
    with pytest.raises(VerificationConfigurationError, match="timeout"):
        service.resolve_config(req)


def test_resolve_config_rejects_negative_coverage_tolerance(tmp_path: pathlib.Path) -> None:
    """resolve_config raises VerificationConfigurationError for negative coverage tolerance."""
    service = VerificationService(runner=MagicMock())
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        coverage_tolerance=-0.5,
        auto_deps=False,
    )
    with pytest.raises(VerificationConfigurationError, match="coverage tolerance"):
        service.resolve_config(req)


def test_resolve_config_rejects_unsafe_test_command(tmp_path: pathlib.Path) -> None:
    """resolve_config rejects shell-injection test commands via parse_test_command."""
    service = VerificationService(runner=MagicMock())
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        test_command="pytest -q; rm -rf /",
        auto_deps=False,
    )
    with pytest.raises(VerificationConfigurationError, match="invalid test command"):
        service.resolve_config(req)


def test_resolve_config_requires_image_when_default_missing(tmp_path: pathlib.Path) -> None:
    """resolve_config fails when stack has no default image and --image is omitted."""
    profile = ProjectProfile(
        kind=ProjectKind.NODE,
        default_image=None,
        default_test_command=("npm", "test"),
    )
    service = VerificationService(runner=MagicMock())
    req = VerificationRequest(repo_path=tmp_path, patch_content="", auto_deps=False)
    with (
        patch("patchproof.core.verification_service.detect_project_stack", return_value=profile),
        pytest.raises(VerificationConfigurationError, match="requires --image"),
    ):
        service.resolve_config(req)


def test_verify_forwards_options_to_runner(tmp_path: pathlib.Path) -> None:
    """verify() forwards comparative options to ComparativeRunner.run()."""
    mock_runner = MagicMock()
    mock_runner.run.return_value = _dummy_result()
    service = VerificationService(runner=mock_runner)
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
        image="custom:latest",
        disambiguate_flakes=True,
        allow_test_edits=True,
        baseline_ref="HEAD~1",
        coverage_tolerance=1.5,
        auto_deps=False,
    )
    outcome = service.verify(req)
    assert outcome.resolved_image == "custom:latest"
    assert outcome.result.verdict == PatchVerdict.ACCEPTED
    mock_runner.run.assert_called_once()
    kwargs = mock_runner.run.call_args.kwargs
    assert kwargs["disambiguate_flakes"] is True
    assert kwargs["allow_test_edits"] is True
    assert kwargs["baseline_ref"] == "HEAD~1"
    assert kwargs["coverage_tolerance"] == 1.5
