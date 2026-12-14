"""Unit tests for Phase 2.3 coverage regression gating."""

from __future__ import annotations

import json

import pytest

from patchproof.core.coverage_gate import evaluate_coverage_regression
from patchproof.core.runtime_guard import MARKER_PREFIX, extract_runtime_profile
from patchproof.models.sandbox import (
    ExecutionResult,
    PatchVerdict,
    TestCaseResult,
    TestOutcome,
    TestRunReport,
)
from patchproof.sandbox.classifier import RegressionClassifier


def test_evaluate_coverage_regression_within_and_at_boundary() -> None:
    res = evaluate_coverage_regression(85.0, 83.0, tolerance=2.0)
    assert res.passed is True
    assert res.delta == -2.0

    gain = evaluate_coverage_regression(80.0, 82.5, tolerance=2.0)
    assert gain.passed is True
    assert gain.delta == 2.5


def test_evaluate_coverage_regression_exceeds_tolerance() -> None:
    res = evaluate_coverage_regression(85.0, 82.5, tolerance=2.0)
    assert res.passed is False
    assert res.delta == -2.5
    assert "exceeding tolerance" in res.reason


def test_evaluate_coverage_regression_missing_data_skips() -> None:
    res = evaluate_coverage_regression(None, 80.0, tolerance=2.0)
    assert res.passed is True
    assert res.delta is None


def test_evaluate_coverage_regression_negative_tolerance_raises() -> None:
    with pytest.raises(ValueError, match="Coverage tolerance"):
        evaluate_coverage_regression(80.0, 80.0, tolerance=-0.5)


def test_extract_runtime_profile_decodes_coverage_percent() -> None:
    payload = {
        "collected_count": 2,
        "executed_count": 2,
        "executed_assertions": 4,
        "assertions_by_test": {"t1": 2, "t2": 2},
        "coverage_percent": 91.25,
    }
    stdout = f"output\n{MARKER_PREFIX}{json.dumps(payload)}\n"
    prof = extract_runtime_profile(stdout)
    assert prof is not None
    assert prof.coverage_percent == 91.25


def _make_exec_result(cov: float) -> ExecutionResult:
    payload = {
        "collected_count": 1,
        "executed_count": 1,
        "executed_assertions": 2,
        "assertions_by_test": {"test_a": 2},
        "coverage_percent": cov,
    }
    report = TestRunReport(
        test_cases=(TestCaseResult(name="test_a", outcome=TestOutcome.PASS, duration_seconds=0.1),),
        exit_code=0,
        duration_seconds=0.1,
        total_collected=1,
    )
    return ExecutionResult(
        exit_code=0,
        stdout=f"{MARKER_PREFIX}{json.dumps(payload)}\n",
        stderr="",
        duration_seconds=0.1,
        test_report=report,
    )


def test_classifier_rejects_on_coverage_drop_beyond_tolerance() -> None:
    classifier = RegressionClassifier()
    res = classifier.classify(
        _make_exec_result(90.0),
        _make_exec_result(85.0),
        coverage_tolerance=2.0,
    )
    assert res.verdict == PatchVerdict.REJECTED
    assert res.coverage_regression_detected is True
    assert res.baseline_coverage_percent == 90.0
    assert res.patched_coverage_percent == 85.0
    assert res.coverage_delta == -5.0


def test_classifier_accepts_when_coverage_within_tolerance() -> None:
    classifier = RegressionClassifier()
    res = classifier.classify(
        _make_exec_result(90.0),
        _make_exec_result(89.0),
        coverage_tolerance=2.0,
    )
    assert res.verdict == PatchVerdict.ACCEPTED
    assert res.coverage_regression_detected is False
    assert res.coverage_delta == -1.0
