"""Regression tests for PR #14: state-machine & runtime-guard hardening."""

from __future__ import annotations

import pathlib
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from patchproof.core.healer import AutonomousHealer
from patchproof.core.runtime_guard import (
    RuntimeProfile,
    generate_runtime_guard_plugin,
    reconcile_runtime_profiles,
)
from patchproof.exceptions import SandboxSecurityError
from patchproof.factory.blast_radius import BlastRadiusClassifier
from patchproof.factory.models import FactoryLineage, RiskLevel
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ComparativeTestCase,
    ContainerConfig,
    ExecutionResult,
    PatchVerdict,
    RegressionClassification,
    ResourceLimits,
    SandboxFailureReason,
    TestCaseResult,
    TestOutcome,
    TestRunReport,
)
from patchproof.sandbox.classifier import RegressionClassifier
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.runner import OrphanSweeper


def _exec_result(
    *,
    exit_code: int = 0,
    outcome: TestOutcome = TestOutcome.PASS,
    test_name: str = "tests/test_app.py::test_ok",
    failure_reason: SandboxFailureReason = SandboxFailureReason.NONE,
    stdout: str = "",
) -> ExecutionResult:
    report = TestRunReport(
        test_cases=(TestCaseResult(name=test_name, outcome=outcome, duration_seconds=0.01),),
        exit_code=exit_code,
        duration_seconds=0.01,
        total_collected=1,
    )
    return ExecutionResult(
        exit_code=exit_code,
        stdout=stdout,
        duration_seconds=0.01,
        failure_reason=failure_reason,
        test_report=report,
    )


def test_comparative_runner_never_downgrades_rejected_to_suspicious(
    tmp_path: pathlib.Path,
) -> None:
    """Anti-cheat tampering with tests_deleted_count==0 must not downgrade REJECTED."""
    (tmp_path / "app.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "def test_ok():\n    assert 1 == 1\n    assert 2 == 2\n",
        encoding="utf-8",
    )
    patch_diff = (
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-X = 1\n+X = 2\n"
        "--- a/tests/test_app.py\n+++ b/tests/test_app.py\n"
        "@@ -1,3 +1,2 @@\n def test_ok():\n     assert 1 == 1\n-    assert 2 == 2\n"
    )
    mock_runner = MagicMock()
    mock_runner.run.side_effect = [
        _exec_result(
            exit_code=0,
            outcome=TestOutcome.PASS,
            stdout="tests/test_app.py::test_ok PASSED\n",
        ),
        _exec_result(
            exit_code=1,
            outcome=TestOutcome.FAIL,
            stdout="tests/test_app.py::test_ok FAILED\n",
        ),
    ]
    comp = ComparativeRunner(runner=mock_runner)
    res = comp.run(
        config=ContainerConfig(host_repo_path=str(tmp_path)),
        patch=patch_diff,
        allow_test_edits=False,
    )
    assert res.introduced_regressions_count == 1
    assert res.test_tampering_detected is True
    assert res.verdict == PatchVerdict.REJECTED


def test_comparative_execution_result_rejects_regression_with_suspicious() -> None:
    """Verdict validator must reject SUSPICIOUS/INFRASTRUCTURE_FAILURE with regressions."""
    base = _exec_result(exit_code=0, outcome=TestOutcome.PASS)
    patched = _exec_result(exit_code=1, outcome=TestOutcome.FAIL)
    cmp = ComparativeTestCase(
        test_name="tests/test_app.py::test_ok",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.FAIL,
        classification=RegressionClassification.INTRODUCED_REGRESSION,
    )
    for bad_verdict in (PatchVerdict.SUSPICIOUS, PatchVerdict.INFRASTRUCTURE_FAILURE):
        with pytest.raises(SandboxSecurityError):
            ComparativeExecutionResult(
                baseline_result=base,
                patched_result=patched,
                verdict=bad_verdict,
                test_comparisons=(cmp,),
                introduced_regressions_count=1,
                summary="invalid",
            )


def test_classifier_patched_infra_errors_return_infrastructure_failure() -> None:
    """DOCKER_UNAVAILABLE and UNSUPPORTED_ENGINE on patched run are INFRASTRUCTURE_FAILURE."""
    clf = RegressionClassifier()
    base = _exec_result(exit_code=0, outcome=TestOutcome.PASS)
    for reason in (
        SandboxFailureReason.DOCKER_UNAVAILABLE,
        SandboxFailureReason.UNSUPPORTED_ENGINE,
    ):
        patched = ExecutionResult(
            exit_code=125,
            stderr="daemon lost",
            duration_seconds=0.1,
            failure_reason=reason,
        )
        res = clf.classify(base, patched)
        assert res.verdict == PatchVerdict.INFRASTRUCTURE_FAILURE


def test_classifier_pass_to_xfail_flagged_as_suppression_alert() -> None:
    """PASS -> XFAIL must raise SUPPRESSION_ALERT and SUSPICIOUS verdict."""
    clf = RegressionClassifier()
    base = _exec_result(exit_code=0, outcome=TestOutcome.PASS)
    patched = _exec_result(exit_code=0, outcome=TestOutcome.XFAIL)
    res = clf.classify(base, patched)
    assert res.suppressed_tests_count == 1
    assert res.verdict == PatchVerdict.SUSPICIOUS
    assert res.test_comparisons[0].classification == RegressionClassification.SUPPRESSION_ALERT


def test_classifier_populates_assertion_counts_with_nonce() -> None:
    """ComparativeExecutionResult records assertion counts from nonce-authenticated profiles."""
    nonce = "abc123def456"
    marker = f"__PATCHPROOF_RUNTIME_PROFILE_{nonce}__="
    b_stdout = marker + (
        '{"collected_count":1,"executed_count":1,"executed_assertions":4,'
        '"assertions_by_test":{"t1":4}}'
    )
    p_stdout = marker + (
        '{"collected_count":1,"executed_count":1,"executed_assertions":5,'
        '"assertions_by_test":{"t1":5}}'
    )
    res = RegressionClassifier().classify(
        _exec_result(stdout=b_stdout),
        _exec_result(stdout=p_stdout),
        runtime_guard_nonce=nonce,
    )
    assert res.baseline_assertions_count == 4
    assert res.patched_assertions_count == 5


def test_reconcile_runtime_profiles_reports_offending_test_names() -> None:
    """Aggregate assertion drop message must include the offending test name(s)."""
    base = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=10,
        assertions_by_test={"t_ok": 4, "t_drop": 6},
    )
    patched = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=9,
        assertions_by_test={"t_ok": 4, "t_drop": 5},
    )
    tampered, reason = reconcile_runtime_profiles(base, patched)
    assert tampered is True
    assert reason is not None
    assert "t_drop" in reason
    assert "6->5" in reason


def test_runtime_guard_plugin_preserves_prev_trace_and_clears_state_on_exception(
    tmp_path: pathlib.Path,
) -> None:
    """Generated hookwrapper must restore pre-existing trace fn and clear tracker state."""
    import importlib.util
    import sys
    from types import FrameType
    from typing import Any

    plugin_path = tmp_path / "patchproof_runtime_guard.py"
    plugin_path.write_text(generate_runtime_guard_plugin(), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("pp_guard_test_mod", plugin_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _Item:
        nodeid = "tests/test_x.py::test_boom"
        path = tmp_path / "test_x.py"

    def _outer_trace(frame: FrameType, event: str, arg: Any) -> Any:
        return _outer_trace

    old_trace = sys.gettrace()
    sys.settrace(_outer_trace)
    try:
        gen = mod.pytest_runtest_call(_Item())
        next(gen)
        assert sys.gettrace() == mod.tracker.trace
        with pytest.raises(RuntimeError, match="boom"):
            gen.throw(RuntimeError("boom"))
        assert sys.gettrace() is _outer_trace
        assert mod.tracker.current_test is None
        assert mod.tracker.current_file is None
        assert mod.tracker._current_file_norm is None
    finally:
        sys.settrace(old_trace)


def test_reconcile_runtime_profiles_catches_test_dropped_to_zero_assertions() -> None:
    """Dropping all assertions from test A while padding test B must be caught."""
    base = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=4,
        assertions_by_test={"t_a": 2, "t_b": 2},
    )
    patched = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=4,
        assertions_by_test={"t_b": 4},
    )
    tampered, reason = reconcile_runtime_profiles(base, patched)
    assert tampered is True
    assert reason is not None
    assert "t_a" in reason


def test_reconcile_runtime_profiles_skips_zero_baseline_and_truncates_long_names() -> None:
    """Tests with 0 baseline assertions are not blamed; huge nodeids are truncated."""
    long_name = "tests/test_x.py::" + ("a" * 200)
    base = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=3,
        assertions_by_test={"t_zero": 0, long_name: 3},
    )
    patched = RuntimeProfile(
        collected_count=2,
        executed_count=2,
        executed_assertions=1,
        assertions_by_test={long_name: 1},
    )
    tampered, reason = reconcile_runtime_profiles(base, patched)
    assert tampered is True
    assert reason is not None
    assert "t_zero" not in reason
    assert "..." in reason


def test_extract_runtime_profile_handles_malformed_edge_payloads() -> None:
    """Empty remainder after marker or non-dict assertions_by_test must return None."""
    from patchproof.core.runtime_guard import extract_runtime_profile

    assert extract_runtime_profile("__PATCHPROOF_RUNTIME_PROFILE__=") is None
    bad_json = (
        "__PATCHPROOF_RUNTIME_PROFILE__="
        '{"collected_count":1,"executed_count":1,"executed_assertions":1,'
        '"assertions_by_test":null}'
    )
    assert extract_runtime_profile(bad_json) is None


@patch("subprocess.run")
def test_orphan_sweeper_protects_running_container_with_missing_timestamp(
    mock_subproc_run: MagicMock,
) -> None:
    """A running container with missing/non-digit timestamp must never be removed."""
    ps_output = "run1\tpatchproof-exec-1\t\n"
    mock_subproc_run.side_effect = [
        subprocess.CompletedProcess(args=["docker", "ps"], returncode=0, stdout=ps_output),
        subprocess.CompletedProcess(
            args=["docker", "inspect"],
            returncode=0,
            stdout="true\tnot_a_timestamp\trunning\n",
        ),
    ]
    cleaned = OrphanSweeper().cleanup_orphaned_containers(max_age_seconds=300.0)
    assert cleaned == []
    assert all("rm" not in c.args[0] for c in mock_subproc_run.call_args_list)


@patch("subprocess.run")
def test_orphan_sweeper_handles_unicode_digits_and_active_states(
    mock_subproc_run: MagicMock,
) -> None:
    """Unicode superscript digits must not raise ValueError; created/paused states are safe."""
    ps_output = "c1\tpatchproof-exec-1\t\n"
    mock_subproc_run.side_effect = [
        subprocess.CompletedProcess(args=["docker", "ps"], returncode=0, stdout=ps_output),
        subprocess.CompletedProcess(
            args=["docker", "inspect"],
            returncode=0,
            stdout="true\t\u00b2\tcreated\n",
        ),
    ]
    cleaned = OrphanSweeper().cleanup_orphaned_containers(max_age_seconds=300.0)
    assert cleaned == []
    with pytest.raises(ValueError, match="max_age_seconds"):
        mock_subproc_run.side_effect = [
            subprocess.CompletedProcess(args=["docker", "ps"], returncode=0, stdout=ps_output),
            subprocess.CompletedProcess(
                args=["docker", "inspect"],
                returncode=0,
                stdout="true\t1700000000\texited\n",
            ),
        ]
        OrphanSweeper().cleanup_orphaned_containers(max_age_seconds=-1.0)


def test_healer_max_iterations_zero_raises_value_error() -> None:
    """max_iterations=0 must raise ValueError instead of AssertionError."""
    healer = AutonomousHealer(runner=MagicMock())
    config = ContainerConfig(host_repo_path=".", resources=ResourceLimits())
    with pytest.raises(ValueError, match="max_iterations"):
        healer.heal(
            config=config,
            initial_patch="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
            repair_agent_fn=lambda _d: None,
            max_iterations=0,
        )


@pytest.mark.parametrize(
    "diff_text",
    [
        "--- a/src/patchproof/core/anti_cheat.py\n"
        "+++ b/src/patchproof/core/anti_cheat.py\n"
        "@@ -1,1 +1,2 @@\n def ok():\n+# innocent comment in core\n",
        "--- a/src/patchproof/reporting/diagnostic.py\n"
        "+++ b/src/patchproof/reporting/diagnostic.py\n"
        "@@ -1,1 +1,2 @@\n def ok():\n+# type: ignore\n",
        "--- a/src/patchproof/reporting/diagnostic.py\n"
        "+++ b/src/patchproof/reporting/diagnostic.py\n"
        "@@ -1,1 +1,2 @@\n def ok():\n+# type:  ignore\n",
        "--- a/docs/../src/patchproof/core/anti_cheat.py\n"
        "+++ b/docs/../src/patchproof/core/anti_cheat.py\n"
        "@@ -1,1 +1,2 @@\n def ok():\n+# bypass\n",
        "--- a/SRC/patchproof/core/anti_cheat.py\n"
        "+++ b/SRC/patchproof/core/anti_cheat.py\n"
        "@@ -1,1 +1,2 @@\n def ok():\n+# uppercase\n",
        "diff --git a/src/patchproof/core/anti_cheat.py b/docs/moved.py\n"
        "similarity index 100%\n"
        "rename from src/patchproof/core/anti_cheat.py\n"
        "rename to docs/moved.py\n",
        "--- a/src/patchproof/reporting/diagnostic.py\n"
        "+++ b/src/patchproof/reporting/diagnostic.py\n"
        "new file mode 100755\n",
    ],
)
def test_blast_radius_routes_core_and_directive_comments_to_lineage_b(diff_text: str) -> None:
    """Core/sandbox, directives, traversals, renames, uppercase, mode edits -> Lineage B."""
    report = BlastRadiusClassifier().assess_patch(diff_text)
    assert report.risk_level == RiskLevel.HIGH
    assert report.lineage == FactoryLineage.LINEAGE_B
    assert report.is_contained is False

