#!/usr/bin/env python3
"""Independent Agent Evaluation & Performance Intelligence Engine (TASK-006 Phase 1).

Strictly read-only, deterministic evaluation over structured execution records
and independent verification/review evidence. Zero LLM calls, zero automatic
agent routing, zero policy mutations, and zero writes to source records.

Key methodology guarantees:
  - Binary proportions use Wilson 95% confidence intervals (never applied to
    continuous metrics such as latency, cost, or correction cycles).
  - Continuous metrics use descriptive statistics (mean, median, p95, min, max)
    plus deterministic seeded bootstrap 95% intervals for the mean.
  - Missing denominators return None (null in JSON), never 0.0.
  - Dependent/clustered observations within the same run_id are surfaced
    explicitly via unique_clusters and clustered_observations_warning.
  - n < min_sample_warning (default 20, configurable) emits an operational
    warning only — not a claim of statistical significance or unreliability.
  - Deduplicates identical records by (run_id, task_id) and safely rejects
    conflicting duplicate records without silently choosing a winner.
  - Missing evidence is never coerced to success; false-pass contradictions
    and invalid self-reviews are explicitly detected and excluded from passes.
  - Task complexity (S/M/L) is deterministic and versioned from objective
    attributes only (never agent self-reports).
  - Actual cost is reported only when authoritative usage/billing evidence is
    present; otherwise reported as unavailable (None).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

EVALUATOR_VERSION = "1.1.0"
METRIC_DEFINITION_VERSION = "1.1.0"
COMPLEXITY_CLASSIFIER_VERSION = "1.0.0"
DEFAULT_MIN_SAMPLE_WARNING = 20
DEFAULT_MIN_CLUSTERS_FOR_CI = 5
DEFAULT_BOOTSTRAP_RESAMPLES = 400
DEFAULT_BOOTSTRAP_SEED = 42
_WILSON_Z_95 = 1.959963984540054


# ---------------------------------------------------------------------------
# Statistical helpers
# ---------------------------------------------------------------------------

def wilson_ci_95(numerator: int, denominator: int) -> tuple[float | None, float | None]:
    """Compute Wilson score 95% confidence interval for a binary proportion.

    Returns (None, None) when denominator <= 0. Strictly for binary proportions.
    """
    if denominator <= 0:
        return None, None
    p = max(0.0, min(1.0, numerator / denominator))
    n = float(denominator)
    z = _WILSON_Z_95
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return round(max(0.0, center - margin), 6), round(min(1.0, center + margin), 6)


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 6)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    frac = rank - lo
    return round(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]), 6)


def bootstrap_mean_ci_95(
    values: list[float],
    *,
    resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> tuple[float | None, float | None]:
    """Deterministic seeded percentile bootstrap 95% CI for a continuous mean."""
    n = len(values)
    if n == 0:
        return None, None
    if n == 1:
        val = round(values[0], 6)
        return val, val
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(max(50, resamples)):
        sample_sum = 0.0
        for _ in range(n):
            sample_sum += values[rng.randrange(n)]
        means.append(sample_sum / n)
    means.sort()
    return _percentile(means, 2.5), _percentile(means, 97.5)


def cluster_bootstrap_proportion_ci_95(
    cluster_outcomes: dict[str, list[int]],
    *,
    min_clusters_for_ci: int = DEFAULT_MIN_CLUSTERS_FOR_CI,
    resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """Cluster bootstrap 95% CI resampling whole clusters with replacement.

    Returns null bounds with status='insufficient_clusters' when fewer than
    min_clusters_for_ci distinct clusters are available (never manufactures CIs).
    """
    cluster_ids = sorted(cid for cid, vals in cluster_outcomes.items() if vals)
    n_clusters = len(cluster_ids)
    if n_clusters == 0:
        return {
            "status": "no_data",
            "unique_clusters": 0,
            "min_clusters_for_ci": min_clusters_for_ci,
            "cluster_bootstrap_ci_95_low": None,
            "cluster_bootstrap_ci_95_high": None,
            "assumptions": "No observations available.",
        }
    if n_clusters < min_clusters_for_ci:
        return {
            "status": "insufficient_clusters",
            "unique_clusters": n_clusters,
            "min_clusters_for_ci": min_clusters_for_ci,
            "cluster_bootstrap_ci_95_low": None,
            "cluster_bootstrap_ci_95_high": None,
            "assumptions": (
                "Wilson 95% CI assumes independent Bernoulli trials. "
                f"Fewer than {min_clusters_for_ci} clusters observed; cluster-bootstrap CI "
                "is withheld to avoid manufacturing intervals from insufficient evidence."
            ),
        }

    rng = random.Random(seed)
    boot_rates: list[float] = []
    for _ in range(max(50, resamples)):
        num = 0
        den = 0
        for _ in range(n_clusters):
            cid = cluster_ids[rng.randrange(n_clusters)]
            vals = cluster_outcomes[cid]
            num += sum(vals)
            den += len(vals)
        if den > 0:
            boot_rates.append(num / den)
    boot_rates.sort()
    return {
        "status": "sufficient_clusters",
        "unique_clusters": n_clusters,
        "min_clusters_for_ci": min_clusters_for_ci,
        "cluster_bootstrap_ci_95_low": _percentile(boot_rates, 2.5),
        "cluster_bootstrap_ci_95_high": _percentile(boot_rates, 97.5),
        "assumptions": (
            "Wilson 95% CI assumes independent Bernoulli trials. Cluster bootstrap resamples "
            "whole clusters with replacement to reflect intra-cluster correlation."
        ),
    }


def proportion_metric(
    *,
    numerator: int,
    denominator: int,
    exclusions: int = 0,
    missing_evidence: int = 0,
    unique_clusters: int = 0,
    min_sample_warning: int = DEFAULT_MIN_SAMPLE_WARNING,
    cluster_analysis: dict[str, Any] | None = None,
    provenance: str = "",
) -> dict[str, Any]:
    """Build a structured binary proportion metric with Wilson 95% CI."""
    value: float | None = round(numerator / denominator, 6) if denominator > 0 else None
    ci_low, ci_high = wilson_ci_95(numerator, denominator)
    clustered = denominator > unique_clusters > 0
    out: dict[str, Any] = {
        "kind": "binary_proportion",
        "value": value,
        "numerator": numerator,
        "denominator": denominator,
        "exclusions": exclusions,
        "missing_evidence": missing_evidence,
        "ci_95_low": ci_low,
        "ci_95_high": ci_high,
        "ci_method": "wilson_95" if denominator > 0 else None,
        "unique_clusters": unique_clusters,
        "clustered_observations_warning": clustered,
        "operational_small_sample_warning": (
            0 < denominator < min_sample_warning
        ),
        "min_sample_warning_threshold": min_sample_warning,
        "provenance": provenance,
    }
    if cluster_analysis is not None:
        out["cluster_analysis"] = cluster_analysis
    return out


def continuous_metric(
    *,
    values: list[float],
    exclusions: int = 0,
    missing_evidence: int = 0,
    unique_clusters: int = 0,
    min_sample_warning: int = DEFAULT_MIN_SAMPLE_WARNING,
    bootstrap_resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    bootstrap_seed: int = DEFAULT_BOOTSTRAP_SEED,
    provenance: str = "",
) -> dict[str, Any]:
    """Build a structured continuous metric using descriptive stats + bootstrap CI."""
    n = len(values)
    sorted_vals = sorted(values)
    mean_val = round(sum(values) / n, 6) if n > 0 else None
    ci_low, ci_high = bootstrap_mean_ci_95(
        values,
        resamples=bootstrap_resamples,
        seed=bootstrap_seed,
    )
    clustered = n > unique_clusters > 0
    return {
        "kind": "continuous",
        "count": n,
        "mean": mean_val,
        "median": _percentile(sorted_vals, 50.0),
        "p95": _percentile(sorted_vals, 95.0),
        "min": round(sorted_vals[0], 6) if n > 0 else None,
        "max": round(sorted_vals[-1], 6) if n > 0 else None,
        "bootstrap_ci_95_low": ci_low,
        "bootstrap_ci_95_high": ci_high,
        "ci_method": "bootstrap_mean_95" if n > 0 else None,
        "exclusions": exclusions,
        "missing_evidence": missing_evidence,
        "unique_clusters": unique_clusters,
        "clustered_observations_warning": clustered,
        "operational_small_sample_warning": (0 < n < min_sample_warning),
        "min_sample_warning_threshold": min_sample_warning,
        "provenance": provenance,
    }


# ---------------------------------------------------------------------------
# Deterministic, versioned S/M/L complexity & category classifier
# ---------------------------------------------------------------------------

_HIGH_RISK_TOKENS: tuple[str, ...] = (
    "security",
    "sandbox",
    "docker",
    "crypto",
    "auth",
    "process_safety",
    "parallel_orchestrator",
    "opencode_harness",
    "collaboration_engine",
    "lock",
)


@dataclass(frozen=True)
class ComplexityClassification:
    """Deterministic complexity classification derived from objective task features."""

    tier: str
    category: str
    classifier_version: str
    features: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "category": self.category,
            "classifier_version": self.classifier_version,
            "features": dict(self.features),
        }


def classify_complexity(
    *,
    allow_files: list[str],
    depends_on: list[str] | None = None,
    tests: list[str] | None = None,
    category_override: str | None = None,
) -> ComplexityClassification:
    """Classify task complexity (S/M/L) strictly from objective contract features.

    Never uses agent self-reported complexity labels.
    """
    deps = list(depends_on) if depends_on is not None else []
    test_list = list(tests) if tests is not None else []
    norm_files = [f.replace("\\", "/").lower() for f in allow_files]

    docs_only = bool(norm_files) and all(f.endswith((".md", ".txt", ".rst")) for f in norm_files)
    touches_high_risk = any(tok in f for f in norm_files for tok in _HIGH_RISK_TOKENS)

    if category_override is not None:
        category = category_override
    elif not norm_files:
        category = "unknown"
    elif docs_only:
        category = "docs"
    elif touches_high_risk:
        category = "security_or_infra"
    elif all("test" in f for f in norm_files):
        category = "test"
    else:
        category = "code"

    file_count = len(norm_files)
    dep_count = len(deps)
    test_count = len(test_list)

    if not norm_files:
        tier = "unknown"
    elif touches_high_risk or file_count >= 5:
        tier = "L"
    elif docs_only or (file_count == 1 and dep_count <= 1):
        tier = "S"
    else:
        tier = "M"

    return ComplexityClassification(
        tier=tier,
        category=category,
        classifier_version=COMPLEXITY_CLASSIFIER_VERSION,
        features={
            "allow_file_count": file_count,
            "dependency_count": dep_count,
            "test_target_count": test_count,
            "docs_only": docs_only,
            "touches_high_risk_path": touches_high_risk,
        },
    )


# ---------------------------------------------------------------------------
# Read-only ingestion, SHA-256 provenance & safe deduplication
# ---------------------------------------------------------------------------

def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_record_fingerprint(rec: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(rec, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _is_valid_cost(rec: dict[str, Any]) -> float | None:
    """Return actual cost_usd only when authoritative billing/usage evidence exists."""
    raw_cost = rec.get("cost_usd")
    cost_source = rec.get("cost_source")
    if raw_cost is None or not isinstance(cost_source, str) or not cost_source.strip():
        return None
    if cost_source.strip().lower() in ("estimate", "estimated", "guessed", "self_report"):
        return None
    if isinstance(raw_cost, bool):
        return None
    try:
        val = float(raw_cost)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val < 0.0:
        return None
    return val


def _load_reviews(
    review_paths: list[pathlib.Path],
    sources: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], int, int]:
    """Load independent review verdicts; return (map, corrupted_count, self_review_count)."""
    verdicts: dict[tuple[str, str], dict[str, Any]] = {}
    corrupted = 0
    self_reviews = 0
    for path in review_paths:
        if not path.is_file():
            sources.append({"path": str(path), "kind": "reviews", "status": "missing"})
            continue
        sha = _sha256_file(path)
        sources.append({"path": str(path), "kind": "reviews", "sha256": sha, "status": "loaded"})
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            corrupted += 1
            continue
        items = data.get("reviews", data) if isinstance(data, dict) else data
        if not isinstance(items, list):
            corrupted += 1
            continue
        for item in items:
            if not isinstance(item, dict):
                corrupted += 1
                continue
            run_id = item.get("run_id")
            task_id = item.get("task_id")
            reviewer = item.get("reviewer")
            implementer = item.get("implementer")
            verdict = item.get("verdict")
            if (
                not isinstance(run_id, str)
                or not isinstance(task_id, str)
                or not isinstance(reviewer, str)
                or not isinstance(verdict, str)
            ):
                corrupted += 1
                continue
            if (
                isinstance(implementer, str)
                and implementer.strip()
                and reviewer.strip().lower() == implementer.strip().lower()
            ):
                self_reviews += 1
                verdicts[(run_id, task_id)] = {
                    **item,
                    "invalid_self_review": True,
                }
                continue
            verdicts[(run_id, task_id)] = {
                **item,
                "invalid_self_review": False,
            }
    return verdicts, corrupted, self_reviews


def _evaluate_group(
    tasks: list[dict[str, Any]],
    *,
    min_sample_warning: int,
    min_clusters_for_ci: int = DEFAULT_MIN_CLUSTERS_FOR_CI,
    bootstrap_resamples: int,
    bootstrap_seed: int,
    group_label: str,
) -> dict[str, Any]:
    """Compute all required metrics for a set of deduplicated task entries."""
    clusters = len({t["cluster_id"] for t in tasks if t.get("cluster_id")})

    valid_exec: list[dict[str, Any]] = []
    missing_exec = 0
    invalid_claims = 0
    false_pass_incidents = 0
    corrupted = 0
    conflicting = 0
    first_pass_num = 0
    final_verified_num = 0
    attempt_pass_num = 0
    attempt_denom = 0
    regression_num = 0
    regression_denom = 0
    reviewer_reject_num = 0
    reviewer_denom = 0
    invalid_self_reviews = 0
    quota_num = 0
    quota_denom = 0
    correction_cycles_vals: list[float] = []
    latency_vals: list[float] = []
    cost_total = 0.0
    cost_records_present = 0
    cost_missing = 0
    final_cluster_outcomes: dict[str, list[int]] = defaultdict(list)

    for item in tasks:
        status = item["evidence_status"]
        if status == "corrupted":
            corrupted += 1
            continue
        if status == "conflicting_duplicate":
            conflicting += 1
            continue
        if status == "missing_evidence":
            missing_exec += 1
            if item.get("state") == "DEFERRED_QUOTA":
                quota_denom += 1
                quota_num += 1
            continue

        rec = item["record"]
        exit_code = item["exit_code"]
        verification_status = rec.get("verification_status")
        claimed_status = rec.get("status")
        opencode_rc = rec.get("opencode_returncode")
        review = item.get("review")
        cid = str(item.get("cluster_id") or item.get("run_id") or "unknown")
        attempt_history: list[dict[str, Any]] = item.get("attempt_history", [])

        # False-pass detection: contradiction between claim/exit_code and authoritative evidence.
        claims_pass = claimed_status == "passed" or exit_code == 0
        contradicted = (
            (opencode_rc is not None and opencode_rc != 0)
            or (verification_status is not None and verification_status != "passed")
            or (
                isinstance(review, dict)
                and not review.get("invalid_self_review")
                and str(review.get("verdict", "")).upper() in ("REJECTED", "FALSE_PASS")
            )
        )
        if claims_pass and contradicted:
            false_pass_incidents += 1
            invalid_claims += 1
        elif claims_pass and verification_status is None:
            # Missing verification_status cannot count as independently verified success.
            invalid_claims += 1

        valid_exec.append(item)
        quota_denom += 1
        if exit_code == 3 or item.get("state") == "DEFERRED_QUOTA":
            quota_num += 1

        # Independent review verdict handling (exclude self-reviews).
        review_rejected = False
        if isinstance(review, dict):
            if review.get("invalid_self_review"):
                invalid_self_reviews += 1
            else:
                verdict_upper = str(review.get("verdict", "")).upper()
                if verdict_upper in ("APPROVED", "PASS", "CHANGES_REQUESTED", "REJECTED"):
                    reviewer_denom += 1
                    if verdict_upper in ("CHANGES_REQUESTED", "REJECTED"):
                        reviewer_reject_num += 1
                        review_rejected = True

        # Check regression evidence if present.
        if isinstance(rec.get("regression_detected"), bool):
            regression_denom += 1
            if rec["regression_detected"]:
                regression_num += 1

        # Track attempt-level success across retry history (when multiple attempts exist).
        if attempt_history:
            for att in attempt_history:
                att_ec = att.get("exit_code")
                att_vs = att.get("verification_status")
                att_orc = att.get("opencode_returncode")
                if isinstance(att_ec, int) and not isinstance(att_ec, bool):
                    attempt_denom += 1
                    if att_ec == 0 and att_vs == "passed" and (att_orc is None or att_orc == 0):
                        attempt_pass_num += 1
            first_att = attempt_history[0]
            first_ok = (
                first_att.get("exit_code") == 0
                and first_att.get("verification_status") == "passed"
                and (first_att.get("opencode_returncode") in (None, 0))
                and not review_rejected
            )
            attempts_int: int | None = len(attempt_history)
        else:
            raw_attempts = rec.get("attempts")
            attempts_int = None
            if (
                isinstance(raw_attempts, int)
                and not isinstance(raw_attempts, bool)
                and raw_attempts > 0
            ):
                attempts_int = raw_attempts
            first_ok = (
                exit_code == 0
                and verification_status == "passed"
                and (opencode_rc is None or opencode_rc == 0)
                and not review_rejected
                and attempts_int == 1
            )

        # Independently verified final pass.
        verified_pass = (
            exit_code == 0
            and verification_status == "passed"
            and (opencode_rc is None or opencode_rc == 0)
            and not review_rejected
        )
        final_cluster_outcomes[cid].append(1 if verified_pass else 0)

        if verified_pass:
            final_verified_num += 1
        if first_ok:
            first_pass_num += 1
        if attempts_int is not None:
            correction_cycles_vals.append(float(attempts_int - 1))

        raw_dur = rec.get("duration_s")
        if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool):
            dur_val = float(raw_dur)
            if math.isfinite(dur_val) and dur_val >= 0.0:
                latency_vals.append(dur_val)

        cost_val = _is_valid_cost(rec)
        if cost_val is not None:
            cost_total += cost_val
            cost_records_present += 1
        else:
            cost_missing += 1

    exec_denom = len(valid_exec)
    final_cluster_analysis = cluster_bootstrap_proportion_ci_95(
        final_cluster_outcomes,
        min_clusters_for_ci=min_clusters_for_ci,
        resamples=bootstrap_resamples,
        seed=bootstrap_seed,
    )
    cost_per_verified: float | None = None
    cost_status = "unavailable"
    if cost_records_present > 0 and final_verified_num > 0:
        cost_per_verified = round(cost_total / final_verified_num, 6)
        cost_status = "authoritative" if cost_missing == 0 else "partial_authoritative"

    return {
        "group": group_label,
        "first_pass_success_rate": proportion_metric(
            numerator=first_pass_num,
            denominator=exec_denom,
            exclusions=corrupted + conflicting,
            missing_evidence=missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            provenance="task-level earliest attempt (exit==0, verification=='passed')",
        ),
        "final_verified_success_rate": proportion_metric(
            numerator=final_verified_num,
            denominator=exec_denom,
            exclusions=corrupted + conflicting,
            missing_evidence=missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            cluster_analysis=final_cluster_analysis,
            provenance="task-level latest attempt + independent reviews.json",
        ),
        "attempt_success_rate": proportion_metric(
            numerator=attempt_pass_num,
            denominator=attempt_denom,
            exclusions=corrupted + conflicting,
            missing_evidence=missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            provenance="attempt-level across preserved retry histories",
        ),
        "regression_rate": proportion_metric(
            numerator=regression_num,
            denominator=regression_denom,
            exclusions=corrupted + conflicting,
            missing_evidence=exec_denom - regression_denom + missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            provenance="execution_records.regression_detected (bool)",
        ),
        "reviewer_rejection_rate": proportion_metric(
            numerator=reviewer_reject_num,
            denominator=reviewer_denom,
            exclusions=invalid_self_reviews + corrupted + conflicting,
            missing_evidence=max(0, exec_denom - reviewer_denom),
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            provenance="independent reviews.json (non-self verdicts only)",
        ),
        "quota_failure_rate": proportion_metric(
            numerator=quota_num,
            denominator=quota_denom,
            exclusions=corrupted + conflicting,
            missing_evidence=max(0, missing_exec - (quota_denom - exec_denom)),
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            provenance="execution_records.exit_code==3 + states.DEFERRED_QUOTA",
        ),
        "correction_cycles": continuous_metric(
            values=correction_cycles_vals,
            exclusions=corrupted + conflicting,
            missing_evidence=max(0, exec_denom - len(correction_cycles_vals)) + missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            bootstrap_resamples=bootstrap_resamples,
            bootstrap_seed=bootstrap_seed,
            provenance="execution_records.attempts - 1",
        ),
        "execution_latency_s": continuous_metric(
            values=latency_vals,
            exclusions=corrupted + conflicting,
            missing_evidence=max(0, exec_denom - len(latency_vals)) + missing_exec,
            unique_clusters=clusters,
            min_sample_warning=min_sample_warning,
            bootstrap_resamples=bootstrap_resamples,
            bootstrap_seed=bootstrap_seed,
            provenance="execution_records.duration_s",
        ),
        "cost_per_verified_task_usd": {
            "status": cost_status,
            "value": cost_per_verified,
            "total_authoritative_cost_usd": (
                round(cost_total, 6) if cost_records_present > 0 else None
            ),
            "verified_tasks": final_verified_num,
            "records_with_cost": cost_records_present,
            "missing_cost_records": cost_missing,
            "provenance": "execution_records.cost_usd with non-estimated cost_source",
        },
        "integrity_counts": {
            "missing_evidence_count": missing_exec,
            "corrupted_records_count": corrupted,
            "conflicting_records_count": conflicting,
            "invalid_claim_count": invalid_claims,
            "false_pass_incidents": false_pass_incidents,
            "invalid_self_review_count": invalid_self_reviews,
        },
    }


def compare_agent_profiles(
    profile_a: dict[str, Any],
    profile_b: dict[str, Any],
) -> dict[str, Any]:
    """Compare two agent capability profiles only when strata match exactly."""
    strata_keys = (
        "task_category",
        "complexity_tier",
        "verification_mode",
        "model_version",
    )
    mismatches = [
        k for k in strata_keys if profile_a.get(k) != profile_b.get(k)
    ]
    if mismatches:
        return {
            "comparison_status": "incomparable_strata",
            "mismatched_dimensions": mismatches,
            "ranking_emitted": False,
            "reason": (
                f"Refusing to rank profiles across mismatched strata: {', '.join(mismatches)}."
            ),
        }
    return {
        "comparison_status": "comparable",
        "mismatched_dimensions": [],
        "ranking_emitted": False,
        "advisory_only": True,
        "profile_a": profile_a,
        "profile_b": profile_b,
    }


def evaluate_runs(
    summary_paths: list[pathlib.Path],
    *,
    review_paths: list[pathlib.Path] | None = None,
    min_sample_warning: int = DEFAULT_MIN_SAMPLE_WARNING,
    min_clusters_for_ci: int = DEFAULT_MIN_CLUSTERS_FOR_CI,
    bootstrap_resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    bootstrap_seed: int = DEFAULT_BOOTSTRAP_SEED,
    generated_at_utc: str | None = None,
) -> dict[str, Any]:
    """Evaluate one or more run_summary.json files strictly read-only."""
    sources: list[dict[str, Any]] = []
    source_run_ids: set[str] = set()
    reviews, review_corrupted, review_self_count = _load_reviews(
        list(review_paths) if review_paths else [],
        sources,
    )

    seen_attempt_fps: dict[tuple[str, str, int], str] = {}
    attempt_buckets: dict[tuple[str, str], dict[int, dict[str, Any]]] = defaultdict(dict)
    task_meta: dict[tuple[str, str], dict[str, Any]] = {}
    conflicting_tasks: set[tuple[str, str]] = set()
    corrupted_count = review_corrupted
    duplicate_count = 0
    conflicting_count = 0
    parallel_runs: list[dict[str, Any]] = []
    sequential_runs: list[dict[str, Any]] = []

    for path in summary_paths:
        if not path.is_file():
            sources.append({"path": str(path), "kind": "run_summary", "status": "missing"})
            corrupted_count += 1
            continue
        sha = _sha256_file(path)
        sources.append(
            {"path": str(path), "kind": "run_summary", "sha256": sha, "status": "loaded"}
        )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            corrupted_count += 1
            continue
        if not isinstance(data, dict):
            corrupted_count += 1
            continue

        run_id = data.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            corrupted_count += 1
            continue
        source_run_ids.add(run_id)
        cluster_id = str(
            data.get("cluster_id")
            or data.get("project_id")
            or data.get("task_family")
            or run_id
        )

        max_workers = int(data.get("max_workers_configured", 1) or 1)
        if max_workers > 1:
            parallel_runs.append(data)
        else:
            sequential_runs.append(data)

        states = data.get("states", {})
        records = data.get("execution_records", {})
        attempt_records = data.get("attempt_records", {})
        if not isinstance(states, dict) or not isinstance(records, dict):
            corrupted_count += 1
            continue
        if not isinstance(attempt_records, dict):
            attempt_records = {}

        all_task_ids = sorted(
            set(states.keys()) | set(records.keys()) | set(attempt_records.keys())
        )
        for tid in all_task_ids:
            key = (run_id, tid)
            state_val = states.get(tid)
            task_meta.setdefault(key, {"state": state_val, "cluster_id": cluster_id})

            # Support explicit retry lists (attempt_records or list in execution_records).
            raw_list = attempt_records.get(tid)
            if raw_list is None and isinstance(records.get(tid), list):
                raw_list = records.get(tid)

            if isinstance(raw_list, list) and raw_list:
                for pos, att in enumerate(raw_list, start=1):
                    if not isinstance(att, dict):
                        corrupted_count += 1
                        continue
                    att_idx = att.get("attempt_id", att.get("attempt", pos))
                    if isinstance(att_idx, bool) or not isinstance(att_idx, int) or att_idx <= 0:
                        att_idx = pos
                    akey = (run_id, tid, att_idx)
                    fp = _canonical_record_fingerprint({"attempt": att_idx, "record": att})
                    if akey in seen_attempt_fps:
                        if seen_attempt_fps[akey] == fp:
                            duplicate_count += 1
                            continue
                        conflicting_count += 1
                        conflicting_tasks.add(key)
                        continue
                    seen_attempt_fps[akey] = fp
                    attempt_buckets[key][att_idx] = att
                continue

            rec = records.get(tid)
            att_idx = 1
            if isinstance(rec, dict):
                raw_ai = rec.get("attempt_id", rec.get("attempt"))
                if isinstance(raw_ai, int) and not isinstance(raw_ai, bool) and raw_ai > 0:
                    att_idx = raw_ai
            akey = (run_id, tid, att_idx)
            fp = _canonical_record_fingerprint({"state": state_val, "record": rec})
            if akey in seen_attempt_fps:
                if seen_attempt_fps[akey] == fp:
                    duplicate_count += 1
                    continue
                conflicting_count += 1
                conflicting_tasks.add(key)
                continue
            seen_attempt_fps[akey] = fp
            attempt_buckets[key][att_idx] = rec if isinstance(rec, dict) else {}

    deduped_tasks: dict[tuple[str, str], dict[str, Any]] = {}
    for key in sorted(task_meta.keys()):
        run_id, tid = key
        meta = task_meta[key]
        if key in conflicting_tasks:
            deduped_tasks[key] = {
                "run_id": run_id,
                "cluster_id": meta["cluster_id"],
                "task_id": tid,
                "state": meta["state"],
                "record": {},
                "attempt_history": [],
                "exit_code": None,
                "evidence_status": "conflicting_duplicate",
                "classification": classify_complexity(allow_files=[]).to_dict(),
                "review": reviews.get(key),
            }
            continue

        hist_map = attempt_buckets.get(key, {})
        history = [hist_map[i] for i in sorted(hist_map.keys())]
        latest_rec = history[-1] if history else {}
        if not latest_rec or "exit_code" not in latest_rec or latest_rec["exit_code"] is None:
            evidence_status = "missing_evidence"
            exit_code = None
        else:
            raw_ec = latest_rec["exit_code"]
            if isinstance(raw_ec, bool) or not isinstance(raw_ec, int):
                evidence_status = "corrupted"
                exit_code = None
            else:
                evidence_status = "valid"
                exit_code = raw_ec

        allow_list = latest_rec.get("changed_files", [])
        if not isinstance(allow_list, list):
            allow_list = []
        cls_info = classify_complexity(allow_files=[str(x) for x in allow_list])
        deduped_tasks[key] = {
            "run_id": run_id,
            "cluster_id": meta["cluster_id"],
            "task_id": tid,
            "state": meta["state"],
            "record": latest_rec,
            "attempt_history": history if len(history) > 1 else [],
            "exit_code": exit_code,
            "evidence_status": evidence_status,
            "classification": cls_info.to_dict(),
            "review": reviews.get(key),
        }

    all_items = list(deduped_tasks.values())
    overall = _evaluate_group(
        all_items,
        min_sample_warning=min_sample_warning,
        min_clusters_for_ci=min_clusters_for_ci,
        bootstrap_resamples=bootstrap_resamples,
        bootstrap_seed=bootstrap_seed,
        group_label="overall",
    )

    by_stratum: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in all_items:
        cls_d = item["classification"]
        sk = f"{cls_d['category']}:{cls_d['tier']}"
        by_stratum[sk].append(item)

    stratified: dict[str, dict[str, Any]] = {
        sk: _evaluate_group(
            items,
            min_sample_warning=min_sample_warning,
            min_clusters_for_ci=min_clusters_for_ci,
            bootstrap_resamples=bootstrap_resamples,
            bootstrap_seed=bootstrap_seed,
            group_label=sk,
        )
        for sk, items in sorted(by_stratum.items())
    }

    par_speedups = [
        float(r["effective_parallel_speedup"])
        for r in parallel_runs
        if isinstance(r.get("effective_parallel_speedup"), (int, float))
    ]
    seq_durations = [
        float(r["duration_s"])
        for r in sequential_runs
        if isinstance(r.get("duration_s"), (int, float))
    ]
    par_vs_seq: dict[str, Any]
    if par_speedups and seq_durations:
        par_vs_seq = {
            "status": "available",
            "parallel_runs": len(parallel_runs),
            "sequential_runs": len(sequential_runs),
            "mean_effective_parallel_speedup": round(sum(par_speedups) / len(par_speedups), 4),
            "mean_sequential_duration_s": round(sum(seq_durations) / len(seq_durations), 4),
        }
    else:
        par_vs_seq = {
            "status": "unavailable",
            "parallel_runs": len(parallel_runs),
            "sequential_runs": len(sequential_runs),
            "mean_effective_parallel_speedup": None,
            "mean_sequential_duration_s": None,
            "reason": "Requires both parallel (max_workers>1) and sequential baseline runs.",
        }

    deterministic_results = {
        "overall": overall,
        "by_category_and_complexity": stratified,
        "parallel_vs_sequential_efficiency": par_vs_seq,
    }
    canonical_input = {
        "evaluator_version": EVALUATOR_VERSION,
        "metric_definition_version": METRIC_DEFINITION_VERSION,
        "complexity_classifier_version": COMPLEXITY_CLASSIFIER_VERSION,
        "source_sha256s": sorted(
            s["sha256"] for s in sources if isinstance(s.get("sha256"), str)
        ),
        "config": {
            "min_sample_warning": min_sample_warning,
            "min_clusters_for_ci": min_clusters_for_ci,
            "bootstrap_resamples": bootstrap_resamples,
            "bootstrap_seed": bootstrap_seed,
        },
        "deterministic_results": deterministic_results,
    }
    content_addressed_eval_id = hashlib.sha256(
        json.dumps(canonical_input, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    ts = generated_at_utc if generated_at_utc is not None else datetime.now(UTC).isoformat()
    return {
        "content_addressed_evaluation_id": content_addressed_eval_id,
        "generation_metadata": {
            "generated_at_utc": ts,
            "read_only": True,
        },
        "provenance": {
            "evaluator_version": EVALUATOR_VERSION,
            "metric_definition_version": METRIC_DEFINITION_VERSION,
            "complexity_classifier_version": COMPLEXITY_CLASSIFIER_VERSION,
            "generated_at_utc": ts,
            "source_run_ids": sorted(source_run_ids),
            "sources": sources,
            "missing_evidence_count": overall["integrity_counts"]["missing_evidence_count"],
            "corrupted_records_count": (
                corrupted_count + overall["integrity_counts"]["corrupted_records_count"]
            ),
            "conflicting_records_count": conflicting_count,
            "duplicate_records_deduplicated": duplicate_count,
            "invalid_claim_count": overall["integrity_counts"]["invalid_claim_count"],
            "invalid_self_review_count": max(
                review_self_count, overall["integrity_counts"]["invalid_self_review_count"]
            ),
            "read_only": True,
        },
        "advisory_notice": (
            "Descriptive evaluation only. Never changes agent routing, model selection, "
            "or repository policies automatically."
        ),
        "overall": overall,
        "by_category_and_complexity": stratified,
        "parallel_vs_sequential_efficiency": par_vs_seq,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only independent agent evaluation & performance intelligence engine."
    )
    parser.add_argument("summaries", nargs="+", help="Paths to run_summary.json files.")
    parser.add_argument("--reviews", nargs="*", default=[], help="Optional reviews.json files.")
    parser.add_argument(
        "--min-sample-warning",
        type=int,
        default=DEFAULT_MIN_SAMPLE_WARNING,
        help="Configurable operational warning threshold (default: 20).",
    )
    args = parser.parse_args(argv)
    report = evaluate_runs(
        [pathlib.Path(p) for p in args.summaries],
        review_paths=[pathlib.Path(p) for p in args.reviews],
        min_sample_warning=args.min_sample_warning,
    )
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
