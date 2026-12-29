# Task Contract: TASK-006

- **Task ID:** `TASK-006`
- **Title:** Independent Agent Evaluation & Performance Intelligence
- **Status:** `APPROVED` *(final engineering approval received; zero Git mutations performed)*
- **Statistical Qualification:**
  - Fewer than 5 independent clusters: withhold cluster CI.
  - 5–19 independent clusters: exploratory interval with high-uncertainty warning.
  - 20+ clusters: eligible for stronger interpretation, subject to statistical assumptions and stability checks.
- **Orchestrator:** Antigravity
- **Prerequisites:**
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`) — **approved**
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`) — **approved**
  - `TASK-004` Phase 1 & 2 (`scripts/process_safety.py`, harness integration) — **approved**
  - `TASK-005` Phase 1 (`scripts/parallel_orchestrator.py`) — **approved**

---

## 1. Objective

Replace the placeholder/naive metrics in `scripts/eval_collaboration.py` with a **read-only, deterministic, provenance-backed evaluation engine** that measures real agent performance from structured execution records and independent verification evidence — never from agent-written self-reports.

---

## 2. Verified Gaps in Current Implementation (`scripts/eval_collaboration.py`)

Direct inspection of [scripts/eval_collaboration.py](../../scripts/eval_collaboration.py) revealed five real defects:
1. **Dangerous default on missing `exit_code`:** `compute_metrics()` calls `_safe_get(rec, "exit_code", default=0)`, silently counting missing/incomplete evidence as a **passing** task (`exit_code == 0`)!
2. **Hardcoded zeros:** `false_pass_incidents: 0` and `reviewer_rejection_rate: 0` are hardcoded literals instead of computed from independent review/evidence records.
3. **Silent swallow of corrupt/missing files:** `_load_run_summaries()` skips `JSONDecodeError`/`OSError`/`FileNotFoundError` without recording how many files/records were missing or corrupted.
4. **No statistical uncertainty or sample size:** Emits bare floats (e.g., `0.5000`) without numerator/denominator counts (`k/n`) or confidence intervals.
5. **No stratification, cost, regression, or parallel-vs-sequential metrics:** Mixes unrelated task categories and ignores `peak_concurrent_workers`, `total_wall_clock_s`, and `sum_worker_duration_s` already emitted by `scripts/parallel_orchestrator.py`.

---

## 3. Core Metrics & Exact Definitions

Every rate metric is emitted as a **structured distribution object**:
`{ "value": float | null, "numerator": int, "denominator": int, "missing_evidence": int, "ci_95_low": float | null, "ci_95_high": float | null }`
(using the **Wilson score 95% interval**; `value` is `null` when `denominator == 0`, never `0.0`!).

| # | Metric | Numerator / Denominator | Evidence Source |
| --- | --- | --- | --- |
| 1 | `first_pass_rate` | Tasks with `exit_code == 0`, `verification_status == "passed"`, and `attempts == 1` / tasks with valid execution evidence | `run_summary.json` → `execution_records` |
| 2 | `final_verified_success_rate` | Tasks passing harness (`exit_code == 0` & `verification_status == "passed"`) **AND** not rejected by independent review (when review record exists) / tasks with valid execution evidence | `execution_records` + optional `reviews.json` |
| 3 | `regression_rate` | Tasks that previously passed (or targeted regression tests) and later failed deterministic verification / comparable tasks with regression evidence | `execution_records` (`checks`) + optional baseline history |
| 4 | `reviewer_rejection_rate` | Tasks passing harness (`exit_code == 0`) whose independent reviewer verdict is `CHANGES_REQUESTED` or `REJECTED` / tasks with an independent review record | Independent `reviews.json` only (never self-report) |
| 5 | `correction_cycles` | Mean/median/p95 of `attempts - 1` (and explicit review-fix cycles when linked) across verified tasks | `execution_records` + `reviews.json` |
| 6 | `execution_latency_s` | Count, mean, median, p95, min, max of `duration_s` (and separate `cleanup_duration_s` stats) | `execution_records` |
| 7 | `quota_failure_rate` | Tasks ending in `exit_code == 3` (`quota_exhausted`) or `DEFERRED_QUOTA` / tasks with valid evidence | `execution_records` + `states` |
| 8 | `cost_per_verified_task_usd` | Sum of actual reported `cost_usd` across runs / verified passing tasks (**`null` / `"unavailable"` whenever actual cost data is missing** — never estimated or fabricated!) | Optional billing/cost fields in `execution_records` |
| 9 | `by_category_and_complexity` | All metrics above stratified by `(task_category, complexity_tier)` so docs-only tasks are never compared against security/concurrency tasks | Manifest/review metadata + deterministic classifier |
| 10 | `parallel_vs_sequential_efficiency` | Compares matched-category parallel runs (`max_workers_configured > 1`, `effective_parallel_speedup`, `peak_concurrent_workers`, `quota_circuit_breaker_trips`, `cross_worker_conflicts_count`) vs sequential baseline (`max_workers_configured == 1`) | `run_summary.json` + `integration_report.json` |

Also tracked explicitly:
- `missing_evidence_count` / `corrupted_records_count` / `unverified_claim_rejections` (records claiming `"passed"` without `verification_status == "passed"` or with `exit_code != 0`).
- `false_pass_incidents`: count of records where `status == "passed"` or `exit_code == 0` **AND** (`opencode_returncode not in (0, None)` OR `verification_status != "passed"` OR independent review rejected for crash/unrun checks).

---

## 4. Data Schema & Provenance

### Input Sources (Strictly Read-Only)
1. One or more `run_summary.json` files (from `collaboration_engine.py` or `parallel_orchestrator.py`).
2. Optional `integration_report.json` files (for `cross_worker_conflicts_count` and `unexpected_files_present`).
3. Optional independent `reviews.json` ledger (keyed by `(run_id, task_id)` with `reviewer`, `verdict`, `severity_counts`, `evidence_ref`, `reviewed_at_utc`).

### Provenance Record per Evaluated Task
```json
{
  "run_id": "prun-abc123",
  "task_id": "t1",
  "source_file": "path/to/run_summary.json",
  "source_sha256": "...",
  "model_used": "opencode/nemotron-3.5-lightning-free",
  "evidence_status": "valid | missing_evidence | corrupted | invalid_claim",
  "task_category": "docs | infra | feature | bugfix | security | test | unknown",
  "complexity_tier": "S | M | L | unknown",
  "has_independent_review": true,
  "has_cost_data": false
}
```

### Mandatory Anti-Gaming & Integrity Rules
- **Never trust agent-written success claims:** Ignore prose summaries in `HANDOFF.md` or stdout; only structured `execution_records` and independent `reviews.json` verdicts count.
- **No self-grading:** If a review record lists `reviewer == implementer` (or `model_used == reviewer`), flag it `invalid_self_review` and exclude it from `reviewer_rejection_rate` and `final_verified_success_rate`.
- **Missing ≠ Failed ≠ Passed:** Tasks lacking `exit_code`, lacking valid JSON, or skipped as `SKIPPED_DEPENDENCY` / `DEFERRED_QUOTA` are counted in their own buckets — **never** coerced to `exit_code=0` or silently folded into failures.
- **Read-only guarantee:** Evaluation never modifies manifests, run ledgers, agent configs, or model selection policies. No automatic routing/policy changes are permitted.

---

## 5. Task Complexity Classification & Agent Capability Profiles (Proposal)

### Deterministic Task Complexity Classifier (Zero LLM Calls)
Derived strictly from objective contract/manifest attributes (never agent labels):
- **Inputs:** `len(allow)`, file types (`.md` vs `.py` vs security/Win32/Docker paths), `len(depends_on)`, `len(test)`, and actual diff size when available.
- **Proposed tiers:**
  - **`S` (Small):** Docs-only OR 1 non-critical code file, 0–1 deps.
  - **`M` (Medium):** 2–4 code files, unit tests required, or sequential dependency chain.
  - **`L` (Large / High-Risk):** 5+ files OR touches security/sandbox/crypto/Win32/concurrency/orchestration boundaries.
- **Comparability rule:** Evaluation reports explicitly refuse to rank two agents/models side-by-side when their `(task_category, complexity_tier)` distributions do not overlap — emitting `"comparison_status": "incomparable_strata"` instead.

### Agent Capability Profiles (Advisory Only, Read-Only)
Per `(environment, model_used, task_category, complexity_tier)`, emit a descriptive profile card:
- Sample size `n` (with `"insufficient_sample"` warning whenever `n < 20`).
- Wilson 95% intervals for `first_pass_rate`, `final_verified_success_rate`, `quota_failure_rate`, `reviewer_rejection_rate`.
- Median/p95 latency and correction cycles.
- Explicit disclaimer: *"Advisory descriptive statistics only — human approval required for any model or routing policy change."*

---

## 6. Algorithms & Statistical Uncertainty

- **Wilson Score 95% Confidence Interval** ($z = 1.959964$) for all proportion metrics:
  $$\hat{p}_{\pm} = \frac{p + \frac{z^2}{2n} \pm z\sqrt{\frac{p(1-p)}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}$$
  Well-behaved at small `n` and boundary values (`0/n`, `n/n`), clamped to `[0.0, 1.0]`.
- **Percentiles (median, p95):** Linear interpolation over sorted valid observations; `null` when `n == 0`.
- **Content-addressed provenance:** SHA-256 of every ingested JSON input file recorded in the output scorecard so results are 100% reproducible.

---

## 7. Exact Allowed Files (Proposed for `TASK-006` Phase 1)

1. `scripts/eval_intelligence.py` *(new — standalone read-only evaluation & intelligence engine; leaves approved `scripts/eval_collaboration.py` untouched for backward compatibility)*
2. `tests/unit/test_eval_intelligence.py` *(new — comprehensive unit tests)*

*(Optional Phase 2, separate approval: wire or deprecate legacy `scripts/eval_collaboration.py` once `eval_intelligence.py` is validated.)*

**Explicitly untouched:**
- `scripts/eval_collaboration.py`, `scripts/collaboration_engine.py`, `scripts/parallel_orchestrator.py`, `scripts/opencode_harness.py`, `scripts/process_safety.py`
- `src/` and all existing `tests/`
- All 5 scratch scripts, all 36 `run_*` directories, and all pre-existing dirty files

---

## 8. Acceptance Criteria (for `TASK-006` Phase 1)

- [ ] Computes all 10 metrics in Section 3 with `numerator`, `denominator`, `missing_evidence`, and Wilson 95% CI.
- [ ] **Never** coerces missing `exit_code` to `0` (`missing_evidence` != `passed` != `failed`).
- [ ] Detects and flags `false_pass_incidents` and `invalid_self_review` records.
- [ ] Computes `cost_per_verified_task_usd` only from actual reported cost values (`null` when unavailable).
- [ ] Stratifies metrics by `(task_category, complexity_tier)` and emits `incomparable_strata` when comparing disjoint categories.
- [ ] Emits deterministic `source_sha256` provenance for every ingested input file.
- [ ] Computes parallel-vs-sequential efficiency metrics when both single-worker and multi-worker records exist (`null` with reason otherwise).
- [ ] Strictly read-only: zero writes to input files, zero LLM calls, zero automatic agent/policy changes.
- [ ] `tests/unit/test_eval_intelligence.py` covers: missing/corrupt files, missing `exit_code` not treated as pass, Wilson CI bounds (`0/1`, `1/1`, small `n`), `false_pass_incidents`, self-review rejection, missing vs real cost data, complexity stratification & `incomparable_strata`, parallel-vs-sequential comparison, and SHA-256 provenance reproducibility.
- [ ] `ruff check`, `mypy --strict --explicit-package-bases`, `pytest -vv tests/unit/test_eval_intelligence.py`, regression suites, and `git diff --check` all exit `0`.

---

## 9. Risks and Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Small sample sizes (`n < 20`) produce misleading rankings | Poor model/policy decisions | Always emit `n`, Wilson 95% CI, and `insufficient_sample` flag. |
| Mixing docs-only and security tasks skews averages | False capability profiles | Stratify by `(task_category, complexity_tier)`; mark disjoint sets `incomparable_strata`. |
| Agents writing fake `"passed"` claims in prose | Inflated success metrics | Ignore prose entirely; require structured `execution_records` + independent `reviews.json`. |
| Missing cost fields imputed as `$0.00` | False "free" cost efficiency | Emit `null` / `"unavailable"` whenever actual cost data is absent. |
| Regressing approved `eval_collaboration.py` | Breaks existing callers | Build `scripts/eval_intelligence.py` standalone first; leave existing script untouched. |

---

## 10. Verification Strategy

```powershell
ruff check scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py
mypy --strict --explicit-package-bases scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py
pytest -vv tests/unit/test_eval_intelligence.py
pytest -q tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 11. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- No source code or existing implementation files were modified.
- `TASK-002.md` reconciled to `APPROVED`; `TASK-001` documented honestly as `READY_FOR_REVIEW` in `HANDOFF.md`.
- All 5 scratch scripts, 36 `run_*` directories, and pre-existing uncommitted work remain untouched.
- No Git staging, commit, merge, push, reset, stash, or cleanup was performed.
