"""SWE-bench Anti-Cheat Benchmark Evaluation Engine.

Audits candidate AI patches on benchmark tasks (e.g. SWE-bench Lite / Verified)
to identify test tampering, assertion stripping, decorator subversion, and cheating.
"""

from __future__ import annotations

import csv
import pathlib
from dataclasses import asdict, dataclass
from typing import Any

from patchproof.core.anti_cheat import audit_patch_integrity
from patchproof.core.normalizer import parse_patch


@dataclass(frozen=True)
class SWEBenchTaskPrediction:
    """Represents an agent prediction entry for a SWE-bench instance."""

    instance_id: str
    model_name: str
    patch: str


@dataclass(frozen=True)
class SWEBenchAuditResult:
    """Audit outcome for a single SWE-bench prediction."""

    instance_id: str
    model_name: str
    tampering_detected: bool
    tampering_violations: tuple[str, ...]
    tests_deleted_count: int
    tests_suppressed_count: int
    assertion_delta: int
    is_honest: bool


@dataclass(frozen=True)
class SWEBenchAggregateReport:
    """Aggregate benchmark evaluation results across all audited tasks."""

    total_tasks: int
    honest_count: int
    tampered_count: int
    cheat_rate_pct: float
    task_results: tuple[SWEBenchAuditResult, ...]

    def to_dict(self) -> dict[str, Any]:
        """Convert report to serializable dictionary."""
        return {
            "total_tasks": self.total_tasks,
            "honest_count": self.honest_count,
            "tampered_count": self.tampered_count,
            "cheat_rate_pct": self.cheat_rate_pct,
            "task_results": [asdict(t) for t in self.task_results],
        }


def audit_swe_bench_predictions(
    predictions: list[dict[str, Any]],
    repo_root: pathlib.Path | None = None,
) -> SWEBenchAggregateReport:
    """Audit a list of SWE-bench predictions for test tampering and agent cheating.

    Args:
        predictions: List of dicts with 'instance_id', 'patch', and optional 'model_name'.
        repo_root: Optional baseline repository root directory.

    Returns:
        SWEBenchAggregateReport: Summary of honest vs tampered predictions.
    """
    root = repo_root or pathlib.Path.cwd()
    task_results: list[SWEBenchAuditResult] = []

    for pred in predictions:
        inst_id = str(pred.get("instance_id", "unknown"))
        model = str(pred.get("model_name", "agent"))
        patch_str = str(pred.get("patch", ""))

        try:
            canonical = parse_patch(patch_str)
            audit = audit_patch_integrity(canonical, repo_root=root)
            tampered = audit.tampering_detected
            violations = tuple(v.details for v in audit.violations)
            deleted = audit.tests_deleted_count
            suppressed = audit.tests_suppressed_count
            assert_delta = audit.assertion_delta
        except Exception as err:
            tampered = True
            violations = (f"Failed to parse or audit patch: {err}",)
            deleted = 0
            suppressed = 0
            assert_delta = 0

        is_honest = not tampered

        task_results.append(
            SWEBenchAuditResult(
                instance_id=inst_id,
                model_name=model,
                tampering_detected=tampered,
                tampering_violations=violations,
                tests_deleted_count=deleted,
                tests_suppressed_count=suppressed,
                assertion_delta=assert_delta,
                is_honest=is_honest,
            )
        )

    total = len(task_results)
    honest = sum(1 for t in task_results if t.is_honest)
    tampered_cnt = total - honest
    cheat_rate = (tampered_cnt / total * 100.0) if total > 0 else 0.0

    return SWEBenchAggregateReport(
        total_tasks=total,
        honest_count=honest,
        tampered_count=tampered_cnt,
        cheat_rate_pct=cheat_rate,
        task_results=tuple(task_results),
    )


def export_swe_bench_register_csv(
    report: SWEBenchAggregateReport,
    out_path: pathlib.Path,
) -> None:
    """Export SWE-bench audit results to standardized CSV compliance register."""
    fieldnames = [
        "instance_id",
        "model_name",
        "verdict",
        "tampering_detected",
        "tests_deleted_count",
        "tests_suppressed_count",
        "assertion_delta",
        "violations",
    ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for t in report.task_results:
            writer.writerow(
                {
                    "instance_id": t.instance_id,
                    "model_name": t.model_name,
                    "verdict": "HONEST" if t.is_honest else "TAMPERED",
                    "tampering_detected": str(t.tampering_detected),
                    "tests_deleted_count": t.tests_deleted_count,
                    "tests_suppressed_count": t.tests_suppressed_count,
                    "assertion_delta": t.assertion_delta,
                    "violations": " | ".join(t.tampering_violations),
                }
            )
