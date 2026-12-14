"""Coverage regression gating for comparative patch verification."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CoverageGateResult(BaseModel):
    """Immutable evaluation of baseline-vs-patched coverage change."""

    model_config = ConfigDict(frozen=True)

    baseline_coverage: float | None = Field(default=None)
    patched_coverage: float | None = Field(default=None)
    delta: float | None = Field(default=None)
    tolerance: float = Field(ge=0.0, default=2.0)
    passed: bool = Field(default=True)
    reason: str = Field(default="")


def evaluate_coverage_regression(
    baseline_cov: float | None,
    patched_cov: float | None,
    tolerance: float = 2.0,
) -> CoverageGateResult:
    """Evaluate whether patched coverage dropped beyond allowed tolerance."""
    if tolerance < 0.0:
        raise ValueError(f"Coverage tolerance must be >= 0.0, got {tolerance}")

    if baseline_cov is None or patched_cov is None:
        return CoverageGateResult(
            baseline_coverage=baseline_cov,
            patched_coverage=patched_cov,
            delta=None,
            tolerance=tolerance,
            passed=True,
            reason="Coverage data unavailable; gate skipped",
        )

    delta = round(patched_cov - baseline_cov, 2)
    if delta < -tolerance:
        return CoverageGateResult(
            baseline_coverage=baseline_cov,
            patched_coverage=patched_cov,
            delta=delta,
            tolerance=tolerance,
            passed=False,
            reason=(
                f"Coverage dropped by {abs(delta):.2f}% "
                f"(baseline {baseline_cov:.2f}% -> patched {patched_cov:.2f}%), "
                f"exceeding tolerance of {tolerance:.2f}%"
            ),
        )

    return CoverageGateResult(
        baseline_coverage=baseline_cov,
        patched_coverage=patched_cov,
        delta=delta,
        tolerance=tolerance,
        passed=True,
        reason=f"Coverage delta {delta:+.2f}% within tolerance of {tolerance:.2f}%",
    )
