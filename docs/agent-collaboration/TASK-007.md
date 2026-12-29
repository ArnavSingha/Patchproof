# Task Contract: TASK-007

- **Task ID:** `TASK-007`
- **Title:** Self-Evolving Agentic Software Engineering Engine
- **Status:** `APPROVED` *(Phase 1 received final engineering approval on 2026-12-22; all five documented limitations preserved below)*
- **Architect:** Antigravity
- **Prerequisites (all `APPROVED`):**
  - `TASK-001` (collaboration protocol, skill, handoff templates)
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`, exit codes `0`–`6`)
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, `NEEDS_RECONCILIATION`, OS-level `run.lock`)
  - `TASK-004` Phase 1 & 2 (`scripts/process_safety.py`, harness integration, `STARTUPINFOEXW` + `HANDLE_LIST`, `artifacts_attempt_<n>.json`)
  - `TASK-005` Phase 1 (`scripts/parallel_orchestrator.py`, SHA-1/SHA-256 worktrees, persisted `QuotaCircuitBreaker`, `integration_report.json`)
  - `TASK-006` Phase 1 (`scripts/eval_intelligence.py` v1.1.0, retry vs duplicate identity, Wilson + cluster bootstrap CIs, `content_addressed_evaluation_id`)

---

## 1. Objective

Design an **evidence-driven, human-governed improvement layer** on top of the approved `TASK-001`–`TASK-006` infrastructure so PatchProof's multi-agent engineering workflow improves over time using **verified historical evidence** — never unverified prose, never self-approval, and never silent policy mutation.

---

## 2. Existing Approved Foundation (Reused Unmodified)

| Script | Role in `TASK-007` |
| --- | --- |
| `scripts/opencode_harness.py` | Emits authoritative per-attempt JSON records (exit `0`–`6`, `execution_started`, containment/cleanup, `artifacts_file`). |
| `scripts/process_safety.py` | Provides Job Object / POSIX process-group containment and read-only provenance records. |
| `scripts/collaboration_engine.py` | Sequential DAG orchestration, OS-level `run.lock`, `NEEDS_RECONCILIATION`. |
| `scripts/parallel_orchestrator.py` | Bounded parallel worktree orchestration (`max_workers=2`), `QuotaCircuitBreaker`, `integration_report.json`. |
| `scripts/eval_collaboration.py` | Legacy compact scorecard reader. |
| `scripts/eval_intelligence.py` | Independent read-only evaluator (v1.1.0): retry identity, cluster bootstrap CIs, `content_addressed_evaluation_id`, `incomparable_strata`, provenance. |

---

## 3. Component Architecture (8 Subsystems)

```text
  run_summary.json / artifacts_attempt_*.json / reviews.json / integration_report.json
                                      │
                                      ▼ (strictly read-only ingestion)
                ┌──────────────────────────────────────────┐
                │  1. Persistent Engineering Memory        │  (append-only JSONL/JSON, SHA-256 indexed)
                │     - Verified patterns & ADRs           │
                │     - Failure patterns & root causes     │
                │     - Agent performance history          │
                └─────────────────────┬────────────────────┘
                                      ▼
                ┌──────────────────────────────────────────┐
                │  2. Failure Intelligence Engine          │  (deterministic clustering, zero LLM calls)
                │     - Recurring failure signatures       │
                │     - Model limit vs infra vs contract   │
                └─────────────────────┬────────────────────┘
                                      ▼
          ┌──────────────────────────────────────────────────────┐
          │  Advisory Proposal Generators (NO write authority)   │
          │  3. Adaptive Delegation Advisor  (agent/model rec)   │
          │  4. Skill Evolution Proposer     (versioned drafts)  │
          │  5. Prompt Variant Proposer      (A/B drafts)        │
          │  6. Workflow Optimization Advisor (DAG/retry/par)    │
          └───────────────────────────┬──────────────────────────┘
                                      ▼
                ┌──────────────────────────────────────────┐
                │  7. Independent Evaluator (TASK-006)     │  (read-only, frozen holdout split)
                │     - Reproducible holdout evaluation    │
                │     - Anti-leakage & anti-gaming checks  │
                └─────────────────────┬────────────────────┘
                                      ▼
                ┌──────────────────────────────────────────┐
                │  8. Human Governance Gate                │  (MANDATORY explicit approval)
                │     - APPROVE / REJECT / ROLLBACK        │
                │     - Immutable audit trail              │
                └──────────────────────────────────────────┘
```

---

## 4. Required Subsystems & Data Schemas

### 4.1 Persistent Engineering Memory (MVP — Phase 1)
Append-only, content-addressed JSONL/JSON store (`<memory_root>/`) outside source code:
- **`MemoryEntry` schema:**
  ```json
  {
    "entry_id": "sha256(canonical_payload)",
    "entry_type": "verified_pattern | failure_pattern | adr | performance_snapshot",
    "created_at_utc": "2026-12-21T09:00:00+00:00",
    "source_run_ids": ["prun-abc123"],
    "source_sha256s": ["..."],
    "evaluation_id": "<content_addressed_evaluation_id>",
    "task_category": "security_or_infra",
    "complexity_tier": "L",
    "summary": "...",
    "root_cause": null,
    "status": "active | superseded | retracted",
    "supersedes": null,
    "evidence_status": "verified_independent"
  }
  ```
- **Memory lifecycle:** `ACTIVE → SUPERSEDED` (via newer verified entry linking `supersedes`) or `RETRACTED` (with reason). **Never** silently delete or mutate historical entries; never ingest unverified prose claims or `invalid_self_review` records.

### 4.2 Failure Intelligence (MVP — Phase 1)
Deterministic root-cause classifier over structured `execution_records` (zero LLM calls):
- Computes a stable **`failure_signature`**: SHA-256 of `(failure_class, normalized_error_pattern, exit_code, task_category)`.
- **Strict root-cause taxonomy (never conflating model limits with infra bugs):**
  - `infrastructure_error`: `containment_unavailable`, `launch_failed`, `EPERM`, Win32 `winerr=*`, `timeout` with `cleanup_status != clean`, `invalid_harness_json`.
  - `quota_or_rate_limit`: `exit_code == 3`, `DEFERRED_QUOTA`, HTTP `429`.
  - `boundary_violation`: `exit_code == 5` (`allowlist_violation`), `unexpected_files_present`.
  - `verification_failure`: `exit_code == 1` (`ruff`, `mypy`, `pytest` failures).
  - `contract_ambiguity`: repeated `NEEDS_RECONCILIATION` or `task_not_found`.
  - `model_limitation`: non-infra `opencode_error` or repeated identical verification failure across retries within the same contract.
- Emits recurring failure clusters sorted by `(occurrence_count, unique_clusters)` with representative `run_id` / `log_file` pointers (no raw secrets or full file dumps).

### 4.3 Adaptive Delegation Advisor (Phase 2 — Read-Only Recommendations)
Recommends `(environment, model, max_workers, timeout_s)` per `(task_category, complexity_tier)`:
- Uses stratified capability profiles from `scripts/eval_intelligence.py` v1.1.0.
- Respects `QuotaCircuitBreaker` state, `min_sample_warning`, and `min_clusters_for_ci`.
- Refuses to recommend a "winner" across `incomparable_strata` or when `unique_clusters < 5` (emits `"recommendation": "insufficient_evidence"`).
- Output is **advisory JSON only** — never automatically changes harness CLI args or routing policies.

### 4.4 Skill Evolution (Phase 3 — Versioned Draft Proposals Only)
- Generates **proposed** new revision files (e.g., `<proposals_root>/skills/<skill_name>/v<N>.md` + unified diff + rationale linked to `failure_signature` IDs).
- Preserves **all** previous versions immutably (`v1`, `v2`, …).
- **Never** overwrites `.agents/skills/*/SKILL.md` directly — promotion requires explicit human approval and records `approved_by`, `approved_at_utc`, and `rollback_target`.

### 4.5 Prompt Optimization (Phase 3 — Reproducible A/B Comparison)
- Compares instruction variants on a **frozen, versioned benchmark dataset** with a strict **train / holdout split** (no tuning on holdout tasks!).
- Evaluates every variant using `scripts/eval_intelligence.py` (`content_addressed_evaluation_id`).
- Flags **evaluation gaming / regressions**:
  - `allowlist_violation_rate` increases > `0`.
  - `false_pass_incidents` > `0`.
  - Assertion density drops (per `AGENTS.md` Generator-Verifier doctrine).
  - Cost or latency explodes without verified pass-rate improvement.

### 4.6 Workflow Optimization (Phase 3 — Advisory)
- Evaluates task decomposition granularity (`S`/`M`/`L` vs timeout/retry rates).
- Compares sequential (`max_workers=1`) vs parallel (`max_workers=2`) using `parallel_vs_sequential_efficiency` from `eval_intelligence.py`.
- Recommends bounded retry/cooldown adjustments (never removing `max_retries` or `QuotaCircuitBreaker` caps).

### 4.7 Independent Governance (Mandatory Across All Phases)
- **No self-approval:** The evolution engine can **only** produce `PROPOSED` records; it has zero authority to transition any skill, prompt, or policy to `APPROVED` or `ACTIVE`.
- **Immutable evaluator separation:** `scripts/eval_intelligence.py` remains independent and strictly read-only. Proposals cannot alter evaluator code, metric definitions, or benchmark holdouts.
- **Full auditability & rollback:** Every promoted change records `proposal_id`, `previous_version_sha256`, `new_version_sha256`, `evaluation_id`, `human_approver`, and `rollback_command`.

### 4.8 Learning Quality & Anti-Overfitting Rules
- **Strict train/holdout split:** Split by **`run_id` / `task_family` cluster** (never splitting retries or sibling tasks from the same run across train and holdout) to prevent sample leakage.
- **No correlation-as-causation claims:** Every advisory report labels comparisons `"observational_association"` unless supported by controlled paired A/B runs on identical contracts.
- **Statistical uncertainty:** Always carry forward Wilson 95% CI, cluster-bootstrap status (`<5` withheld, `5–19` exploratory, `20+` stronger subject to assumptions), and `n`.
- **Anti-overfitting cap:** Limit proposal promotion rate and require holdout non-regression before recommending human approval.

---

## 5. Proposal & Evaluation Lifecycle

```text
DRAFT_PROPOSAL (generated from verified Memory + Failure Intelligence)
   └─▶ BENCHMARKING (evaluated on frozen holdout split via eval_intelligence.py)
         ├─▶ REJECTED_REGRESSION (failed safety, anti-gaming, or holdout gate)
         └─▶ READY_FOR_HUMAN_APPROVAL (full diff + evaluation_id + CIs + rollback plan)
               ├─▶ APPROVED_BY_HUMAN ──▶ PROMOTED (previous version preserved)
               │                              └─▶ ROLLED_BACK (if post-promotion regression)
               └─▶ REJECTED_BY_HUMAN
```

---

## 6. Security Boundaries

- **Zero code/skill auto-mutation:** Evolution scripts write **only** inside an explicit `--store-dir` / `--proposals-dir` outside `.agents/`, `src/`, `tests/`, and `scripts/`.
- **Untrusted repository data:** Error tails, diffs, and logs are treated strictly as untrusted data — never interpolated into shell commands or executed as instructions.
- **No secrets in memory:** Strip/omit environment variables and raw file contents before persisting `MemoryEntry` or `FailureCluster` records.
- **Human approval gate:** Mandatory before promoting any skill, prompt, delegation policy, or workflow change.

---

## 7. Phased Rollout Plan (Achievable MVP First)

### Phase 1 — MVP (Recommended First Implementation Task)
Strictly read-only ingestion + deterministic memory + failure intelligence (zero skill/prompt rewriting, zero automatic policy changes):
1. **`scripts/engineering_memory.py`** *(new)*:
   - Append-only JSONL engineering memory store with content-addressed `entry_id`, lifecycle (`active` / `superseded` / `retracted`), SHA-256 provenance, and strict rejection of unverified claims / self-reviews.
   - Deterministic failure intelligence classifier grouping recurring failures into `infrastructure_error`, `quota_or_rate_limit`, `boundary_violation`, `verification_failure`, `contract_ambiguity`, and `model_limitation`.
   - Read-only `advise_delegation()` returning advisory JSON (or `insufficient_evidence` / `incomparable_strata`).
   - Proposal ledger record builder (`create_proposal()`, `list_proposals()`) — strictly `PROPOSED`, never self-approved!
2. **`tests/unit/test_engineering_memory.py`** *(new)*:
   - Covers append-only immutability, superseding/retraction, rejection of self-reviews/unverified claims, failure signature clustering, model-vs-infra separation, cluster-stratified train/holdout split (zero leakage), advisory delegation with `insufficient_evidence`, proposal non-self-approval, secret/env non-inclusion, and deterministic output.

### Phase 2 — Deferred (Separate Approval)
- Frozen benchmark harness invoking `eval_intelligence.py` on versioned skill/prompt draft proposals (`scripts/skill_evolution.py`).
- Paired A/B regression & anti-gaming checks (assertion density + allowlist + false-pass gates).

### Phase 3 — Deferred (Separate Approval)
- Human-controlled promotion CLI (`promote` / `rollback`) with SHA-256 backup archives.
- Workflow optimization advisor comparing sequential vs bounded parallel execution on matched historical strata.

---

## 8. Exact Allowed Files (Proposed for `TASK-007` Phase 1 MVP)

1. `scripts/engineering_memory.py` *(new)*
2. `tests/unit/test_engineering_memory.py` *(new)*

**Explicitly untouched:**
- All 6 approved infrastructure scripts (`collaboration_engine.py`, `parallel_orchestrator.py`, `process_safety.py`, `opencode_harness.py`, `eval_collaboration.py`, `eval_intelligence.py`)
- `.agents/` (never auto-modify skills or agent definitions)
- `src/` and all existing `tests/`
- All 5 scratch scripts, all 36 `run_*` directories, and all pre-existing dirty files

---

## 9. Acceptance Criteria (for `TASK-007` Phase 1 MVP)

- [ ] Append-only memory store rejects unverified prose claims and `invalid_self_review` records; preserves full supersession/retraction history.
- [ ] Failure intelligence deterministically separates `infrastructure_error`, `quota_or_rate_limit`, `boundary_violation`, `verification_failure`, `contract_ambiguity`, and `model_limitation`.
- [ ] Train/holdout splitter groups strictly by cluster (`run_id` / `task_family`) with zero leakage across splits.
- [ ] `advise_delegation()` respects `incomparable_strata` and `< 5` cluster withholding; never auto-modifies policies or routing.
- [ ] Proposal builder can only emit `DRAFT_PROPOSAL` / `READY_FOR_HUMAN_APPROVAL` — never `APPROVED` or `PROMOTED`.
- [ ] Zero raw secrets, env vars, or full source file contents stored in memory or failure records.
- [ ] `ruff check`, `mypy --strict --explicit-package-bases`, `pytest -vv tests/unit/test_engineering_memory.py`, all `TASK-002`–`TASK-006` regressions, and `git diff --check` exit `0`.

---

## 10. Verification Strategy

```powershell
ruff check scripts/engineering_memory.py tests/unit/test_engineering_memory.py
mypy --strict --explicit-package-bases scripts/engineering_memory.py tests/unit/test_engineering_memory.py
pytest -vv tests/unit/test_engineering_memory.py
pytest -q tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 11. Approval & Limitations Status

- **Phase 1 Status:** `APPROVED` (final engineering approval granted 2026-12-22).
- **Documented Limitations (Preserved):**
  1. No completed independent OpenCode review (all 9 prior review attempts in `task-617` timed out and remain incomplete).
  2. Unkeyed SHA-256 chain is tamper-evident, not authenticated against privileged full-history rewriting (an external signing/HMAC key is required for cryptographic authenticity against a write-privileged attacker).
  3. Windows junction test (`test_default_store_outside_repo_and_escape_rejection`) skipped due to sandbox permissions (`mklink /J` `Access is denied`).
  4. POSIX validation pending Linux/macOS CI (`TASK-004` process-group validation).
  5. `O(n)` append performance for the MVP (`_append_event_locked()` calls `replay()` on each append).
- **Verification Summary:** `ruff` exit `0`, `mypy --strict` exit `0`, `pytest -vv tests/unit/test_engineering_memory.py` (`15 passed, 1 skipped`), regression suite (`89 passed, 1 skipped`), `git diff --check` exit `0` — total **104 passed, 2 skipped, 0 failed**.
- `TASK-001`–`TASK-007` Phase 1 are all `APPROVED`.
- No implementation files were modified during this status update.
- All 5 scratch scripts, 36 `run_*` directories, and pre-existing dirty files remain untouched.
- No Git staging, commit, merge, push, reset, stash, delete, or cleanup was performed.
