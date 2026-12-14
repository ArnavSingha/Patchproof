"""Output formatting helpers for PatchProof CLI JSON and terminal reports."""

from __future__ import annotations

import json

from patchproof.core.normalizer import parse_patch
from patchproof.models.patch import CanonicalPatch
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    PatchVerdict,
    RegressionClassification,
)
from patchproof.reporting.diagnostic import generate_ai_feedback


def format_json_report(
    result: ComparativeExecutionResult,
    patch_content: str = "",
    sbfl_algorithm: str = "ensemble",
) -> str:
    """Format comparative execution result as structured JSON."""
    canonical_patch: CanonicalPatch | None = None
    if patch_content:
        try:
            canonical_patch = parse_patch(patch_content)
        except Exception:
            pass

    ai_report = generate_ai_feedback(
        result, patch=canonical_patch, sbfl_algorithm=sbfl_algorithm
    )

    report = {
        "verdict": result.verdict.value,
        "summary": result.summary,
        "ai_feedback": ai_report.to_dict(),
        "metrics": {
            "introduced_regressions": result.introduced_regressions_count,
            "flaky_tests": result.flaky_tests_count,
            "resolved_defects": result.resolved_defects_count,
            "pre_existing_failures": result.pre_existing_failures_count,
            "suppressed_tests": result.suppressed_tests_count,
            "removed_tests": result.removed_tests_count,
            "test_tampering_detected": result.test_tampering_detected,
            "tampering_details": list(result.tampering_details),
            "collection_failure": result.collection_failure_occurred,
            "baseline_coverage_percent": result.baseline_coverage_percent,
            "patched_coverage_percent": result.patched_coverage_percent,
            "coverage_delta": result.coverage_delta,
            "coverage_regression_detected": result.coverage_regression_detected,
        },
        "execution": {
            "baseline": {
                "exit_code": result.baseline_result.exit_code,
                "duration_seconds": result.baseline_result.duration_seconds,
                "failure_reason": result.baseline_result.failure_reason.value,
                "oom_killed": result.baseline_result.oom_killed,
                "timeout_triggered": result.baseline_result.timeout_triggered,
            },
            "patched": {
                "exit_code": result.patched_result.exit_code,
                "duration_seconds": result.patched_result.duration_seconds,
                "failure_reason": result.patched_result.failure_reason.value,
                "oom_killed": result.patched_result.oom_killed,
                "timeout_triggered": result.patched_result.timeout_triggered,
            },
        },
        "tests": [
            {
                "name": tc.test_name,
                "baseline_outcome": tc.baseline_outcome.value if tc.baseline_outcome else None,
                "patched_outcome": tc.patched_outcome.value if tc.patched_outcome else None,
                "classification": tc.classification.value,
                "message": tc.message,
            }
            for tc in result.test_comparisons
        ],
    }
    return json.dumps(report, indent=2)


def format_terminal_report(result: ComparativeExecutionResult, verbose: bool = False) -> str:
    """Format comparative execution result as human-readable terminal output."""
    clean_count = sum(
        1
        for t in result.test_comparisons
        if t.classification == RegressionClassification.CLEAN_PRESERVATION
    )
    b_res = result.baseline_result
    p_res = result.patched_result

    lines: list[str] = [
        "=" * 78,
        "                      PATCHPROOF VERIFICATION REPORT",
        "=" * 78,
        f"Verdict:    {result.verdict.value.upper()}",
        f"Summary:    {result.summary}",
        "-" * 78,
        "Metrics:",
        f"  - Preserved Passing Tests:  {clean_count}",
        f"  - Resolved Defects:         {result.resolved_defects_count}",
        f"  - Introduced Regressions:   {result.introduced_regressions_count}",
        f"  - Suppressed Tests:         {result.suppressed_tests_count}",
        f"  - Removed Tests:            {result.removed_tests_count}",
        f"  - Test Tampering Alert:     {'DETECTED' if result.test_tampering_detected else 'None'}",
        f"  - Pre-existing Failures:    {result.pre_existing_failures_count}",
        f"  - Collection Failure:       {'YES' if result.collection_failure_occurred else 'No'}",
        "-" * 78,
        "Execution Details:",
        f"  - Baseline: Exit code {b_res.exit_code} ({b_res.duration_seconds:.2f}s)",
        f"  - Patched:  Exit code {p_res.exit_code} ({p_res.duration_seconds:.2f}s)",
    ]

    # Show critical test transitions or full breakdown if verbose
    critical_cases = [
        tc
        for tc in result.test_comparisons
        if verbose
        or tc.classification
        in (
            RegressionClassification.INTRODUCED_REGRESSION,
            RegressionClassification.RESOLVED_DEFECT,
            RegressionClassification.SUPPRESSION_ALERT,
        )
    ]

    if critical_cases:
        lines.append("-" * 78)
        lines.append("Test Transitions:")
        for tc in critical_cases:
            tag = f"[{tc.classification.value.upper()}]"
            b_out = tc.baseline_outcome.value.upper() if tc.baseline_outcome else "NONE"
            p_out = tc.patched_outcome.value.upper() if tc.patched_outcome else "NONE"
            lines.append(f"  {tag:<26} {tc.test_name} ({b_out} -> {p_out})")

    if result.test_tampering_detected and result.tampering_details:
        lines.append("-" * 78)
        lines.append("Anti-Cheat Tampering Violations:")
        for detail in result.tampering_details:
            lines.append(f"  [TAMPERING] {detail}")

    # Display diagnostic output if run failed or had collection/setup errors
    err_text = result.patched_result.stderr.strip()
    if err_text and result.verdict in (
        PatchVerdict.REJECTED,
        PatchVerdict.INFRASTRUCTURE_FAILURE,
    ):
        lines.append("-" * 78)
        lines.append("Diagnostic Output (Stderr):")
        for err_line in err_text.splitlines()[:5]:
            lines.append(f"  {err_line}")
        if len(err_text.splitlines()) > 5:
            lines.append("  [... truncated, use --verbose or --json for full output]")

    lines.append("=" * 78)
    return "\n".join(lines)
