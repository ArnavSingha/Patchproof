# Task Contract: TASK-003

- **Task ID:** `TASK-003`
- **Title:** Multi-Agent Collaboration Engine (Antigravity + OpenCode)
- **Status:** `APPROVED` *(final engineering approval received; zero Git mutations performed)*
- **Orchestrator:** Antigravity
- **Implementation Environments:** Antigravity + OpenCode **only** (no third-party coding agents)
- **Prerequisites:**
  - `TASK-001` (collaboration protocol, skill, handoff templates) — pending final status alignment
  - `TASK-002` (fail-closed `scripts/opencode_harness.py` exit codes `0`–`6`, `tests/unit/test_opencode_harness.py`, `.agents/agents/opencode-executor.md`) — **approved**

---

## 1. Objective

Design a reliable, minimal, fail-closed **Multi-Agent Collaboration Engine** using only **Antigravity** (orchestration, specialist planning, adversarial review, evaluation) and **OpenCode** (scoped implementation via `scripts/opencode_harness.py`).

The engine must support dependency-ordered sequential execution first (MVP), then opt-in bounded parallel execution in isolated Git worktrees, with strict single-author file ownership, independent adversarial review, deterministic evaluation metrics, failure recovery/reassignment, and explicit human approval gates.

---

## 2. Current Architecture & Verified Capabilities

### Antigravity Agent Inventory (`.agents/agents/`)
- `opencode-executor.md` — invokes `scripts/opencode_harness.py` (`read_file`, `run_command`), enforces allowlist and verbatim reporting.
- `patchproof-architect.md` — module boundaries, data models, trade-offs.
- `patchproof-python-engineer.md` — typed Python implementation guidance.
- `patchproof-qa-engineer.md` — TDD suites, edge cases, verification.
- `patchproof-reviewer.md` — independent adversarial reviewer (`read_file` only, `commandExecutionPolicy: "off"`).
- `patchproof-security-engineer.md` — threat modeling, Docker isolation, secrets hygiene.

### OpenCode Harness (`scripts/opencode_harness.py`)
- Single-task contract runner invoking `opencode run --standalone --title <title> -m <model> -f <prompt_file> [--auto]`.
- SHA-256 worktree snapshot (`git status --porcelain=v1 -z -uall`) and strict `--allow` guard (`allowlist_violation` / exit `5`).
- Fail-closed exit codes `0`–`6` (`passed`, `failed_verification`, `error`, `quota_exhausted`, `timeout`, `allowlist_violation`, `opencode_error`).
- Consistent 14-field JSON output schema with `exit_code`, `opencode_returncode`, `failure_reason`, `verification_status`, `changed_files`, `unexpected_files`, `checks`, `log_file`, `error_tail`.
- Model fallback chain across 4 free models with bounded retries (`--max-retries`, max `4`) and timeouts (`--timeout`, `30..900s`).

### Git Worktree State
- Currently 1 worktree: `C:/Users/ARNAV/OneDrive/Desktop/patchproof` at `0ff0574 [main]` with substantial pre-existing uncommitted work.

---

## 3. Verified Cross-Tool Orchestration Limitations

| Limitation | Empirical Evidence | Design Consequence |
| --- | --- | --- |
| **Shared OpenCode log/state (`EPERM` in sandbox)** | Even `opencode run --help` opens `C:\Users\ARNAV\.local\share\opencode\log\opencode.log`, failing with `PermissionDenied: EPERM` inside Antigravity's standard sandbox. | OpenCode runs require unsandboxed execution (user-approved); parallel OpenCode processes must be capped (default `max_parallel=2`) and tested for log/state contention. |
| **Shared free-model rate limits** | Default `opencode/*-free` models share quota pools (`429` / `quota_exhausted`). | Parallel workers amplify quota exhaustion; engine must support sequential default and bounded concurrency + clean fallback/reassignment. |
| **No native cross-tool RPC** | Antigravity and OpenCode communicate strictly via files, CLI args, exit codes, and JSON stdout. | All coordination must be file-based, deterministic, idempotent, and crash-safe (task manifest + JSON evidence records). |
| **Worktree ≠ security sandbox** | Per `AGENTS.md`, Git worktrees isolate files only — NOT processes, network, credentials, or host OS privileges. | Untrusted tests/code execution still require Docker isolation (`--network none`, caps, unprivileged UID). |
| **Dirty main worktree base** | `git worktree add` checks out committed `HEAD` (`0ff0574`), NOT uncommitted changes in the main repo. | Worktree-isolated parallel runs require an explicit clean commit/ref chosen by the human; never auto-commit or silently discard dirty files. |
| **`.agents/` excluded from `git status`** | Verified in `TASK-001` and `TASK-002`: `.agents/` files do not appear in `git status`. | Evaluation/review must explicitly check `.agents/` artifacts with `Test-Path` and `read_file`. |
| **No auto-merge / auto-commit** | Binding rule in `AGENTS.md` and `PROTOCOL.md`. | Merging/cherry-picking worktree outputs back to `main` is strictly human-approved. |

---

## 4. Target Architecture

```text
Human Engineer (Approves plan, base ref, parallel opt-in, merges, commits, pushes)
        │
        ▼
Antigravity Orchestrator (Task DAG planner, owner validator, dispatcher)
        │
        ├──▶ Task Manifest (JSON/YAML DAG: id, deps, role, allow, test, worktree, status)
        │
        ├──▶ Mode A (MVP): Sequential Runner ──▶ scripts/opencode_harness.py (main repo or 1 worktree)
        │
        ├──▶ Mode B (Phase 2): Parallel Runner (ThreadPool/asyncio, cap=2)
        │         ├── Worktree 1 (task-A, disjoint --allow) ──▶ opencode_harness.py
        │         └── Worktree 2 (task-B, disjoint --allow) ──▶ opencode_harness.py
        │
        ├──▶ Independent Adversarial Reviewer (Antigravity `patchproof-reviewer`, read-only)
        │
        └──▶ Separate Evaluation Engine (`scripts/eval_collaboration.py`, read-only metrics)
                  └── Reads structured JSON run records -> emits reproducible scorecard
```

---

## 5. Sequential vs. Parallel Execution Modes

| Mode | When Used | Isolation | Concurrency |
| --- | --- | --- | --- |
| **Sequential (MVP default)** | Dependent tasks, overlapping files, dirty main worktree, or low quota | Main repo (with strict SHA-256 allowlist guard) or a single dedicated worktree | `1` active OpenCode worker |
| **Parallel (Phase 2, opt-in)** | Independent DAG nodes with **provably disjoint** `allow` sets and a clean human-approved base commit | Dedicated `git worktree` + branch per task under a repo-external or ignored `.worktrees/` dir | Bounded `max_parallel` (default `2`, hard cap `4`) |

**Pre-flight DAG validation (fail-closed before launching any worker):**
1. Reject cycles in `depends_on` (topological sort check).
2. Reject unknown dependency IDs.
3. Reject overlapping `allow` paths between any two tasks that can run concurrently (not ordered by dependency path).
4. Reject `max_parallel > 4` or parallel execution when the requested base ref is uncommitted/missing.
5. Reject missing contract files, empty `allow` lists, or missing titles.

---

## 6. Concurrency and Git Isolation Rules

1. **Single Author per File:** No two concurrently running tasks may share any path in `allow` (checked deterministically before dispatch using normalized POSIX paths and directory-prefix checks).
2. **Worktree Lifecycle (Phase 2):**
   - Created only from an explicit human-approved base ref (`git worktree add -b pp/<run-id>/<task-id> <path> <base-ref>`).
   - Never created inside tracked source dirs.
   - Never force-removed (`--force`) if dirty or containing partial edits on failure — leave intact for inspection and human decision.
   - Never auto-merged, auto-rebased, auto-committed, or pushed.
3. **Dirty Worktree Protection:**
   - Pre-existing modified/deleted/untracked files in the main worktree are **immutable** to the engine.
   - No `git add`, `git commit`, `git push`, `git reset`, `git checkout .`, `git clean`, or `git stash` may be run automatically.
4. **Partial Failure Preservation:**
   - On `opencode_error` (`6`), `timeout` (`4`), or `allowlist_violation` (`5`), preserve all partial edits and record `changed_files` / `unexpected_files` in the run ledger.

---

## 7. Agent Roles & Communication Contracts

| Role | Environment | Permissions | Input Contract | Output Contract |
| --- | --- | --- | --- | --- |
| **Engineering Orchestrator** | Antigravity | Plan, read, dispatch, write task manifests/handoffs | User request + repo state | Validated task DAG + dispatch plan + human summary |
| **Specialist Implementer** | OpenCode (via `opencode-executor` → `opencode_harness.py`) | Write **only** `allow` files | Single task contract + `--allow` + `--test` | 14-field harness JSON (`exit_code` `0`–`6`) + log file |
| **Specialist QA / Test Agent** | OpenCode (separate task depending on impl) or Antigravity `patchproof-qa-engineer` | Write **only** assigned test files | Impl diff + acceptance criteria | Test files + `pytest` / assertion-density evidence |
| **Independent Adversarial Reviewer** | Antigravity (`patchproof-reviewer`) | **Read-only** (`commandExecutionPolicy: "off"`) | Diff + acceptance criteria + harness JSON | File/line findings ordered by severity; `PASS` / `CHANGES_REQUESTED` |
| **Evaluation Engine** | Standalone Python script (deterministic, read-only) | Read run ledgers & harness JSONs | Directory of structured run records | Reproducible metrics JSON/Markdown report |
| **Human Engineer** | Interactive | Final authority | Acceptance report + diffs | Approve/reject merges, commits, pushes, base refs, worktree cleanup |

**Separation of Duties:** The author of a task's implementation may never act as its adversarial reviewer or final approver.

---

## 8. Failure Recovery and Reassignment Policy

| Failure Status (Exit Code) | Automatic Action | Escalation / Reassignment |
| --- | --- | --- |
| `failed_verification` (`1`) | Harness retries up to `--max-retries` (max `4`) with failure output attached | Mark `CHANGES_REQUESTED`; dependent tasks stay `PENDING`/`BLOCKED`. |
| `error` (`2`) | Stop task immediately (bad config/missing binary) | Mark `BLOCKED`; no retry until Orchestrator/Human fixes input. |
| `quota_exhausted` (`3`) | Harness exhausts configured fallback models | Mark `BLOCKED`; allow manual reassignment to alternate model list or sequential retry later. |
| `timeout` (`4`) | Stop task immediately; preserve partial edits | Mark `BLOCKED`; reassign only after human/orchestrator inspects `changed_files` and scopes down task. |
| `allowlist_violation` (`5`) | Stop task immediately; preserve edits | Mark `BLOCKED`; never auto-revert; requires explicit human inspection. |
| `opencode_error` (`6`) | Stop task immediately; preserve partial edits | Mark `BLOCKED`; inspect `log_file` & `error_tail` (e.g., `EPERM` sandbox error). |
| Dependent task upstream failed | Do **not** launch downstream task | Mark downstream `SKIPPED_DEPENDENCY`. |

---

## 9. Separate Evaluation Engine & Metrics

A standalone, deterministic script (`scripts/eval_collaboration.py` — read-only, zero LLM calls) computes metrics strictly from recorded harness JSON payloads and review verdicts:

| Metric | Definition | Purpose |
| --- | --- | --- |
| `first_pass_rate` | Tasks passing on `attempts == 1` / total executed tasks | Measures contract clarity and model capability |
| `final_pass_rate` | Tasks ending in `passed` (`0`) / total executed tasks | Overall execution reliability |
| `retry_rate` | Tasks with `attempts > 1` / total executed tasks | Tracks churn before verification passes |
| `allowlist_violation_rate` | Tasks exiting `5` / total executed tasks | Boundary compliance (target: `0.0`) |
| `opencode_error_rate` | Tasks exiting `6` / total executed tasks | Infrastructure/CLI/sandbox failure rate |
| `quota_exhaustion_rate` | Tasks exiting `3` / total executed tasks | Rate-limit pressure (drives `max_parallel`) |
| `timeout_rate` | Tasks exiting `4` / total executed tasks | Task sizing health |
| `mean_attempts` | Mean `attempts` across executed tasks | Cost/latency efficiency |
| `mean_duration_s` | Mean wall-clock seconds per task | Scheduling & parallel speedup tracking |
| `false_pass_incidents` | Count of `exit_code == 0` later rejected for crash/unrun checks | Verifies fail-closed integrity (target: `0`) |
| `reviewer_rejection_rate` | Tasks passing harness (`0`) rejected by `patchproof-reviewer` | Measures gap between automated checks and adversarial review |

Per `AGENTS.md`: deterministic checks are absolute; no model confidence score may override fail-closed verification or evaluation counts.

---

## 10. Safety and Human Approval Gates

Explicit human approval is **mandatory** before:
1. Choosing the base commit/ref for Phase 2 parallel Git worktrees.
2. Enabling `parallel` mode (`max_parallel > 1`) outside the sandbox.
3. Passing `--auto` to OpenCode.
4. Merging, cherry-picking, or applying patches from any task worktree into `main`.
5. Staging, committing, pushing, resetting, stashing, or removing dirty worktrees.
6. Marking any task `APPROVED`.

---

## 11. Phased Implementation Plan (MVP First)

### Phase 1 — Minimal Viable Implementation (Recommended First Implementation Task)
1. **`scripts/collaboration_engine.py`** (sequential-only MVP):
   - Loads a JSON task manifest (DAG of tasks with `id`, `task_file`, `title`, `allow`, `test`, `depends_on`, `role`).
   - Validates DAG acyclicity, dependency existence, non-empty `allow`, and disjointness of `allow` sets across independent tasks.
   - Executes ready tasks **sequentially** via `scripts/opencode_harness.py` (no harness modifications!).
   - Writes structured run ledger JSON (`<out-dir>/run_summary.json`) and enforces `SKIPPED_DEPENDENCY` on upstream failure.
   - Supports `--dry-run` (validates manifest & prints execution plan without invoking OpenCode).
2. **`scripts/eval_collaboration.py`** (read-only evaluation engine):
   - Reads one or more `run_summary.json` / harness JSON files and emits the metrics table in Section 9 (JSON + Markdown).
3. **`tests/unit/test_collaboration_engine.py`**:
   - Mocked unit tests covering DAG cycle detection, overlapping-`allow` rejection, sequential dependency ordering, `SKIPPED_DEPENDENCY` propagation, partial failure preservation, `--dry-run`, and evaluation metric calculation.
4. **`docs/agent-collaboration/examples/manifest.example.json`**:
   - Minimal valid example manifest (no secrets, no live execution).

### Phase 2 — Deferred Until Phase 1 Is Verified & Approved
- Opt-in `--parallel` worker pool (`max_parallel` default `2`, hard cap `4`) with isolated `git worktree` provisioning from an explicit human-approved clean ref.
- OpenCode parallel log/state contention benchmark outside the sandbox.
- Automatic reassignment policy hooks for `quota_exhausted` (`3`) across alternate model lists.
- Optional Antigravity reviewer verdict ingestion into `eval_collaboration.py`.

---

## 12. Exact Allowed Files (Proposed for Phase 1 Implementation)

1. `scripts/collaboration_engine.py` *(new)*
2. `scripts/eval_collaboration.py` *(new)*
3. `tests/unit/test_collaboration_engine.py` *(new)*
4. `docs/agent-collaboration/examples/manifest.example.json` *(new)*

**Explicitly untouched in Phase 1:**
- `scripts/opencode_harness.py` (no modifications to existing harness!)
- `src/`
- All existing `tests/`
- `AGENTS.md`, `docs/agent-collaboration/PROTOCOL.md`, `ACTIVE_TASK.md`, `HANDOFF.md`, `TASK-002.md`
- `.agents/` (reuses existing `opencode-executor.md` and `patchproof-reviewer.md`)

---

## 13. Risks and Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Parallel OpenCode runs corrupt or lock shared `opencode.log` / local DB | Flaky crashes (`opencode_error` / `6`) | Defer parallel mode to Phase 2; benchmark concurrency explicitly before enabling. |
| Free-model rate limits trigger mass `quota_exhausted` (`3`) | Wasted time, incomplete DAG | Sequential MVP default; bounded `max_parallel=2` in Phase 2. |
| Worktree created from `HEAD` misses uncommitted local work | Confusing diffs / missing files | Require explicit clean base ref for Phase 2; document dirty-worktree reality upfront. |
| Reviewer shares context/bias with implementer | Missed regressions | Keep `patchproof-reviewer` read-only with independent diff inspection. |
| Scope creep into `opencode_harness.py` or auto-git merging | Regressions & safety violations | Keep Phase 1 as standalone scripts calling existing harness CLI; forbid all Git mutations. |
| Over-engineered orchestration before MVP proves value | Maintenance burden | Ship Phase 1 (sequential DAG + validator + ledger + metrics) first. |

---

## 14. Acceptance Criteria (Approved for Phase 1)

- [ ] `scripts/collaboration_engine.py` validates task DAGs fail-closed (rejects invalid manifests, cycles, unknown deps, empty `allow`, overlapping `allow` between concurrent-eligible tasks).
- [ ] Deterministic task planning: identical manifests and initial states produce identical topological execution order (tie-break deterministically by task `id`).
- [ ] Persistent `run_id` and per-task execution states stored in a structured JSON run ledger (`<out-dir>/run_summary.json` written atomically after each task transition).
- [ ] Idempotent resume behavior: resuming an existing `run_id` skips already `passed` tasks so completed tasks are never executed again accidentally; duplicate active/completed run attempts fail closed or no-op safely.
- [ ] Failed upstream dependencies propagate `SKIPPED_DEPENDENCY` to all downstream tasks without executing them.
- [ ] Phase 1 executes **strictly sequentially**; no parallel execution, no Git worktree provisioning, and no automatic reassignment are implemented.
- [ ] `--dry-run` outputs the deterministic execution plan and `run_id` without invoking OpenCode or mutating files.
- [ ] Sequential execution invokes `scripts/opencode_harness.py` as a subprocess (`shell=False`, `stdin=DEVNULL`) without modifying harness code, and records actual structured JSON execution records (exit codes, `opencode_returncode`, `failure_reason`, `changed_files`, `unexpected_files`, `checks`, `verification_status`, `log_file`, `error_tail`, `duration_s`).
- [ ] Engine never executes `git add`, `commit`, `push`, `merge`, `reset`, `clean`, or `stash`, and never marks any task `APPROVED`.
- [ ] `scripts/eval_collaboration.py` deterministically computes all metrics in Section 9 **strictly from structured execution records** (never agent self-reports, zero LLM calls) and gracefully handles missing evidence, corrupted JSON, or incomplete records without crashing or fabricating zero-error passes.
- [ ] `tests/unit/test_collaboration_engine.py` covers (all mocked, no real OpenCode CLI):
  - [ ] Invalid manifests (missing fields, duplicate IDs, bad JSON, malformed types)
  - [ ] Cyclic dependencies
  - [ ] Unknown dependencies
  - [ ] Overlapping file ownership
  - [ ] Empty allowlists
  - [ ] Failed execution (non-zero harness exit codes preserved)
  - [ ] Dependency failure propagation (`SKIPPED_DEPENDENCY`)
  - [ ] Interrupted orchestration and idempotent resume
  - [ ] Duplicate run prevention (completed tasks never re-executed)
  - [ ] Corrupted or incomplete execution records
  - [ ] Evaluator handling of missing evidence
- [ ] `docs/agent-collaboration/examples/manifest.example.json` is valid, minimal, and contains no secrets.
- [ ] `ruff check`, `mypy --strict`, `pytest -q tests/unit/test_collaboration_engine.py`, and `git diff --check` all exit `0`.
- [ ] Zero existing files (including `scripts/opencode_harness.py` and all pre-existing dirty work) are modified.

---

## 15. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- No source code, harness code, or existing tests were modified.
- No Git staging, commit, push, reset, or stash was performed.
- All pre-existing uncommitted work remains untouched.
- **Next Step:** Review and approve (or narrow/adjust) Phase 1 scope, allowed files, and acceptance criteria before implementation begins.
