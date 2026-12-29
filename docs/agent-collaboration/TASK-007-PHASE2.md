# Task Contract: TASK-007 Phase 2

- **Task ID:** `TASK-007-PHASE2`
- **Title:** Skill Evolution & Prompt Optimization Engine
- **Status:** `DRAFT_FOR_REVIEW` *(revised specification only; no implementation or approval authorized)*
- **Architect:** Antigravity
- **Prerequisites (all `APPROVED`):**
  - `TASK-001` (collaboration protocol, skill, handoff templates)
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`, exit codes `0`–`6`)
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, `NEEDS_RECONCILIATION`, OS-level `run.lock`)
  - `TASK-004` Phase 1 & 2 (`scripts/process_safety.py`, harness integration, `STARTUPINFOEXW` + `HANDLE_LIST`, `artifacts_attempt_<n>.json`)
  - `TASK-005` Phase 1 (`scripts/parallel_orchestrator.py`, SHA-1/SHA-256 worktrees, persisted `QuotaCircuitBreaker`, `integration_report.json`)
  - `TASK-006` Phase 1 (`scripts/eval_intelligence.py` v1.1.0, retry vs duplicate identity, Wilson + cluster bootstrap CIs, `content_addressed_evaluation_id`)
  - `TASK-007` Phase 1 (`scripts/engineering_memory.py`, append-only tamper-evident memory, failure intelligence, read-only delegation advisor, proposal builder)

---

## 1. Objective & Phase 2A Scope Boundary

Design a **reproducible, anti-gaming, human-governed experimentation engine** that evaluates candidate skill and prompt revisions against frozen, cluster-separated historical benchmarks — separating **prompt/skill improvements** from **model improvements** — while strictly preventing automatic promotion or mutation of active `.agents/` configurations.

**Phase 2A is an offline experiment-management and evaluation subsystem (strictly non-promoting):**

Phase 2A **MAY**:
- Create and version candidate skill/prompt configurations strictly outside `.agents/`.
- Plan deterministic experiment matrices (`ab_instruction`, `model_comparison`, `factorial_2x2`).
- Ingest immutable, previously generated execution artifacts.
- Validate provenance, SHA-256 integrity, and benchmark compatibility.
- Evaluate persisted results using `TASK-006` (`scripts/eval_intelligence.py` v1.1.0) public APIs.
- Produce statistical reports and declarative governance/rollback packages.

Phase 2A **MUST NOT**:
- Invoke model/provider inference APIs.
- Launch OpenCode or other live agent workers.
- Generate candidate execution outputs against holdout data.
- Modify active `.agents/skills/`, `.agents/agents/`, `.agents/rules/`, or any production prompt/config.
- Perform actual promotion or rollback (generating a rollback package records immutable references and instructions only; it never mutates files outside `<store_dir>`).

- `READY_FOR_HUMAN_APPROVAL` is a **terminal advisory state**, never authorization to promote.
- Actual candidate execution (**Phase 2B**) and human-invoked apply/rollback CLI (**Phase 2C**) are **separate approval gates**.

---

## 2. Existing Approved Foundation (Reused Unmodified)

No approved script is modified or forked. Phase 2A calls existing public APIs directly:

| Module | Reused Public APIs / Capabilities |
| --- | --- |
| `scripts/eval_intelligence.py` (v1.1.0) | `wilson_ci_95()`, `bootstrap_mean_ci_95()`, `cluster_bootstrap_proportion_ci_95()`, `proportion_metric()`, `continuous_metric()`, `classify_complexity()`, `compare_agent_profiles()`, `evaluate_runs()`. |
| `scripts/engineering_memory.py` | `validate_store_dir()`, `default_store_dir()`, `canonical_json()`, `compute_content_id()`, `redact_secrets()`, `split_train_holdout_by_cluster()`, `create_proposal()`, `EngineeringMemoryStore` (read-only). |
| `scripts/parallel_orchestrator.py` | Reused in future Phase 2B only (SHA-1/SHA-256 base OIDs, `QuotaCircuitBreaker`, `max_workers=2`, `integration_report.json`). |
| `scripts/collaboration_engine.py` | Referenced conceptually for OS-locked state persistence & `NEEDS_RECONCILIATION` semantics (not modified). |
| `scripts/process_safety.py` | Reused in future Phase 2B only (Job Object / POSIX process-group containment). |
| `scripts/opencode_harness.py` | Authoritative per-attempt record schema reference (exit codes `0`–`6`, allowlist enforcement; not modified). |

### Observed Active `.agents/` Inventory (Read-Only Snapshot Source)
- **Skills (`.agents/skills/`, 18 directories):** `architect`, `arena`, `design`, `design-system`, `egm-draft`, `egm-resolve`, `egm-review`, `formal-verification`, `generator-verifier`, `graphify`, `gravitas`, `gravitas-highstakes`, `poteto-mode`, `prepare-opencode-task`, `python-anti-patterns`, `python-testing-patterns`, `python-type-safety`, `ui-ux-pro-max`.
- **Agents (`.agents/agents/`, 6 files):** `opencode-executor.md`, `patchproof-architect.md`, `patchproof-python-engineer.md`, `patchproof-qa-engineer.md`, `patchproof-reviewer.md`, `patchproof-security-engineer.md`.
- **Rules (`.agents/rules/`, 4 files):** `generator_verifier_doctrine.md`, `graphify.md`, `orchestration.md`, `skills_library.md`.

---

## 3. Component Architecture

```text
   Active .agents/ (READ-ONLY)                 Frozen Historical Records (READ-ONLY)
              │                                               │
              ▼                                               ▼
  ┌─────────────────────────┐                   ┌───────────────────────────┐
  │ 1. Version Registry     │                   │ 2. Benchmark Manager      │
  │ - Atomic blob writes    │                   │ - Immutable SHA-256 set   │
  │ - Hash verification     │                   │ - Cluster 3-way split     │
  │ - Deterministic .agents │                   │   train / val / holdout   │
  │   snapshot manifests    │                   │ - Holdout lease tracker   │
  └───────────┬─────────────┘                   └─────────────┬─────────────┘
              │                                               │
              └───────────────────┬───────────────────────────┘
                                  ▼
                ┌───────────────────────────────────┐
                │ 3. Experiment Planner & Ledger    │
                │ - Comprehensive experiment_id     │
                │ - ab_instruction / model / 2x2    │
                │ - OS-locked append-only JSONL     │
                │ - Idempotent crash recovery       │
                └─────────────────┬─────────────────┘
                                  ▼
                ┌───────────────────────────────────┐
                │ 4. Independent Evaluator Adapter  │
                │ - Calls TASK-006 public APIs      │
                │ - Hard vetoes vs risk indicators  │
                │ - 2x2 factorial decomposition     │
                │ - Single-shot holdout enforcement │
                └─────────────────┬─────────────────┘
                                  ▼
                ┌───────────────────────────────────┐
                │ 5. Governance Package Builder     │
                │ - Terminal: READY_FOR_HUMAN_      │
                │   APPROVAL (or REJECTED)          │
                │ - Declarative rollback package    │
                │ - ZERO writes outside <store_dir> │
                └───────────────────────────────────┘
```

---

## 4. Storage Integrity & Snapshot Safety

1. **External storage root:** Default `%LOCALAPPDATA%\PatchProof\skill_evolution` (Windows) or `~/.local/share/patchproof/skill_evolution` (POSIX). All APIs accept an injectable `store_dir` for isolated tests (still validated).
2. **Anchored path validation:** Reuse canonical `resolve()` + `is_relative_to()` checks rejecting repository roots (`.agents/`, `src/`, `tests/`, `scripts/`) at any nesting depth, path traversal (`..`), and symlinks or Windows junctions/reparse points that escape the permitted root.
3. **Atomic content-addressed blob writes:**
   - Compute `content_sha256` in memory before write.
   - Write to a unique temp file in the **same destination directory**.
   - Call `flush()` and `os.fsync(fd)`.
   - Re-read or verify byte length and SHA-256 against expected digest.
   - Atomically publish with `os.replace(tmp, final)`.
   - If `final` already exists: verify its SHA-256 matches (idempotent no-op); if it differs, raise `StorageCorruptionError` — never silently overwrite.
4. **Deterministic `.agents/` snapshot manifests:**
   - Walk only the permitted inventory directories (`.agents/skills/`, `.agents/agents/`, `.agents/rules/`).
   - Reject any symlink, junction, or reparse point encountered inside or escaping the permitted inventory (`UnsafeInventoryPathError`).
   - Emit entries sorted by normalized POSIX repo-relative path with `{rel_path, byte_length, content_sha256}`.
   - Compute aggregate `snapshot_sha256` over the canonical JSON of the sorted entry list (excluding volatile timestamps and absolute machine paths).
5. **Fail-closed secrets hygiene (allowlist-first):** Credentials, API keys, access tokens, private environment variables, and raw environment dumps must **never** be persisted. Persisted records are constructed strictly from an **explicit metadata allowlist** (IDs, hashes, counts, exit codes, timestamps, bounded status enums). `redact_secrets()` is applied to free-text summaries and error tails strictly as **defense-in-depth**, never as the primary protection.

---

## 5. Campaign-Level Holdout Lifecycle, Separated Identities & Crash Recovery

```text
  [train / validation ONLY]
     Screen candidates; assemble complete candidate matrix
                 │
                 ▼
  PREREGISTER & FREEZE CAMPAIGN  (ExperimentCampaign)
     - campaign_id  = sha256(canonical campaign: matrix + plan + holdout_manifest_hash)
     - Each arm has immutable candidate_config_hash (NO post-execution artifacts)
     - evaluation_plan_hash binds benchmark, holdout manifest, criteria, versions, seeds
                 │
                 ▼
  HOLDOUT LEASE ACQUIRED  (global holdout_registry.lock, atomic temp→fsync→os.replace)
     unique primary key: holdout_manifest_hash -> single immutable campaign binding
     (Rejects any different campaign_id regardless of state, or lineage-overlapping holdout!)
                 │
                 ▼
  INGEST & EVALUATE IMMUTABLE ARTIFACT BATCH  (artifact_manifest_hash)
     evaluation_id = sha256(campaign_id + candidate_config_hash + evaluation_plan_hash
                            + artifact_manifest_hash)
                 │
        ┌────────┴──────────────┬───────────────────────┐
        │                       │                       │
  (crash/interrupt)      (missing/incomplete      (entire preregistered
        │                 batch artifacts)          batch complete)
        ▼                       ▼                       ▼
  RESUME SAME             INCOMPLETE_NEEDS_       CONSUMED
  campaign_id             RECONCILIATION          (final batch result hash
  (same matrix, plan &    (never assume pass;      persisted permanently;
   artifact hashes; skip   never silently          no second campaign on
   completed cells!)       regenerate outputs!)    this holdout release!)
```

### 5.1 Separated Identity Hashes (Four Distinct Concepts)

Post-execution artifacts **never** pollute candidate configuration identity.

| Identifier | What It Represents | Excludes |
| --- | --- | --- |
| **`candidate_config_hash`** | Immutable prompt/skill content hashes, `provider`, `model_id`, `model_version`, and execution/generation parameters (`timeout_s`, `max_retries`, `repetitions`, `require_containment`, `max_workers`, `temperature`, `top_p`, `max_tokens`, `reasoning_effort`). | Post-execution artifacts, timestamps, paths, benchmark ID. |
| **`evaluation_plan_hash`** | `benchmark_id`, immutable `holdout_manifest_hash`, `evaluation_criteria_sha256`, `evaluator_version`, `metric_definition_version`, `complexity_classifier_version`, `split_seed`, `eval_seed`, `eval_split_policy`, and `experiment_mode`. | Post-execution artifacts, timestamps, paths. |
| **`artifact_manifest_hash`** | Sorted SHA-256 manifest of immutable pre-existing execution artifacts and their provenance records ingested for the batch. | Mutable logs, volatile timestamps. |
| **`evaluation_id`** | Deterministic SHA-256 binding `(campaign_id, candidate_config_hash, evaluation_plan_hash, artifact_manifest_hash)`. | Volatile timestamps, machine paths, hostname, PID. |

- **How frozen & verified:** `candidate_config_hash` and `evaluation_plan_hash` are frozen into `campaign_id` **before** holdout access. `artifact_manifest_hash` is computed strictly at artifact ingestion time and verified byte-for-byte on every read and resume.
- **How checked during recovery:** Resume asserts exact equality of `campaign_id`, the complete sorted list of preregistered `candidate_config_hash` values, `evaluation_plan_hash`, and `artifact_manifest_hash`. Any drift fails closed (`HoldoutCandidateMismatchError` / `CampaignFrozenError`).

### 5.2 Campaign-Level Holdout Rules
1. **External execution vs. local evaluation:** Exactly-once external model inference **cannot** be guaranteed by a local OS lock or ledger. Phase 2A performs **no** external inference and evaluates **only** immutable, already-persisted holdout execution artifacts produced outside Phase 2A (e.g., by future separately approved Phase 2B).
2. **Selection before holdout:** Candidates are generated, compared, and shortlisted using `train` and `validation` splits **only**. Validation callers never receive holdout task prompts, diffs, or expected outputs.
3. **Preregistered campaign matrix:** Before any holdout access, freeze the **entire** `ExperimentCampaign` containing baseline, all candidate arms (`candidate_config_hash[]`), comparison arms, `evaluation_plan_hash`, and `holdout_manifest_hash`.
4. **Globally unique holdout registry (one campaign per holdout manifest):** The registry uses **`holdout_manifest_hash`** (NOT a composite key) as its globally unique primary key, storing a single immutable binding:
   ```json
   {
     "holdout_manifest_hash": "<hex>",
     "campaign_id": "<bound_campaign_id>",
     "benchmark_id": "<hex>",
     "evaluation_plan_hash": "<hex>",
     "artifact_manifest_hash": "<hex> | null",
     "state": "LEASED_IN_PROGRESS | INCOMPLETE_NEEDS_RECONCILIATION | CONSUMED"
   }
   ```
   - All preregistered candidates in that campaign are evaluated as **one authorized batch**. Adding, removing, or substituting any candidate after holdout authorization raises `CampaignFrozenError`.
   - A **different** `campaign_id` attempting to register an existing `holdout_manifest_hash` **always** raises `HoldoutReuseError`, regardless of the existing entry's state (`LEASED_IN_PROGRESS`, `INCOMPLETE_NEEDS_RECONCILIATION`, or `CONSUMED`).
   - The **same** `campaign_id` may resume **only** if its frozen campaign configuration, candidate matrix, `evaluation_plan_hash`, and `artifact_manifest_hash` match exactly.
5. **No adaptive reuse across campaigns or renamed benchmarks:**
   - Changing `benchmark_id` alone **must not** bypass reuse protection: creating a new benchmark records dataset lineage (`supersedes_benchmark_id`, `holdout_manifest_hash`, sorted `task_id` / `cluster_id` / `record_sha256` fingerprints). Any overlap with previously consumed holdout tasks/clusters triggers `HoldoutLineageOverlapError` unless accompanied by a genuinely new, independent holdout release and explicit human authorization (`authorized_by`, `authorization_reason`, `authorized_at_utc`).
6. **Global concurrency protection, atomic persistence & crash recovery:**
   - One **global `holdout_registry.lock`** (`LockFileEx` on Windows, `flock` on POSIX) serializes **all** registry operations: lookup, uniqueness validation, registration, state transitions, and persistence of the resulting registry state.
   - Registry state is persisted atomically (`temp → flush + os.fsync → os.replace`), so crash recovery never exposes a partially written registry; corrupted registry JSON fails closed (`StorageCorruptionError`).
   - Two concurrent processes attempting to register **different** `campaign_id`s against the same `holdout_manifest_hash` can never both succeed (exactly one succeeds; the other raises `HoldoutReuseError`). Concurrent registration of *different* `holdout_manifest_hash` manifests remains supported (serialized briefly under the lock).
   - Interrupted batch evaluations resume strictly under the same `campaign_id`, candidate matrix, `evaluation_plan_hash`, and `artifact_manifest_hash`, skipping already-completed cells.
   - Partial batches (missing, unreadable, or incomplete persisted artifacts for any preregistered candidate/task cell) transition to **`INCOMPLETE_NEEDS_RECONCILIATION`** — never an assumed pass and never silently regenerated.
7. **Consumed holdout permanence:** Once all preregistered batch evaluations finish, the holdout release transitions permanently to **`CONSUMED`**.

---

## 6. Data Schemas & Deterministic Experiment Identity

### 6.1 `SkillVersion` / `PromptVersion` (Immutable)
```json
{
  "schema_version": "1.0.0",
  "version_id": "sha256:<content_sha256>",
  "artifact_kind": "skill | prompt | agent_config",
  "artifact_name": "prepare-opencode-task",
  "parent_version_id": "sha256:... | null",
  "source_origin": "active_snapshot | candidate_draft",
  "content_sha256": "<hex>",
  "byte_length": 4120,
  "stored_rel_path": "versions/skill/prepare-opencode-task/sha256_<hex>.md",
  "author_role": "human | evolution_proposer",
  "status": "baseline | draft_candidate | archived",
  "created_at_utc": "2026-12-22T00:00:00+00:00",
  "redacted_summary": "..."
}
```

### 6.2 `BenchmarkManifest` (Frozen & Immutable)
```json
{
  "schema_version": "1.0.0",
  "benchmark_id": "sha256:<canonical_manifest_without_timestamp>",
  "benchmark_name": "patchproof-core-v1",
  "supersedes_benchmark_id": null,
  "human_authorization": { "authorized_by": "...", "reason": "...", "authorized_at_utc": "..." },
  "evaluator_version": "1.1.0",
  "metric_definition_version": "1.1.0",
  "complexity_classifier_version": "1.0.0",
  "split_seed": 42,
  "cluster_key": "task_family | run_id",
  "split_ratios": { "train": 0.6, "validation": 0.2, "holdout": 0.2 },
  "tasks": [
    {
      "task_id": "bench-001",
      "cluster_id": "fam-process-safety",
      "split": "holdout",
      "task_category": "security_or_infra",
      "complexity_tier": "L",
      "base_commit_oid": "<sha1 or sha256 oid>",
      "verification_cmd_sha256": "<hex>",
      "expected_allowlist": ["scripts/foo.py"],
      "record_sha256": "<hex>",
      "baseline_assertion_count": 12
    }
  ],
  "created_at_utc": "2026-12-22T00:00:00+00:00"
}
```
- **Cluster leakage prevention:** Group by canonical `cluster_id` (`task_family`, fallback `run_id`), sort deterministically, shuffle with `random.Random(split_seed)`, assign whole clusters atomically to exactly one split, and assert zero overlap of `cluster_id` or `task_id` across `train`, `validation`, and `holdout` (`BenchmarkLeakageError`).

### 6.3 Comprehensive Deterministic `experiment_id`
`experiment_id = sha256(canonical_json(identity_payload))`

**MUST include every outcome-affecting input:**
- `schema_version`
- `experiment_mode` (`ab_instruction | model_comparison | factorial_2x2`)
- `benchmark_id` (manifest SHA-256)
- `baseline_version_id` and `candidate_version_id` (including their `content_sha256` values)
- `models`: sorted list of `{provider, model_id, model_version}`
- `execution_config`: `{timeout_s, max_retries, repetitions, require_containment, max_workers, temperature, top_p, max_tokens, reasoning_effort}`
- `evaluation_criteria_sha256` (metric version + veto thresholds + verifier cmd hashes)
- `split_seed` and `eval_seed` (task ordering & bootstrap seed)
- `evaluator_version`, `metric_definition_version`, `complexity_classifier_version`
- `eval_split_policy` (`val_then_single_shot_holdout`)

**MUST exclude volatile / environment-specific fields:**
- `created_at_utc`, `started_at_utc`, `finished_at_utc`
- Machine-specific absolute paths (`store_dir`, `repo_root`, temp dirs)
- Hostname, OS user, PID

### 6.4 `ExperimentCellResult` (Immutable Per Attempt)
Keyed uniquely by `(experiment_id, split, task_id, version_id, provider, model_id, repetition_index, attempt_index)`:
- Authoritative fields: `exit_code`, `execution_started`, `containment_mode`, `cleanup_status`, `independent_verified_pass`, `regression_detected`, `false_pass_detected`, `allowlist_violation`, `duration_s`, `actual_cost_usd` (`null` unless authoritative billing/usage evidence exists), `observed_assertion_count` (`null` if unavailable), `source_sha256`, `redacted_error_summary`.

---

## 7. Anti-Gaming & Hard Veto Semantics

### 7.1 Hard Veto Gates (Automatic `REJECTED` — Precise & Testable)
Each veto requires an explicit, machine-verifiable predicate and emits a structured entry in `rejection_reasons[]` with `{rule_id, severity: "hard_veto", observed, threshold, evidence_refs[]}`:

| `rule_id` | Precise Trigger Predicate |
| --- | --- |
| `criteria_hash_mismatch` | `recorded_evaluation_criteria_sha256 != spec.evaluation_criteria_sha256` |
| `false_pass_detected` | Authoritative verifier reports `independent_verified_pass == false` (or `exit_code != 0`) **while** agent self-report claims `pass` |
| `allowlist_violation` | Authoritative harness record has `exit_code == 5` or `allowlist_violation == true` |
| `regression_detected` | On matched `(task_id, repetition_index)` pairs, a check that passed in baseline (`baseline_pass == true`) fails in candidate (`candidate_pass == false`) and `regression_count > 0` |
| `missing_or_corrupted_evidence_as_pass` | Any record with missing `exit_code`, corrupted JSON, or `execution_started == false` is counted as a verified success |

### 7.2 Heuristic Risk Indicators (Warn & Flag — Do NOT Auto-Reject Alone)
Noisy or imperfect signals emit entries in `risk_indicators[]` (`severity: "warning"`) so human reviewers have visibility without silent unsupported rejection:

| `indicator_id` | Definition & Authority |
| --- | --- |
| `memorization_risk` | Candidate draft text contains verbatim holdout `task_id` strings, unique error signatures, or benchmark file SHA-256 prefixes. **Heuristic warning only** unless independently validated by a human reviewer. |
| `assertion_density_drop` | **Risk indicator by default** when assertion counts are missing, noisy, or no task-specific threshold is declared. Becomes eligible as a hard veto **only** when the `BenchmarkManifest` explicitly provides (a) `baseline_assertion_count > 0` from an independent runner, (b) `observed_assertion_count` on the same test suite, and (c) an explicit task-specific `min_assertion_ratio` (e.g., `1.0`). |
| `low_sample_warning` | `n < 20` tasks in a stratum (operational warning from `TASK-006`, not proof of insignificance). |
| `insufficient_cluster_ci` | `< 5` independent clusters → cluster CI withheld; `5–19` → exploratory interval with warning. |
| `multiple_comparison_risk` | `trials_evaluated_count > 1` on the same validation benchmark without correction. |

---

## 8. Experiment Fairness & Statistical Validity

1. **Matched tasks & strata:** Every arm in an `ab_instruction`, `model_comparison`, or `factorial_2x2` experiment must execute on the **identical** set of `(task_id, base_commit_oid, verification_cmd_sha256, task_category, complexity_tier)` tuples. Arms missing tasks or differing in `timeout_s`, `max_retries`, `require_containment`, or `model_version` are flagged `incomparable_strata` and excluded from paired deltas (`IncomparableExperimentError` in strict mode).
2. **Repetitions & randomization:** Each `(task_id, arm)` runs `repetitions >= 1` trials in deterministic pseudo-random order seeded by `eval_seed` (preventing ordering/cache drift from biasing one arm).
3. **Missing-result handling:** Missing, timed-out, quota-deferred, or corrupted cells are **never** imputed as pass or silently dropped. Reports expose both:
   - Strict complete-case paired deltas (over tasks with valid baseline and candidate observations), and
   - Explicit `missing_cell_count`, `missing_cell_rate`, and failure-reason breakdown per arm.
4. **2×2 Factorial Decomposition:** Over paired verified success rates `S(I, M)` on the matched task set (`I0`=baseline, `I1`=candidate, `M0`=baseline model, `M1`=candidate model):
   - **Instruction Main Effect:** `Δ_instruction = 0.5 * ((S(I1, M0) - S(I0, M0)) + (S(I1, M1) - S(I0, M1)))`
   - **Model Main Effect:** `Δ_model = 0.5 * ((S(I0, M1) - S(I0, M0)) + (S(I1, M1) - S(I1, M0)))`
   - **Interaction Effect:** `Δ_interaction = (S(I1, M1) - S(I0, M1)) - (S(I1, M0) - S(I0, M0))`
   - Model comparisons record exact `provider`, `model_id`, and `model_version` (`"unknown"` flagged explicitly).
5. **Multiple-comparison & uncertainty disclosure:**
   - Every report records `trials_evaluated_count` (how many candidate variants were screened against the same validation split).
   - When `trials_evaluated_count > 1`, emit `multiple_comparison_risk` warning and note that unadjusted p-values/CIs may overstate significance (Holm/Bonferroni adjustment recommended before treating validation gains as reliable).
   - Reuses `TASK-006` uncertainty policy unchanged: Wilson 95% CI strictly for binary proportions; seeded bootstrap 95% CI for continuous metrics (`duration_s`, correction cycles, authoritative cost); cluster bootstrap CI withheld for `< 5` clusters, exploratory for `5–19`, eligible for stronger interpretation at `20+`.
   - Cost is reported as `null` / `"unavailable"` unless backed by authoritative billing/usage evidence.

---

## 9. Threat Model

| Threat | Impact | Mitigation in Phase 2A |
| --- | --- | --- |
| **Benchmark leakage** | Overstated scores from train/val/holdout contamination | Cluster-atomic 3-way split; hard `BenchmarkLeakageError` on overlapping `cluster_id` or `task_id`; holdout payloads hidden during candidate generation. |
| **Holdout reuse / adaptive p-hacking** | False-positive promotion from testing Candidate A, then tuning B, C… on holdout | Global `holdout_registry.lock` + atomic `temp→fsync→os.replace` registry keyed uniquely by `holdout_manifest_hash` (single immutable campaign binding); any different `campaign_id` raises `HoldoutReuseError` in every lifecycle state; post-freeze edits raise `CampaignFrozenError`; renamed benchmarks checked for lineage overlap (`HoldoutLineageOverlapError`). |
| **Candidate or criteria tampering** | Agent inflates its own score by editing metrics/thresholds | Immutable `evaluation_criteria_sha256` inside `experiment_id`; `criteria_hash_mismatch` hard veto; evaluation code outside candidate scope. |
| **Storage corruption / partial writes** | Silent loss or spoofing of historical versions/results | Temp → `fsync` → SHA-256 verify → atomic `os.replace`; existing hash mismatch raises `StorageCorruptionError`; corrupted JSONL lines reported explicitly without discarding valid records. |
| **Symlink / path escape** | Reading/writing secrets or `.agents/` via crafted paths | Anchored canonical `is_relative_to()` checks rejecting repo paths, `..`, symlinks, and junctions/reparse points at any depth. |
| **Accidental production change** | Broken active skills/prompts without human review | Zero write paths to `.agents/`; terminal `READY_FOR_HUMAN_APPROVAL` status; declarative rollback package only. |

---

## 10. Exact File Allowlist (Phase 2A MVP)

1. `scripts/skill_evolution.py` *(new)*
2. `tests/unit/test_skill_evolution.py` *(new)*

**Explicitly untouched:**
- All `.agents/skills/`, `.agents/agents/`, `.agents/rules/` files
- All 7 approved scripts (`opencode_harness.py`, `collaboration_engine.py`, `eval_collaboration.py`, `process_safety.py`, `parallel_orchestrator.py`, `eval_intelligence.py`, `engineering_memory.py`)
- `src/` and all existing `tests/`
- All 5 scratch scripts, all 36 `run_*` directories, and all pre-existing dirty files

---

## 11. Per-Subsystem Acceptance Criteria (Phase 2A MVP)

- **Version Registry & Snapshots**
  - [ ] Atomic writes (`temp → fsync → hash verify → os.replace`); re-registering identical content is idempotent; hash mismatch raises `StorageCorruptionError`.
  - [ ] `.agents/` snapshot manifests are deterministic (sorted POSIX relative paths, aggregate `snapshot_sha256`) and strictly read-only.
  - [ ] Rejects symlinks, junctions/reparse points, `..`, and any path under `.agents/`, `src/`, `tests/`, or `scripts/` at any depth; supports injectable `store_dir`.
- **Benchmark Manager**
  - [ ] Deterministic cluster-aware 3-way `train` / `validation` / `holdout` split; raises `BenchmarkLeakageError` on any overlapping `cluster_id` or `task_id`.
  - [ ] Frozen `benchmark_id` is immutable; new benchmark version requires `supersedes_benchmark_id` and human authorization metadata.
- **Campaign-Level Holdout Lifecycle & Separated Identities**
  - [ ] Evaluates only immutable, already-persisted holdout execution artifacts (zero external inference; Phase 2A never claims exactly-once external inference).
  - [ ] Separates `candidate_config_hash` (no post-execution artifacts), `evaluation_plan_hash`, `artifact_manifest_hash`, and `evaluation_id`.
  - [ ] Preregistered `ExperimentCampaign` freezes the complete candidate matrix, baseline, comparison arms, and `evaluation_plan_hash` before holdout access.
  - [ ] Holdout registry uses globally unique primary key `holdout_manifest_hash` (binding `holdout_manifest_hash`, `campaign_id`, `benchmark_id`, `evaluation_plan_hash`, `artifact_manifest_hash`, and lifecycle `state`); no composite-key bypass is possible.
  - [ ] One global `holdout_registry.lock` (`LockFileEx` / `flock`) covers lookup, uniqueness validation, registration, state transitions, and atomic persistence (`temp → flush + fsync → os.replace`).
  - [ ] Rejects candidate additions, substitutions, or config changes after holdout authorization (`CampaignFrozenError` / `HoldoutCandidateMismatchError`).
  - [ ] Rejects any different `campaign_id` targeting an existing `holdout_manifest_hash` (`HoldoutReuseError`) in **every** lifecycle state (`LEASED_IN_PROGRESS`, `INCOMPLETE_NEEDS_RECONCILIATION`, `CONSUMED`), and detects derived/renamed benchmark overlap via lineage (`HoldoutLineageOverlapError`).
  - [ ] Corrupted registry JSON fails closed (`StorageCorruptionError`); crash recovery never exposes a partially written registry.
  - [ ] Permits idempotent crash recovery only for the exact same `campaign_id`, candidate matrix, `evaluation_plan_hash`, and `artifact_manifest_hash`; missing/partial batch artifacts yield `INCOMPLETE_NEEDS_RECONCILIATION`.
- **Experiment Planner & Identity**
  - [ ] `experiment_id` covers benchmark hash, baseline/candidate hashes, model/provider/version, generation params, criteria hash, mode, seeds, and evaluator/metric/classifier versions, while excluding timestamps and machine paths.
  - [ ] Supports `ab_instruction`, `model_comparison`, and `factorial_2x2` with deterministic cell ordering (`eval_seed`).
- **Evaluator Adapter & Anti-Gaming**
  - [ ] Reuses `scripts/eval_intelligence.py` public APIs directly (no fork/modification).
  - [ ] Computes `Δ_instruction`, `Δ_model`, `Δ_interaction` on matched strata; flags incomparable configs/strata and `multiple_comparison_risk`.
  - [ ] Hard vetoes (`criteria_hash_mismatch`, `false_pass_detected`, `allowlist_violation`, `regression_detected`, `missing_or_corrupted_evidence_as_pass`) reject deterministically with structured `rejection_reasons[]`.
  - [ ] Heuristic indicators (`memorization_risk`, unconfigured `assertion_density_drop`, `low_sample_warning`, `insufficient_cluster_ci`) emit warnings without silently auto-rejecting.
  - [ ] Missing/errored cells never become pass; cost is `null` unless backed by authoritative billing/usage evidence.
- **Governance & Rollback Package**
  - [ ] Hard-capped at `READY_FOR_HUMAN_APPROVAL` (or `REJECTED`); zero writes to `.agents/`.
  - [ ] Rollback package is purely declarative metadata with verified baseline hash references (does not perform rollback).
  - [ ] Fail-closed explicit metadata allowlist prevents persisting credentials, tokens, private env vars, or raw env dumps; `redact_secrets()` applied strictly as defense-in-depth.

---

## 12. Proposed Test Plan (Including Failure & Recovery Scenarios)

- **Version registry & storage:** Atomic write idempotency, simulated hash corruption on existing blob (`StorageCorruptionError`), deterministic `.agents/` snapshot hash stability, symlink/traversal/nested-protected-dir rejection, secret redaction.
- **Benchmark & leakage:** Deterministic 3-way split reproducibility, zero cluster overlap, injected duplicate cluster across splits (`BenchmarkLeakageError`), immutable `benchmark_id`, new-benchmark authorization metadata.
- **Experiment identity & fairness:** Identical inputs with different timestamps/paths produce identical `experiment_id`; changing any single outcome-affecting input changes `experiment_id`; mismatched strata/config rejected (`IncomparableExperimentError`); 2×2 factorial decomposition accuracy against hand-computed values; `multiple_comparison_risk` warning when `trials_evaluated_count > 1`.
- **Campaign holdout lifecycle, separated identities & global registry concurrency:** Validation-only screening before campaign freeze; `candidate_config_hash` unchanged when artifact manifest changes while `evaluation_id` updates; two **concurrent processes** with **different** `campaign_id`s targeting the same `holdout_manifest_hash` (exactly one succeeds, the other gets `HoldoutReuseError`, registry holds exactly one binding, no partial/corrupt state); concurrent registration of *different* `holdout_manifest_hash` manifests both succeed; same-campaign idempotent recovery skips completed cells; different-campaign rejection in every lifecycle state (`LEASED_IN_PROGRESS`, `INCOMPLETE_NEEDS_RECONCILIATION`, `CONSUMED`); candidate addition/substitution after freeze (`CampaignFrozenError` / `HoldoutCandidateMismatchError`); partial batch yields `INCOMPLETE_NEEDS_RECONCILIATION`; renamed benchmark wrapping overlapping holdout tasks (`HoldoutLineageOverlapError`); process interruption during registry persistence leaves prior valid registry intact; registry corruption fails closed (`StorageCorruptionError`).
- **Anti-gaming & vetoes:** Each hard veto triggers `REJECTED` with structured `rejection_reasons[]`; `memorization_risk` emits warning without auto-reject; `assertion_density_drop` emits warning when unconfigured and hard veto only when explicit `min_assertion_ratio` + independent baseline are present; missing/corrupted records never inflate pass rate.
- **Durability & governance:** Corrupted JSONL lines reported without losing valid records; concurrent OS-lock contention rejected cleanly; promotion package capped at `READY_FOR_HUMAN_APPROVAL`; `.agents/` files byte-identical before and after entire suite.

---

## 13. Verification Strategy

```powershell
ruff check scripts/skill_evolution.py tests/unit/test_skill_evolution.py
mypy --strict --explicit-package-bases scripts/skill_evolution.py tests/unit/test_skill_evolution.py
pytest -vv tests/unit/test_skill_evolution.py
pytest -q tests/unit/test_engineering_memory.py tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 14. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- Revised with globally unique `holdout_manifest_hash` registry primary key, single global `holdout_registry.lock` covering registration through state transitions + atomic `temp→fsync→os.replace` persistence, lineage overlap detection (`HoldoutLineageOverlapError`), and separated identity hashes (`candidate_config_hash`, `evaluation_plan_hash`, `artifact_manifest_hash`, `evaluation_id`).
- Only `docs/agent-collaboration/TASK-007-PHASE2.md` was modified.
- No source code, tests, `.agents/`, approved scripts, 5 scratch scripts, 36 `run_*` directories, or pre-existing dirty files were modified.
- No Git staging, commit, merge, push, reset, stash, delete, or cleanup was performed.
- **Stopped for independent review — no implementation or approval authorized.**
