# Task Contract: TASK-005

- **Task ID:** `TASK-005`
- **Title:** Parallel Agent Execution & Git Worktree Orchestration
- **Status:** `APPROVED` *(final engineering approval received; zero Git mutations performed)*
- **Qualifications:**
  1. Parallel execution has been verified using two real fake worker subprocesses and separate Git worktrees.
  2. Two actual LLM-powered OpenCode workers have not yet completed a live end-to-end collaboration test.
  3. POSIX-specific validation remains pending on Linux/macOS CI.
- **Orchestrator:** Antigravity
- **Default Parallelism:** **`max_workers = 2`** (bounded; hard cap deferred until contention/quota benchmarks exist)
- **Prerequisites (all `APPROVED`):**
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`, exit codes `0`–`6`)
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, `NEEDS_RECONCILIATION`, OS-level `run.lock`)
  - `TASK-004` Phase 1 (`scripts/process_safety.py`, Windows Job Object + `STARTUPINFOEXW` + `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`)
  - `TASK-004` Phase 2 (`scripts/opencode_harness.py` wired to `scripts/process_safety.py`, `execution_started`, `artifacts_attempt_<n>.json`)

---

## 1. Objective

Extend the approved sequential Antigravity + OpenCode collaboration stack to execute **two independent OpenCode CLI workers in parallel** inside **isolated Git worktrees**, while preserving:
- Deterministic DAG planning and single-author disjoint file ownership.
- Persistent task/worker state, OS-level mutual exclusion, and `NEEDS_RECONCILIATION` crash safety.
- Strict process-tree containment (`Job Object` on Windows, process groups on POSIX).
- Explicit human-approved base revisions (never assuming dirty main-worktree files exist in new worktrees).
- Human-controlled integration/merge approval (never auto-merge, auto-cherry-pick, auto-rebase, auto-commit, or auto-push).

---

## 2. Component Reuse Analysis (No Modification Required)

| Approved Component | Reusable As-Is? | How `TASK-005` Reuses It |
| --- | --- | --- |
| `scripts/opencode_harness.py` | **Yes (unmodified)** | Invoked once per worker via `--repo <worktree_path> --task ... --allow ... --run-id <worker_run_id> --cleanup-timeout ...`; returns structured JSON with exit codes `0`–`6`, `execution_started`, `containment_mode`, `is_degraded`, `cleanup_status`, `artifacts_file`. |
| `scripts/process_safety.py` | **Yes (unmodified)** | Already invoked inside `opencode_harness.py`; provides Job Object containment, `HANDLE_LIST` lockdown, bounded cleanup, unique per-run/attempt temp dirs, and read-only provenance records. |
| `scripts/collaboration_engine.py` | **Yes (unmodified)** | Imported as helper library for `_normalize_path`, `_paths_overlap`, `_allows_overlap`, `_topological_sort`, `_validate_manifest`, `VALID_STATES`, and the OS-level locking pattern (`LockFileEx` / `flock`). |
| `scripts/eval_collaboration.py` | **Yes (unmodified)** | Reads emitted `run_summary.json` directly (its `execution_records` dict matches the existing contract) to compute deterministic metrics with zero LLM calls. |

**Key takeaway:** All four approved scripts are reused **without modifying any of them**. Parallel orchestration lives in a dedicated new module (`scripts/parallel_orchestrator.py`).

---

## 3. Critical Git Base-Revision Strategy (Dirty Worktree Safety)

The main repository currently has substantial uncommitted changes on `HEAD` (`0ff0574`). **Git worktrees created via `git worktree add` contain ONLY the committed target revision, never uncommitted changes from the main working tree.**

Mandatory fail-closed rules:
1. **Explicit `--base-ref` required:** Parallel execution refuses to start without an explicit, resolved commit SHA/ref passed by the human (e.g., `--base-ref 0ff0574`). No implicit default to `"HEAD"` without explicit confirmation flag `--confirm-base-ref <sha>`.
2. **Exact SHA pinning:** Resolve `--base-ref` to a full 40-char commit SHA (`git rev-parse --verify <ref>^{commit}`) and record `base_commit_sha` in `run_summary.json`. Every worker worktree branches from that exact immutable SHA.
3. **Dirty main-worktree disclosure:** Record `main_worktree_dirty: bool` and the count of uncommitted entries at run start; emit an explicit warning that **none** of those uncommitted changes are present in worker worktrees.
4. **Never create snapshot commits automatically:** Forbidden to run `git add`, `git commit`, `git stash`, `git reset`, `git clean`, or `git checkout .` to "prepare" a base.
5. **Never auto-integrate:** Forbidden to run `git merge`, `git cherry-pick`, or `git rebase`. Integration emits read-only diff/conflict reports for human execution.

---

## 4. Target Architecture

```text
Human Engineer (approves manifest, exact --base-ref SHA, parallel start, and final merges)
        │
        ▼
Antigravity Orchestrator (`scripts/parallel_orchestrator.py`)
  ├── Pre-flight Validator (DAG cycles, unknown deps, empty/overlapping allow, exact base SHA)
  ├── Global Run Lock (`<out_dir>/run.lock` via LockFileEx / fcntl.flock)
  ├── Shared Quota & Resource Gate (max_workers=2, shared 429 cooldown/circuit breaker)
  ├── Worker Pool (ThreadPoolExecutor, max_workers=2)
  │     ├── Worker W1 ──▶ Worktree `<worktrees_root>/<run_id>/<task_a>` (branch `pp/<run_id>/<task_a>`)
  │     │                 └── `python scripts/opencode_harness.py --repo <wt_a> --run-id <run_id>-<task_a> ...`
  │     └── Worker W2 ──▶ Worktree `<worktrees_root>/<run_id>/<task_b>` (branch `pp/<run_id>/<task_b>`)
  │                       └── `python scripts/opencode_harness.py --repo <wt_b> --run-id <run_id>-<task_b> ...`
  ├── Persistent Run Ledger (`<out_dir>/run_summary.json` — atomic temp+replace under lock)
  ├── Read-Only Conflict & Integration Report (`<out_dir>/integration_report.json`)
  └── Independent Review (`patchproof-reviewer`) + Metrics (`scripts/eval_collaboration.py`)
```

---

## 5. Worker Lifecycle

Each worker transitions deterministically through:

```text
IDLE → PROVISIONING_WORKTREE → RUNNING → COMPLETING → PASSED
                                   │                    └─▶ READY_FOR_REVIEW (human merge gate)
                                   ├─▶ FAILED (exit 1/2/3/4/5/6)
                                   └─▶ NEEDS_RECONCILIATION (ambiguous crash; never auto-rerun)
```

- Each worker record persists: `worker_id`, `task_id`, `run_id`, `worktree_path`, `branch_name`, `base_commit_sha`, `pid`, `started_at_utc`, `finished_at_utc`, `duration_s`, `state`, `exit_code`, `containment_mode`, `is_degraded`, `cleanup_status`, `artifacts_file`.
- A worker owns **exactly one** task and **one** isolated worktree at a time.

---

## 6. Worktree Lifecycle

1. **Creation:**
   ```text
   git worktree add -b pp/<run_id>/<task_id> <worktrees_root>/<run_id>/<task_id> <base_commit_sha>
   ```
   - `<worktrees_root>` lives **outside** the main repository working tree (e.g., `<system-temp>/patchproof-worktrees/` or an explicit human-chosen path) so repo status is never polluted.
   - Branch prefix `pp/<run_id>/<task_id>` prevents collisions with existing branches.
   - Validates `<run_id>` and `<task_id>` against path-traversal rules (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, no `..`).
2. **During execution:**
   - Worker invokes `opencode_harness.py --repo <worktree_path>`.
   - Note: `opencode_harness.py` validates `--allow` strictly inside that worktree's SHA-256 snapshot.
3. **Post-run retention (fail-safe):**
   - **Never** run `git worktree remove --force` automatically on failed, timed-out, crashed, or `NEEDS_RECONCILIATION` workers.
   - Even on `PASSED`, retain the worktree until the human reviews, integrates, and explicitly approves cleanup.
   - A read-only `plan_cleanup()` helper may list candidate worktrees for human-approved removal.

---

## 7. Locking, Concurrency & Shared Quota Awareness

1. **Two-level locking:**
   - **Run-level lock:** `<out_dir>/run.lock` (OS-level `LockFileEx` / `fcntl.flock`) prevents two orchestrators from mutating the same run concurrently.
   - **In-process ledger lock:** `threading.Lock` serializes atomic `run_summary.json` writes across the 2 worker threads.
2. **Disjoint ownership enforcement:**
   - Before dispatching any task `T` concurrently with active tasks `A`, verify `_allows_overlap(T.allow, a.allow)` is `False` for every `a in A` using the approved path-component comparison from `scripts/collaboration_engine.py`.
3. **Bounded parallelism:**
   - Default `max_workers = 2` (hard-validated `1 <= max_workers <= 2` in `TASK-005` Phase 1; raising beyond `2` requires a separate benchmarked approval).
4. **Shared quota & resource awareness:**
   - Shared `QuotaCircuitBreaker` across workers:
     - Tracks `429` / `quota_exhausted` (`exit_code=3`) events across both workers.
     - When a worker hits `quota_exhausted`, apply a short configurable cooldown before launching new queued tasks (without killing already-healthy running work).
     - After `max_quota_events` (default `2`), pause new dispatches and mark remaining pending tasks `DEFERRED_QUOTA` for clean later resume.
   - **Observed Windows OpenCode log contention caveat:** Both workers share `C:\Users\<user>\.local\share\opencode\log\opencode.log` outside the sandbox. Phase 1 must include a small contention probe / smoke test documentation before running 2 live OpenCode workers simultaneously.

---

## 8. Failure Recovery & Worker Reassignment

| Outcome | State Transition | Recovery / Reassignment |
| --- | --- | --- |
| `passed` (`0`) | `PASSED` | Retain worktree; add to `integration_report.json`; unlock downstream dependents. |
| `failed_verification` (`1`) | `FAILED` | Propagate `SKIPPED_DEPENDENCY` to dependents; retain worktree & logs. |
| `error` (`2`) | `FAILED` | Stop task; do not reassign automatically until input/config fixed. |
| `quota_exhausted` (`3`) | `FAILED` (or `DEFERRED_QUOTA`) | Trigger shared quota cooldown; allow manual/approved reassignment to alternate model list on resume. |
| `timeout` (`4`) | `FAILED` | Job Object kills worker tree; retain worktree + `artifacts_file`; propagate `SKIPPED_DEPENDENCY`. |
| `allowlist_violation` (`5`) | `FAILED` | Retain worktree untouched; propagate `SKIPPED_DEPENDENCY`; human inspection required. |
| `opencode_error` (`6`) | `FAILED` | Retain worktree + `artifacts_file`; propagate `SKIPPED_DEPENDENCY`. |
| Crash while `RUNNING` (no authoritative record) | `NEEDS_RECONCILIATION` | **Never** auto-rerun; block downstream dependents; require `--allow-retry-ambiguous`. |

---

## 9. Integration & Conflict Detection (Read-Only)

`build_integration_report()` compares every `PASSED` worker worktree against `base_commit_sha` using read-only commands (`git status --porcelain=v1 -z -uall`, `git diff --name-only <base_sha>`):
- Detects any **actual modified-file overlap** between any two completed worker worktrees (even beyond declared `--allow`).
- Verifies every modified path in worktree `W` is inside `W`'s declared `--allow`.
- Emits `<out_dir>/integration_report.json` containing:
  - `base_commit_sha`
  - `main_worktree_dirty`
  - Per-worker `changed_files`, `unexpected_files`, `diff_stat`, `worktree_path`, `branch_name`
  - `cross_worker_conflicts`: list of overlapping file paths (target: `[]`)
  - `ready_for_human_integration`: `bool` (`True` iff zero conflicts, zero unexpected files, zero `NEEDS_RECONCILIATION`)
  - Exact **suggested** human commands (printed as text only, **never** executed).

---

## 10. Security Limitations (Explicit Disclosure)

1. **Git worktree ≠ security sandbox:** Worker processes execute with full host user privileges, network access, and credential visibility.
2. **Allowlist ≠ write prevention:** `--allow` and `artifacts_file` remain post-hoc detection guards only.
3. **Shared OpenCode user state:** Both OpenCode CLI workers share the host user's `~/.local/share/opencode/` log and config directories (causing `EPERM` inside Antigravity's standard sandbox and potential log contention under parallel runs).
4. **POSIX validation pending:** As preserved from `TASK-004`, POSIX process-group validation remains pending on Linux/macOS CI.
5. **Untrusted code execution:** Arbitrary test suites still require isolated Docker containers per [AGENTS.md](../../AGENTS.md).

---

## 11. Evaluation Metrics (Reusing `eval_collaboration.py` + Parallel Additions)

- Reuses all 11 approved metrics from `scripts/eval_collaboration.py` (`first_pass_rate`, `final_pass_rate`, `retry_rate`, `allowlist_violation_rate`, `opencode_error_rate`, `quota_exhaustion_rate`, `timeout_rate`, `mean_attempts`, `mean_duration_s`, `false_pass_incidents`, `reviewer_rejection_rate`).
- Additional parallel-run metadata emitted in `run_summary.json` (read-only):
  - `max_workers_configured` (always `<= 2` in Phase 1)
  - `peak_concurrent_workers`
  - `total_wall_clock_s`
  - `sum_worker_duration_s`
  - `effective_parallel_speedup` (`sum_worker_duration_s / total_wall_clock_s`)
  - `quota_circuit_breaker_trips`
  - `cross_worker_conflicts_count`

---

## 12. Exact Allowed Files (Proposed for `TASK-005` Phase 1)

1. `scripts/parallel_orchestrator.py` *(new)*
2. `tests/unit/test_parallel_orchestrator.py` *(new)*

**Explicitly untouched (zero modifications):**
- `scripts/collaboration_engine.py`
- `scripts/process_safety.py`
- `scripts/opencode_harness.py`
- `scripts/eval_collaboration.py`
- `src/` and all existing `tests/`
- All 5 scratch scripts, all `36` `run_*` directories, and all pre-existing dirty files

---

## 13. Acceptance Criteria (Approved for `TASK-005` Phase 1)

- [ ] **Base revision (SHA-1 & SHA-256):** Resolves `--base-ref` to an immutable commit OID via `git rev-parse --verify <ref>^{commit}` validating hex length `40` (SHA-1) or `64` (SHA-256) — never assumes exactly 40 chars.
- [ ] **Dirty worktree protection:** Captures main worktree pre-existing dirty state and SHA-256 content fingerprints before launch, verifies zero pre-existing changes were altered afterward, and requires explicit `--ack-dirty-excluded` acknowledgement when main worktree is dirty.
- [ ] **Ownership validation:** Enforces disjoint ownership before concurrent scheduling; normalizes paths for Windows (case-folded component comparison), rejects path traversal (`..`, drive-letter/root escapes), detects parent/child overlaps, and detects symlink escapes outside worktree root.
- [ ] **Worker crash recovery:** Persists per-worker lifecycle states; supervises each worker harness via `scripts/process_safety.py:run_contained_process()` (strict containment default) so an old worker tree cannot linger after termination/reassignment.
- [ ] **Worktree lifecycle:** Uses unique branch (`pp/<run_id>/<task_id>`) and worktree identifiers outside the main repo; refuses branch/path collisions; never uses `--force`, never auto-removes dirty worktrees, never auto-prunes metadata, and never reuses dirty worktrees for unrelated tasks.
- [ ] **Quota management:** Persists `QuotaCircuitBreaker` state inside `run_summary.json` across restarts, scoped by provider/model quota domain; defers queued tasks as `DEFERRED_QUOTA` after the circuit opens.
- [ ] **Integration evidence:** Includes staged, unstaged, deleted, renamed, and untracked files in worker change reports (`git status --porcelain=v1 -z -uall`, never plain `git diff` alone).
- [ ] **Private API compatibility:** Does **not** import underscore-prefixed helpers from `scripts/collaboration_engine.py` as stable APIs; keeps self-contained, explicitly tested public helpers.
- [ ] **Concurrency:** Default `max_workers=2`, hard limit `2`, zero overlapping concurrent ownership, zero unbounded retries.
- [ ] **Safety:** Zero automatic commits, merges, cherry-picks, rebases, forced worktree removal, branch deletion, or cleanup.
- [ ] **Exact 2-file allowlist:** Only `scripts/parallel_orchestrator.py` and `tests/unit/test_parallel_orchestrator.py` created/modified; zero edits to `collaboration_engine.py`, `process_safety.py`, `opencode_harness.py`, or `eval_collaboration.py`.
- [ ] **Tests & gates:** Covers SHA-1/SHA-256 base OIDs, dirty main worktree preservation, two real concurrent worker worktrees, ownership conflicts, branch/path collisions, symlink escape, shared persisted quota exhaustion, worker interruption/`NEEDS_RECONCILIATION` resume, duplicate worker prevention, unexpected artifact detection, complete integration reports, and all `TASK-001`–`TASK-004` regressions. `ruff`, `mypy --strict --explicit-package-bases`, `pytest`, and `git diff --check` all exit `0`.

---

## 14. Verification Strategy

```powershell
ruff check scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py
mypy --strict --explicit-package-bases scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py
pytest -vv tests/unit/test_parallel_orchestrator.py
pytest -q tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 15. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- No source code or existing files were modified.
- All 5 scratch scripts, 36 `run_*` directories, and pre-existing uncommitted work remain untouched.
- No Git staging, commit, push, reset, stash, or cleanup was performed.
- Waiting for explicit human review and approval before starting implementation.
