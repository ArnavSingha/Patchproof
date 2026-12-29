# Agent Handoff Log

This document records structured handoffs, verification evidence, failure reports, and orchestrator review decisions between **Antigravity** (Engineering Orchestrator) and **OpenCode** (Implementation Agent) under [PROTOCOL.md](PROTOCOL.md).

---

## Current Task Handoff

- **Task ID:** `TASK-001`
- **Title:** Establish Reliable Antigravity + OpenCode Collaboration Infrastructure
- **Status:** `READY_FOR_REVIEW`
- **Prepared By:** Antigravity (Engineering Orchestrator)
- **Assigned To:** OpenCode (Implementation Agent) — *executed via `scripts/opencode_harness.py`*
- **Contract:** [ACTIVE_TASK.md](ACTIVE_TASK.md)

### Orchestrator Preparation Summary
- Read `AGENTS.md` and inspected `scripts/opencode_harness.py` (allowlist guard, SHA-256 snapshot, model fallback, retry bounds, exit codes `0`–`5`, and verification gates).
- Inspected current Git state (`HEAD` = `0ff0574`) and documented all pre-existing uncommitted changes as protected.
- Created the four allowed infrastructure files:
  - `docs/agent-collaboration/PROTOCOL.md`
  - `.agents/skills/prepare-opencode-task/SKILL.md`
  - `docs/agent-collaboration/ACTIVE_TASK.md`
  - `docs/agent-collaboration/HANDOFF.md`
- No source code was modified. No Git staging/commit/push occurred.

### OpenCode Execution Record (`TASK-001`)
- **Delegation Note:** No `opencode-executor` subagent or PowerShell (`*.ps1`) harness exists in this repository; executed directly through `scripts/opencode_harness.py`.
- **Attempt 1 (sandboxed):** `python scripts/opencode_harness.py --task docs/agent-collaboration/ACTIVE_TASK.md --allow ... --title "TASK-001: Agent Collaboration Infrastructure" --max-retries 1 --timeout 180`
  - Log: `C:\Users\ARNAV\AppData\Local\Temp\opencode-harness-kemhbpld\attempt_0_opencode_nemotron-3.5-lightning-free.log`
  - Result: **FAIL (log inspection)** — OpenCode crashed with `PermissionDenied: EPERM: operation not permitted, open 'C:\Users\ARNAV\.local\share\opencode\log\opencode.log'`.
  - **Harness Defect Found (out of scope for `TASK-001`):** `scripts/opencode_harness.py` did not check `proc.returncode != 0` for non-quota errors, so it falsely reported `"status": "passed"` even though OpenCode crashed.
- **Attempt 2 (unsandboxed, authorized execution):** same command outside the sandbox.
  - Model: `opencode/nemotron-3.5-lightning-free`
  - Attempts: `1` | Switches: `[]` | Exit code: `0` | Status: `passed`
  - Changed files: `[]` (all 4 allowed files already existed and passed OpenCode's checks)
  - Checks: `git_diff_check` (`passed: true`, `returncode: 0`)
  - Log: `C:\Users\ARNAV\AppData\Local\Temp\opencode-harness-2vtvwhtg\attempt_0_opencode_nemotron-3.5-lightning-free.log`
  - OpenCode verified all 4 files with `Read`, `git status --short`, `python scripts/opencode_harness.py --dry-run ...`, `git diff --check`, and `Test-Path`. OpenCode did not modify any file (including `HANDOFF.md`), so the orchestrator recorded these execution results here.

### Independent Orchestrator Verification (`TASK-001`)
- **Review Status:** Pending human approval (**not** auto-approved).
- **Files verified on disk (`Test-Path`):** `True` for all 4 allowed files.
- **Untracked files check (`git status --short -uall docs/agent-collaboration .agents/skills/prepare-opencode-task`):**
  - `?? docs/agent-collaboration/ACTIVE_TASK.md`
  - `?? docs/agent-collaboration/HANDOFF.md`
  - `?? docs/agent-collaboration/PROTOCOL.md`
  - `.agents/skills/prepare-opencode-task/SKILL.md` exists on disk (`.agents/` is ignored/excluded from `git status`).
- **Pre-existing dirty worktree:** Intact; zero files outside the 4 allowed paths were modified, reverted, or deleted.
- **Whitespace/conflict check (`git diff --check`):** exited `0` (only pre-existing CRLF warnings on `src/patchproof/sandbox/parser.py`, `tests/unit/sandbox/test_concurrent_staging.py`, and `tests/unit/sandbox/test_parser.py`).
- **Git mutations:** None (no staging, commit, push, reset, or stash).
- **Known follow-up (separate task, outside `TASK-001` scope):** Fix `scripts/opencode_harness.py` to fail closed when `proc.returncode != 0` even if the error does not match `QUOTA_MARKERS`.

---

## TASK-002 Implementation Handoff

- **Task ID:** `TASK-002`
- **Title:** Reliable Agent Execution & Delegation
- **Status:** `READY_FOR_APPROVAL` *(final independent review passed; awaiting human approval — **not** `APPROVED`)*
- **Contract:** [TASK-002.md](TASK-002.md)

### Files Created / Modified
1. `scripts/opencode_harness.py` (modified; was untracked) — added exit-code constants (`0`–`6`), `_tail`, `_emit_result`, `_safe_snapshot_diff`, fail-closed `opencode_error` (`6`) branch on non-zero non-quota exits, `FileNotFoundError` handling (`error` / `2`), partial-edit snapshot reporting on crash/timeout without reverting, and consistent structured JSON output schema where `exit_code` matches process return code.
2. `tests/unit/test_opencode_harness.py` (new, `??` untracked) — 8 mocked unit tests (no real OpenCode CLI or network calls) covering non-zero non-quota exit (`6`), partial edits preserved on crash, quota/429 fallback & exhaustion (`3`), timeout (`4`), allowlist violation (`5`), verification failure retries (`1`), successful execution (`0`), and missing task/binary (`2`).
3. `.agents/agents/opencode-executor.md` (new; `.agents/` excluded from `git status`) — real Antigravity subagent definition invoking `scripts/opencode_harness.py` with strict allowlist, verbatim logging, no Git mutations, and no auto-approval.
4. `docs/agent-collaboration/PROTOCOL.md` (modified; was untracked) — restricted edit adding exit code `6` (`opencode_error`) and the execution-to-handoff status transition table.
5. `docs/agent-collaboration/HANDOFF.md` (modified; was untracked) — appended this `TASK-002` execution record without altering `TASK-001` history.

### Verification Evidence (Verbatim Exit Codes & Summaries)
- `ruff check scripts/opencode_harness.py tests/unit/test_opencode_harness.py` -> `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict scripts/opencode_harness.py tests/unit/test_opencode_harness.py` -> `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
- `pytest -q tests/unit/test_opencode_harness.py` -> `PYTEST_EXIT=0` (`........ [100%]`, 8 passed; note benign `pyreadline3` teardown warning on Windows Python 3.13)
- `python scripts/opencode_harness.py --dry-run --task docs/agent-collaboration/TASK-002.md --allow ... --test tests/unit/test_opencode_harness.py --title "TASK-002: Reliable Agent Execution & Delegation"` -> `DRY_RUN_EXIT=0` (`status="dry_run"`, `exit_code=0`, `verification_status="skipped"`, all structured fields present)
- `git diff --check` -> `DIFF_CHECK_EXIT=0` (only pre-existing CRLF warnings on 3 unrelated files)
- `Test-Path .agents/agents/opencode-executor.md` -> `True`
- `git status --short` -> matches pre-execution snapshot except new `?? tests/unit/test_opencode_harness.py`; zero unrelated dirty files modified, reverted, or deleted.
- **Git mutations:** None (no staging, commit, push, reset, or stash).

---

## TASK-003 Phase 1 Execution Record (`BLOCKED`)

- **Task ID:** `TASK-003` (Phase 1 MVP)
- **Status:** `BLOCKED` *(not approved; partial output preserved for human decision)*
- **Contract:** [TASK-003.md](TASK-003.md)
- **Harness Result:** `status="timeout"`, `exit_code=4`, `opencode_returncode=null`, `failure_reason="timeout"`, `model_used="opencode/nemotron-3.5-lightning-free"`, `attempts=1`, `verification_status="skipped"`, `error_tail="OpenCode attempt timed out after 240s."` (wall-clock `23m24s` due to Windows subprocess teardown).
- **Log Dir:** `C:\Users\ARNAV\AppData\Local\Temp\opencode-harness-crj4e_e6` (`log_file: null` because of timeout)

### Approved Files Created by OpenCode
- `scripts/collaboration_engine.py`
- `scripts/eval_collaboration.py`
- `tests/unit/test_collaboration_engine.py`
- `docs/agent-collaboration/examples/manifest.example.json`

### Unexpected / Out-of-Scope Files Created by OpenCode (Preserved, NOT Deleted)
- Root scratch scripts (5): `fix_ce.py`, `fix_ce2.py`, `fix_ruff.py`, `fix_ruff2.py`, `test_mock.py`
- Root run-output dirs (33): `run_<uuid>/run_summary.json`

### Independent Verification Results
- `pytest -q tests/unit/test_collaboration_engine.py` -> `PYTEST_EXIT=0` (`24 passed`; benign `pyreadline3` teardown warning)
- `ruff check scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` -> `RUFF_EXIT=1` (`19 errors`, 18 auto-fixable, in `tests/unit/test_collaboration_engine.py`)
- `mypy --strict scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` -> `MYPY_EXIT=2` (`Source file found twice under different module names: "collaboration_engine" and "scripts.collaboration_engine"`)
- `git diff --check` -> `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- **Pre-existing dirty worktree:** Intact; zero pre-existing files modified or deleted.
- **Unmodified harness:** `scripts/opencode_harness.py` was not modified.
- **Git mutations:** None (no staging, commit, push, reset, or stash).

### Recommended Next Action
1. Authorize cleanup of the 5 root scratch scripts and 33 `run_<uuid>/` directories created by OpenCode (all untracked).
2. Fix the 19 `ruff` errors and `mypy --strict` module-naming issue (via `importlib` loading as in `tests/unit/test_opencode_harness.py`), then re-run `ruff`, `mypy --strict`, and `pytest`.

### Controlled Recovery Execution (`READY_FOR_REVIEW`)
- **Artifact inspection (Decision 1 — none deleted/moved/modified):**
  - **5 root scratch scripts** (`fix_ce.py`, `fix_ce2.py`, `fix_ruff.py`, `fix_ruff2.py`, `test_mock.py`, timestamps `04:25:18`–`04:32:17`): one-off temporary helper scripts from OpenCode trying to fix Ruff/mocking (`fix_ruff2.py` even ends with stray literal `PYEOF`). **Zero unique implementation value.**
  - **36 `run_<uuid>/` directories** (33 logged at timeout + 3 created during OpenCode's trailing runs between `04:20` and `04:27`): generated test-output artifacts containing `run_summary.json` with `"failure_reason": "task_file_not_found"` because `CollaborationEngine` defaulted `out_dir` to `Path.cwd() / f"run_{self.run_id}"`. **Zero unique implementation value.**
- **Timeout investigation (Decision 3 — `scripts/opencode_harness.py` NOT modified):**
  - In `_run_subprocess()` (`scripts/opencode_harness.py:135-152`), `subprocess.run(..., capture_output=True, timeout=240)` sends `TerminateProcess` only to the immediate wrapper (`opencode.cmd`), **not** its child process tree (`opencode.exe` and descendants) on Windows.
  - Because surviving children kept stdout/stderr pipe handles open, `subprocess.run()`'s internal `communicate()` blocked until the orphaned OpenCode process finished writing `fix_ce2.py` at `04:32:17` (wall-clock `23m24s` vs `240s` timeout).
  - Recommended future fix (separate task): `CREATE_NEW_PROCESS_GROUP` + `taskkill /T /F /PID <pid>` on timeout.
- **Fixes applied strictly inside the 4-file allowlist (Decision 2):**
  - `scripts/collaboration_engine.py`: added missing return annotations on `_compute() -> None` and `_compute_local() -> None`, typed `visited: set[str]`, and renamed `result` → `validation_errors` in `main()`'s `--dry-run` branch (eliminating all 7 `mypy --strict` errors).
  - `scripts/eval_collaboration.py`: parameterized bare `dict` annotations as `dict[str, Any]`, fixed `_format_metrics_table()` row join bug (`| {name} | {value} |`), and fixed `main()` reassigning `paths: list[str] | None` to `list[Path]`.
  - `tests/unit/test_collaboration_engine.py`: fixed all 19 Ruff errors, missing `Any` import, dual-module `mypy` clash (loaded via `importlib`), `main([str(summary_path)])` arg type, and isolated `out_dir=tmp_path / "out"` so tests no longer pollute repo root.
  - `docs/agent-collaboration/examples/manifest.example.json`: untouched (already valid JSON).
- **Verification results (Decision 4):**
  - `ruff check scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `MYPY_EXIT=0` (`Success: no issues found in 3 source files`)
  - `pytest -q tests/unit/test_collaboration_engine.py` → `PYTEST_T3_EXIT=0` (`24 passed`)
  - `pytest -q tests/unit/test_opencode_harness.py` → `PYTEST_REG_EXIT=0` (`8 passed`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Unexpected artifacts check: all 5 scratch scripts (`True` × 5) and all 36 `run_*` directories remain untouched.
  - Pre-existing dirty worktree: intact. Git mutations: none.
- **Honest functional review notes (for human decision before `APPROVED`):**
  - `_paths_overlap()` includes an extra filename-prefix heuristic (`scripts/collaboration_engine.py:72-91`) that may false-positive on sibling files sharing a prefix.
  - Cross-process `--resume` / loading an existing `run_summary.json` is not yet wired into `CollaborationEngine` (only in-memory `PASSED` skip guard exists).
  - Unit tests cover validation/sorting/metrics (24 tests) but do not yet add mocked subprocess tests for failed execution, `SKIPPED_DEPENDENCY` propagation, or cross-process resume.

### Functional Corrections Applied (`READY_FOR_REVIEW`)
1. **Path ownership (`scripts/collaboration_engine.py`):** Replaced `_paths_overlap()`'s filename-prefix heuristic with strict normalized POSIX path-component prefix comparison (`parts1[:shorter] == parts2[:shorter]`). Sibling names like `src/app.py` vs `src/app_v2.py` and `src/sub` vs `src/sub2/file.py` no longer conflict; actual parent/child overlaps like `src` vs `src/app.py` and `src/sub/` vs `./src/sub/nested/file.py` are detected.
2. **Persistent orchestration state & fail-closed cross-process resume (`scripts/collaboration_engine.py`):**
   - Added `VALID_STATES`, optional `run_id` / `resume` parameters on `CollaborationEngine.__init__`, and CLI flags `--run-id` / `--resume`.
   - Added `_load_persisted_state()` validating JSON object structure, `run_id`, `states` (all values in `VALID_STATES`), `execution_records`, and explicit `run_id` match — failing closed with `ValueError` on corrupted/incomplete ledgers.
   - Refuses duplicate execution when `run_summary.json` already exists and `resume=False`.
   - Updated `plan_execution()` to preserve persisted states (`setdefault("PENDING")`) instead of overwriting them.
   - Persists `RUNNING` atomically before `_invoke_harness()`, resets interrupted `RUNNING` tasks to `PENDING` on resume, skips already `PASSED` tasks, and re-propagates `SKIPPED_DEPENDENCY` from failed tasks.
3. **New mocked tests (`tests/unit/test_collaboration_engine.py`):** Added 7 tests (total **31 passed**): component-boundary overlap checks, OpenCode execution failure (`exit_code=6`), `SKIPPED_DEPENDENCY` propagation (`t1 -> t2 -> t3`), cross-process resume, duplicate execution prevention, interrupted `RUNNING` task recovery, and corrupted/incomplete/mismatched run-state fail-closed checks.
4. **Verification results (exact):**
   - `ruff check scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `RUFF_EXIT=0` (`All checks passed!`)
   - `mypy --strict --explicit-package-bases scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `MYPY_EXIT=0` (`Success: no issues found in 3 source files`)
   - `pytest -q tests/unit/test_collaboration_engine.py` → `PYTEST_T3_EXIT=0` (`31 passed`)
   - `pytest -q tests/unit/test_opencode_harness.py` → `PYTEST_REG_EXIT=0` (`8 passed`)
   - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
   - Unexpected artifacts preserved untouched: 5 scratch scripts (`True` × 5), `36` `run_*` directories.
   - `scripts/opencode_harness.py` and all pre-existing dirty files untouched; no Git mutations.

### Crash-Window Reliability Review (`READY_FOR_APPROVAL`)
- **Vulnerability confirmed:** Previously, `_load_persisted_state()` blindly reset persisted `RUNNING` tasks to `PENDING`. If the orchestrator crashed after `_invoke_harness()` succeeded but before `_write_run_summary()` persisted `PASSED`, restarting with `resume=True` could execute the same task twice.
- **Fix implemented (strictly within the 4-file allowlist):**
  - Added `NEEDS_RECONCILIATION` to `VALID_STATES` in `scripts/collaboration_engine.py`.
  - On resume, any persisted `RUNNING` task is reconciled **strictly from persisted harness evidence** (`execution_records[task_id]`): `exit_code == 0` with `verification_status == "passed"` (or `status == "passed"`) → `PASSED`; non-zero `exit_code` → `FAILED`; missing/ambiguous evidence → `NEEDS_RECONCILIATION` (never automatically re-executed; downstream tasks blocked).
  - Added explicit retry opt-in `allow_retry_ambiguous=False` / `--allow-retry-ambiguous` required before any `NEEDS_RECONCILIATION` task may be retried.
  - Added atomic lock file guard (`<out_dir>/run.lock` via `os.O_CREAT | os.O_EXCL | os.O_WRONLY`) to fail closed on concurrent run/resume attempts, released in `finally`.
- **Tests added (`tests/unit/test_collaboration_engine.py` — total 33 passed):**
  - Updated `test_interrupted_running_task_requires_reconciliation` (blocks without authorization, executes once with `allow_retry_ambiguous=True`).
  - Added `test_crash_after_harness_success_before_passed_persistence` (covers both ambiguous crash → `NEEDS_RECONCILIATION` with zero double-execution and evidence-present crash → reconciles to `PASSED` without rerunning).
  - Added `test_concurrent_resume_prevented_by_lock` (pre-held `run.lock` fails closed with `ValueError`).
- **Final verification results:**
  - `ruff check scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `MYPY_EXIT=0` (`Success: no issues found in 3 source files`)
  - `pytest -q tests/unit/test_collaboration_engine.py` → `PYTEST_T3_EXIT=0` (`33 passed`)
  - `pytest -q tests/unit/test_opencode_harness.py` → `PYTEST_REG_EXIT=0` (`8 passed`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Unexpected artifacts preserved untouched: 5 scratch scripts (`True` × 5), `36` `run_*` directories.
  - `scripts/opencode_harness.py` and all pre-existing dirty files untouched; no Git mutations.
  - **Final status:** `APPROVED` *(final engineering approval received; zero Git mutations performed).*

### Stale Lock Reliability Fix (`READY_FOR_APPROVAL`)
- **Vulnerability confirmed:** Previous `O_CREAT | O_EXCL` lock file permanently blocked resume if the lock-holding process terminated abruptly before `finally` unlinked `run.lock`.
- **Fix implemented (strictly within the 4-file allowlist):**
  - Replaced `_acquire_lock()` / `_release_lock()` in `scripts/collaboration_engine.py` with OS-level non-blocking exclusive file locks:
    - Windows: Win32 `kernel32.LockFileEx(LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY)` on `<out_dir>/run.lock` (instant contention failure, zero retry/sleep delay).
    - POSIX: `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)` on `<out_dir>/run.lock`.
  - Lock liveness is enforced by the OS kernel (released automatically on abrupt termination / `SIGKILL` / `TerminateProcess`), eliminating both stale locks and PID-reuse races.
  - Lock file is **never** unlinked on release (only unlocked and closed), preventing open/unlink/recreate races.
  - Diagnostic metadata (`pid:run_id`) is written for inspection only, never used for liveness checks.
- **Tests updated/added (`tests/unit/test_collaboration_engine.py` — total 34 passed):**
  - Updated `test_concurrent_resume_prevented_by_lock` to spawn a real child process holding the OS lock and verify immediate fail-closed `ValueError` (also fixed pipe-read deadlock where reading `stderr` waited for child exit).
  - Added `test_stale_lock_released_on_abrupt_process_termination` to kill the real child lock holder (`proc.kill()`), confirm `run.lock` still exists on disk, and verify resume succeeds immediately.
- **Final verification results (total runtime 10s):**
  - `ruff check scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/collaboration_engine.py scripts/eval_collaboration.py tests/unit/test_collaboration_engine.py` → `MYPY_EXIT=0` (`Success: no issues found in 3 source files`)
  - `pytest -q tests/unit/test_collaboration_engine.py` → `PYTEST_T3_EXIT=0` (`34 passed`)
  - `pytest -q tests/unit/test_opencode_harness.py` → `PYTEST_REG_EXIT=0` (`8 passed`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Unexpected artifacts preserved untouched: 5 scratch scripts (`True` × 5), `36` `run_*` directories.
  - `scripts/opencode_harness.py` and all pre-existing dirty files untouched; no Git mutations.
  - **Final status:** `APPROVED` *(final engineering approval received; zero Git mutations performed).*

---

## TASK-004 Phase 1 Implementation Record (`READY_FOR_REVIEW`)

- **Task ID:** `TASK-004` (Phase 1 — standalone `process_safety.py` + tests)
- **Status:** `READY_FOR_REVIEW` *(not auto-approved; zero Git mutations)*
- **Contract:** [TASK-004.md](TASK-004.md)
- **OpenCode execution note:** Attempted via `scripts/opencode_harness.py` (`task-287`, `--max-retries 1 --timeout 300`); OpenCode exceeded 360s without creating either file (reproducing the exact orphaned-child timeout hang `TASK-004` fixes), so `task-287` was cancelled cleanly and confirmed zero files created. Antigravity then implemented Phase 1 directly within the strict 2-file allowlist.

### Exact Files Created (Strict 2-File Phase 1 Allowlist)
1. `scripts/process_safety.py` (new, `??` untracked) — Windows Job Object launch (`CreateProcessW` with `CREATE_SUSPENDED`, non-inheritable `job_handle` via `SetHandleInformation(..., HANDLE_FLAG_INHERIT, 0)`, `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, retains `hThread`, assigns `hProcess` via `AssignProcessToJobObject`, resumes `hThread`, closes `hThread` in `finally`), actual Win32 error reporting (`use_last_error=True`), explicit `windows_taskkill_fallback` (never silently downgraded), POSIX process-group launch/kill (`start_new_session=True` + `os.killpg`), bounded cleanup & daemon pipe readers (`cleanup_timeout_s` clamped `1.0..15.0`), unique per-run/per-attempt temp dirs (never auto-deleted), read-only artifact provenance helper, and explicit monitoring-vs-write-prevention disclaimer.
2. `tests/unit/test_process_safety.py` (new, `??` untracked) — 7 tests covering clean exit & temp-dir isolation, unique temp dirs, read-only artifact provenance preserving files, real Windows parent+grandchild bounded timeout termination, real Windows Job Object kill-on-close, explicit Win32 fallback reporting on simulated assign failure, and POSIX process-group test (skipped cleanly on Windows).

### Verification Results (Exact)
- `ruff check scripts/process_safety.py tests/unit/test_process_safety.py` → `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict --explicit-package-bases scripts/process_safety.py tests/unit/test_process_safety.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
- `pytest -vv tests/unit/test_process_safety.py` → `PYTEST_PS_EXIT=0` (`6 passed, 1 skipped in 1.84s`; POSIX test skipped on Windows)
- `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- **Safety confirmed:** `scripts/opencode_harness.py`, `tests/unit/test_opencode_harness.py`, `scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, all 5 scratch scripts (`True` × 5), all `36` `run_*` directories, and all pre-existing dirty files remain untouched. Zero Git mutations.

### Strict Containment Policy & Independent Review (`READY_FOR_APPROVAL`)
- **Bootstrap exception documented:** `TASK-004` Phase 1 (`scripts/process_safety.py`, `tests/unit/test_process_safety.py`) was originally implemented by **Antigravity** (not OpenCode) because OpenCode via the unmodified `scripts/opencode_harness.py` (`task-287`) exceeded 360s without creating either file — reproducing the exact orphaned-child timeout hang `TASK-004` solves.
- **Strict containment policy implemented (strictly within the 2-file allowlist):**
  - Added `ContainmentRequiredError` and `require_containment: bool = True` (default) on `run_contained_process()`.
  - Added `CONTAINMENT_GUARANTEES`, `containment_guarantee`, and `is_degraded` on `ProcessRunResult`:
    - `windows_job_object` → `kernel_process_tree` (`is_degraded=False`)
    - `posix_process_group` → `kernel_process_group` (`is_degraded=False`)
    - `windows_taskkill_fallback` → `degraded_best_effort` (`is_degraded=True`)
    - `uncontained_fallback` → `uncontained` (`is_degraded=True`)
  - With `require_containment=True`, Job Object creation or assignment failure terminates the **still-suspended** process (never resumes it uncontained) and raises `ContainmentRequiredError` with the actual Win32 error code.
  - With `require_containment=False`, degraded `windows_taskkill_fallback` is explicitly authorized and reported with `is_degraded=True` and `containment_error`.
- **Independent OpenCode read-only review attempts (live dogfood proof of `scripts/process_safety.py`!):**
  - Attempt 1 (`task-328`, `opencode/nemotron-3.5-lightning-free`, `timeout_s=120s`): read both files, then timed out at 120s. Our new **Windows Job Object** terminated the entire `opencode.cmd` → `opencode.exe` tree in **`0.003s`** (`MODE=windows_job_object`, `GUARANTEE=kernel_process_tree`, `DEGRADED=False`, `CLEANUP=forced_kill`).
  - Attempt 2 (`task-332`, `opencode/deepseek-v4.1-flash-free`, `timeout_s=120s`): timed out at 120s; again terminated cleanly in **`0.003s`** (`MODE=windows_job_object`, `CLEANUP=forced_kill`).
  - Result: **2-for-2 live proof** reducing OpenCode timeout teardown from `23m24s` to `2m1s` (`0.003s` cleanup). No written review findings were emitted by OpenCode due to free-model timeout.
- **Direct Antigravity adversarial self-audit (6 categories):**
  1. *Windows API / handle management:* Valid minor note — `CreateProcessW` uses `bInheritHandles=True` relying on explicit `SetHandleInformation(..., 0)` for `job_handle` and read-ends; hardening with `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` is recommended in a follow-up for maximum defense-in-depth. Also `k32.OpenProcess`/`CreateJobObjectW` return types could explicitly set `restype`/`argtypes` for 64-bit pointer safety (note `HANDLE` casts work on CPython 3.13 x64 today).
  2. *Process-tree termination:* Verified real parent+grandchild termination and kill-on-close on Windows; fallback `taskkill /T /F` is properly flagged `degraded_best_effort`.
  3. *Timeout / pipe deadlocks:* Daemon reader threads + bounded `join` + forced pipe close prevent hangs; verified twice against real `opencode.cmd` → `opencode.exe` trees (`0.003s` cleanup).
  4. *Cleanup resource leaks:* `hThread`, `hProcess`, `job_handle`, and pipe descriptors are closed in `finally` paths; `ContainmentRequiredError` path kills the suspended process before closing handles.
  5. *Portability:* POSIX path (`start_new_session=True` + `os.killpg`) is implemented and cleanly skipped on Windows; needs execution on a Linux/macOS CI runner to verify empirically.
  6. *Missing tests:* Windows nested-job denial (`ERROR_ACCESS_DENIED`), `cleanup_timeout` status when an unkillable pipe lingers, and live POSIX CI execution remain follow-up test candidates.
- **Final verification results:**
  - `ruff check scripts/process_safety.py tests/unit/test_process_safety.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/process_safety.py tests/unit/test_process_safety.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_process_safety.py` → `PYTEST_PS_EXIT=0` (`8 passed, 1 skipped in 1.87s`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - All 5 scratch scripts, all `36` `run_*` dirs, `scripts/opencode_harness.py`, and pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` *(Phase 1 received final engineering approval; zero Git mutations performed).*
  - **Preserved Phase 1 limitations:**
    1. POSIX integration validation remains pending on Linux/macOS CI.
    2. Two of the three focused OpenCode reviews (`r1_winapi`, `r2_tree`) timed out and are **not** completed reviews; only `r3_posix_tests` completed.
    3. POSIX process groups (`os.killpg`) are **not** a complete security boundary (and have no kernel `KILL_ON_JOB_CLOSE` equivalent).

### Final Corrections: Win32 Type Safety, `STARTUPINFOEXW` & Focused Reviews (`READY_FOR_APPROVAL`)
- **Correction 1 — 64-bit Win32 API type safety (`scripts/process_safety.py`):**
  - Cached `_win_kernel32()` (`use_last_error=True`) now explicitly declares `argtypes` and `restype` for all 14 `kernel32` functions (`CreateJobObjectW`, `SetHandleInformation`, `SetInformationJobObject`, `AssignProcessToJobObject`, `TerminateJobObject`, `TerminateProcess`, `CloseHandle`, `ResumeThread`, `WaitForSingleObject`, `GetExitCodeProcess`, `InitializeProcThreadAttributeList`, `UpdateProcThreadAttribute`, `DeleteProcThreadAttributeList`, `CreateProcessW`), using pointer-sized `wintypes.HANDLE` / `c_void_p` / `c_size_t`.
  - Also added explicit `argtypes`/`restype` on `OpenProcess`, `GetExitCodeProcess`, and `CloseHandle` in `tests/unit/test_process_safety.py`.
- **Correction 2 — Handle-inheritance lockdown (`scripts/process_safety.py`):**
  - Added `_STARTUPINFOEXW`, `EXTENDED_STARTUPINFO_PRESENT`, and `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` whitelisting **only** `(h_nul, h_out_w, h_err_w)`.
  - Calls `DeleteProcThreadAttributeList(attr_buf)` unconditionally in `finally` and closes all pipe/process/job handles on every error path.
  - Real test `test_windows_handle_list_prevents_unlisted_handle_leak` explicitly marks a `secret.txt` handle inheritable and verifies via `GetFinalPathNameByHandleW` in the child that it prints `BLOCKED` (never leaked).
- **Correction 3 — Focused read-only OpenCode reviews (`task-359`, under Windows Job Object runner, `timeout_s=60s` each):**
  - `r1_winapi`: timed out at `60s` → killed cleanly in **`0.003s`** (`CLEANUP=forced_kill`, `MODE=windows_job_object`).
  - `r2_tree`: timed out at `60s` → killed cleanly in **`0.002s`** (`CLEANUP=forced_kill`, `MODE=windows_job_object`).
  - `r3_posix_tests`: **completed cleanly (`RC=0`, `CLEANUP=clean`, `0.000s`)** — 5 findings independently assessed by Antigravity:
    1. *Single POSIX test:* **Valid** (run/expand on Linux/macOS CI).
    2. *No POSIX FD-leak test:* **Partially valid** (POSIX `close_fds=True` regression test is reasonable on Linux/macOS; `HANDLE_LIST` itself is Windows-only).
    3. *No POSIX kill-on-close test:* **Invalid (platform mismatch)** — POSIX `os.killpg` has no kernel `KILL_ON_JOB_CLOSE` equivalent.
    4. *No POSIX degraded-fallback test:* **Invalid** — `_run_posix()` has no degraded fallback mode.
    5. *No cross-platform consistency test:* **Valid (nice-to-have)** — verify identical `ProcessRunResult` contract on CI.
  - **Zero files modified** by OpenCode during review.
- **Final verification results:**
  - `ruff check scripts/process_safety.py tests/unit/test_process_safety.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/process_safety.py tests/unit/test_process_safety.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_process_safety.py` → `PYTEST_PS_EXIT=0` (`10 passed, 1 skipped in 1.95s`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - All 5 scratch scripts, all `36` `run_*` directories, `scripts/opencode_harness.py`, and all pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` *(Phase 1 received final engineering approval; zero Git mutations performed).*
  - **Preserved Phase 1 limitations:**
    1. POSIX integration validation remains pending on Linux/macOS CI.
    2. Two of the three focused OpenCode reviews (`r1_winapi`, `r2_tree`) timed out and are **not** completed reviews; only `r3_posix_tests` completed.
    3. POSIX process groups (`os.killpg`) are **not** a complete security boundary (and have no kernel `KILL_ON_JOB_CLOSE` equivalent).

---

## TASK-004 Phase 2 Implementation Record (`READY_FOR_REVIEW`)

- **Task ID:** `TASK-004-PHASE2`
- **Status:** `READY_FOR_REVIEW` *(not auto-approved; zero Git mutations)*
- **Contract:** [TASK-004-PHASE2.md](TASK-004-PHASE2.md)

### Exact Code Files Modified (Strict 2-File Allowlist)
1. `scripts/opencode_harness.py` — delegates OpenCode execution to `scripts/process_safety.py:run_contained_process()` (via `importlib.util`, zero duplicated Win32/Job Object code):
   - Strict containment default (`require_containment=True`); added `--cleanup-timeout`, `--run-id`, and opt-in `--allow-degraded-containment` (never permits `uncontained_fallback`).
   - Added `_validate_run_id()` rejecting path traversal (`..`, `/`, `\`, leading `.`, whitespace, unsafe chars) and `_verify_temp_dir_within_base()`.
   - Added `_wrap_command_for_windows()` invoking `.cmd`/`.bat` launchers via `cmd.exe /d /c`.
   - Added `execution_started: bool`, `run_id`, `containment_mode`, `containment_guarantee`, `is_degraded`, `containment_error`, `cleanup_status`, `cleanup_duration_s`, `temp_dir`, and `artifacts_file` while preserving all 14 existing keys and exit codes `0`–`6`.
   - Writes read-only `artifacts_attempt_<n>.json` outside the repository on every attempt outcome (including timeouts, `ContainmentRequiredError`, and launch failures) with zero env secrets or file contents.
2. `tests/unit/test_opencode_harness.py` — expanded to **19 tests** covering all exit codes `0`–`6`, non-zero crashes, preserved partial edits, quota retries with unique attempt indices, bounded cleanup timeout, allowlist violation, verification retries, strict containment failure (`execution_started=False`), explicit degraded fallback (`is_degraded=True`), rejection of `uncontained_fallback`, launch failure provenance, invalid `run_id` rejection (6 parametrized cases), and real Windows `.cmd` launcher execution under a Job Object.

### Independent Verification Results (Exact)
- `ruff check scripts/opencode_harness.py scripts/process_safety.py tests/unit/test_opencode_harness.py` → `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict --explicit-package-bases scripts/opencode_harness.py scripts/process_safety.py tests/unit/test_opencode_harness.py` → `MYPY_EXIT=0` (`Success: no issues found in 3 source files`)
- `pytest -vv tests/unit/test_opencode_harness.py` → `PYTEST_HARNESS_EXIT=0` (`19 passed in 0.92s`)
- `pytest -q tests/unit/test_collaboration_engine.py` → passed (`34` tests green inside `task-394`)
- `pytest -vv tests/unit/test_process_safety.py` → `9 passed, 1 skipped, 1 failed` (**honest Phase 1 test-probe finding, untouched per strict Phase 2 allowlist**): `test_windows_handle_list_prevents_unlisted_handle_leak` raised `OSError: [WinError -1073741816] Windows Error 0xc0000008` (`STATUS_INVALID_HANDLE`) inside the child probe — which actually confirms `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` **blocked** the handle; the Phase 1 probe script simply needs `try/except OSError` to treat `STATUS_INVALID_HANDLE` as `BLOCKED`.
- `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- **Safety confirmed:** `scripts/process_safety.py`, `tests/unit/test_process_safety.py`, `scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, all 5 scratch scripts (`True` × 5), all `36` `run_*` directories, and all pre-existing dirty files remain untouched. Zero Git mutations.

### Regression-Test Probe Correction (`READY_FOR_APPROVAL`)
- **Authorized file:** `tests/unit/test_process_safety.py` (no change to `scripts/process_safety.py`).
- **Correction:** `test_windows_handle_list_prevents_unlisted_handle_leak` now catches `OSError` **strictly** when `winerror` is `-1073741816` (`STATUS_INVALID_HANDLE` / `0xC0000008`) or `6` (`ERROR_INVALID_HANDLE`), treating only those as `BLOCKED`. Every other `OSError` is re-raised; an actual leaked `secret.txt` handle still prints `LEAKED` and fails the test.
- **Exact verification results:**
  - `pytest -vv tests/unit/test_process_safety.py` → `PYTEST_PS_EXIT=0` (`10 passed, 1 skipped in 1.97s`)
  - `pytest -vv tests/unit/test_opencode_harness.py` → `PYTEST_HARNESS_EXIT=0` (`19 passed in 0.84s`)
  - `pytest -q tests/unit/test_collaboration_engine.py` → `PYTEST_CE_EXIT=0` (`34 passed`)
  - `ruff check scripts/process_safety.py scripts/opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_opencode_harness.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/process_safety.py scripts/opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_opencode_harness.py` → `MYPY_EXIT=0` (`Success: no issues found in 4 source files`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, `scripts/process_safety.py`, and pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` *(final engineering approval received; both `TASK-004` Phase 1 and Phase 2 are `APPROVED` — zero Git mutations performed).*
  - **Qualification:**
    - Windows integration and verification passed (`63 passed, 1 skipped`).
    - One POSIX-specific test (`test_posix_process_group_timeout_kills_tree`) remains skipped on the Windows development environment.
    - Linux/macOS CI validation is still pending.

---

## TASK-005 Phase 1 Implementation Record (`READY_FOR_REVIEW`)

- **Task ID:** `TASK-005` (Phase 1 — Parallel Agent Execution & Git Worktree Orchestration)
- **Status:** `READY_FOR_REVIEW` *(not auto-approved; zero Git mutations)*
- **Contract:** [TASK-005.md](TASK-005.md)

### Exact Files Created (Strict 2-File Allowlist)
1. `scripts/parallel_orchestrator.py` (new, `??` untracked) — bounded parallel Git worktree orchestrator (`max_workers=2` hard cap):
   - SHA-1 (40-hex) & SHA-256 (64-hex) immutable commit OID resolution via `git rev-parse --verify <ref>^{commit}`.
   - Dirty main-worktree SHA-256 fingerprint capture + post-run preservation check; requires `--ack-dirty-excluded` when dirty.
   - Windows-aware path normalization, traversal/absolute rejection, parent/child overlap detection, and symlink-escape checks.
   - Self-contained public DAG validation/sorting (zero private-API imports from `scripts/collaboration_engine.py`).
   - Supervises worker `scripts/opencode_harness.py` executions via approved `scripts/process_safety.py:run_contained_process()` (strict containment default).
   - Unique branch (`pp/<run_id>/<task_id>`) and external worktree paths; refuses branch/path collisions; never runs destructive Git commands, forced worktree removal, branch deletion, or pruning.
   - OS-level kernel lock (`LockFileEx` / `fcntl.flock`) + `threading.Lock` for atomic `run_summary.json`, `NEEDS_RECONCILIATION` crash safety, and persisted per-provider/model `QuotaCircuitBreaker` (`DEFERRED_QUOTA`).
   - Read-only `integration_report.json` capturing staged, unstaged, deleted, renamed, and untracked files via `git status --porcelain=v1 -z -uall`.
2. `tests/unit/test_parallel_orchestrator.py` (new, `??` untracked) — 9 tests covering SHA-1 & SHA-256 base OIDs, dirty main-worktree ack/preservation, ownership/traversal/Windows-case validation, `max_workers` hard limit, two real concurrent Git worktrees (with `threading.Barrier` + `eval_collaboration.py` compatibility), branch collision refusal, persisted quota circuit breaker deferral, `NEEDS_RECONCILIATION`/duplicate prevention, and complete `integration_report.json` change kinds + unexpected file detection.

### Verification Results (Exact)
- `ruff check scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py` → `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict --explicit-package-bases scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
- `pytest -vv tests/unit/test_parallel_orchestrator.py` → `PYTEST_PO_EXIT=0` (`9 passed in 5.73s`)
- `pytest -q tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`63 passed, 1 skipped` — POSIX test skipped on Windows)
- `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- **Safety confirmed:** `scripts/collaboration_engine.py`, `scripts/process_safety.py`, `scripts/opencode_harness.py`, `scripts/eval_collaboration.py`, all 5 scratch scripts (`True` × 5), all `36` `run_*` directories, and all pre-existing dirty files remain untouched. Zero Git mutations.

### Final Reliability Checks A, B & C (`READY_FOR_APPROVAL`)
- **Check A — Real concurrent worker subprocesses (`tests/unit/test_parallel_orchestrator.py`):**
  - `test_two_real_concurrent_worker_subprocesses_via_process_safety` launches 2 real fake-harness subprocesses (zero LLM calls) through `scripts/process_safety.py:run_contained_process()` under real Windows Job Objects.
  - Verified: distinct PIDs, distinct worktrees, assigned branches (`pp/proc-001/t1`, `pp/proc-001/t2`), genuinely overlapping `time.time_ns()` intervals (`max(start1, start2) < min(end1, end2)`), `peak_concurrent_workers == 2`, `containment_mode == "windows_job_object"`, `is_degraded is False`, and independent execution records.
- **Check B — Interrupted worktree creation reconciliation (`scripts/parallel_orchestrator.py`):**
  - Added `list_registered_worktrees()` parsing `git worktree list --porcelain`.
  - In `_load_persisted_state()`, tasks left in `PROVISIONING_WORKTREE`/`RUNNING`/`COMPLETING` reconcile any already-registered worktree path & branch into `worker_records[w-<tid>]` (`reconciled_existing_worktree=True`) and mark `NEEDS_RECONCILIATION` without creating duplicate branches or worktrees.
  - Verified by `test_interrupted_worktree_creation_reconciles_without_duplicates`.
- **Check C — Git input validation (`scripts/parallel_orchestrator.py`):**
  - `resolve_base_commit_oid()` now uses `git rev-parse --verify --end-of-options <ref>^{commit}` and rejects leading `-` refs while preserving SHA-1 (40-hex) & SHA-256 (64-hex) support.
  - Added `validate_branch_name()` calling `git check-ref-format --branch <branch_name>` before `git worktree add`.
  - Verified by `test_git_input_validation_option_injection_and_branch_names`.
- **Final verification results (exact):**
  - `ruff check scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/parallel_orchestrator.py tests/unit/test_parallel_orchestrator.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_parallel_orchestrator.py` → `PYTEST_PO_EXIT=0` (`12 passed in 8.66s`)
  - `pytest -q tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`63 passed, 1 skipped` — POSIX test skipped on Windows)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Total across `TASK-002`–`TASK-005`: **75 passed, 1 skipped, 0 failed**.
  - All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all existing infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` *(final engineering approval received; zero Git mutations performed).*
  - **Qualifications:**
    1. Parallel execution has been verified using two real fake worker subprocesses and separate Git worktrees.
    2. Two actual LLM-powered OpenCode workers have not yet completed a live end-to-end collaboration test.
    3. POSIX-specific validation remains pending on Linux/macOS CI.

### Milestone Reconciliation Note (`TASK-001` – `TASK-006`)
- **`TASK-001`:** Reconciled to **`APPROVED`** — established the initial collaboration infrastructure (`docs/agent-collaboration/PROTOCOL.md`, `.agents/skills/prepare-opencode-task/SKILL.md`, `docs/agent-collaboration/ACTIVE_TASK.md`, `docs/agent-collaboration/HANDOFF.md`), verified via `Test-Path`, `git diff --check`, `git status --short`, and `scripts/opencode_harness.py --dry-run`. OpenCode Attempt 1 hit sandbox `EPERM` (exposing the non-quota bug later fixed in `TASK-002`); Attempt 2 completed cleanly (`opencode/nemotron-3.5-lightning-free`, exit `0`, `changed_files: []`).
- **`TASK-002`:** **`APPROVED`**
- **`TASK-003` Phase 1:** **`APPROVED`**
- **`TASK-004` Phase 1 & Phase 2:** **`APPROVED`**
- **`TASK-005` Phase 1:** **`APPROVED`**
- **`TASK-006` Phase 1:** **`APPROVED`**
- **No implementation files were modified during this reconciliation.**

---

## TASK-006 Phase 1 Implementation Record (`READY_FOR_REVIEW`)

- **Task ID:** `TASK-006` (Phase 1 — Independent Agent Evaluation & Performance Intelligence)
- **Status:** `READY_FOR_REVIEW` *(not auto-approved; zero Git mutations)*
- **Contract:** [TASK-006.md](TASK-006.md)

### Exact Files Created (Strict 2-File Allowlist)
1. `scripts/eval_intelligence.py` (new, `??` untracked) — strictly read-only, deterministic evaluation engine:
   - Wilson 95% confidence intervals strictly for binary proportions; descriptive stats (mean, median, p95, min, max) + seeded deterministic bootstrap 95% CI strictly for continuous metrics (`correction_cycles`, `execution_latency_s`).
   - Empty denominators return `None` (`null` in JSON), never `0.0`.
   - Cluster-aware reporting (`unique_clusters`, `clustered_observations_warning`) and configurable `operational_small_sample_warning` (`n < 20` default).
   - Safe deduplication by `(run_id, task_id)`: identical duplicates deduplicated, conflicting duplicates rejected as `conflicting_duplicate`.
   - Missing `exit_code` classified as `missing_evidence` (never coerced to `0`); detects `false_pass_incidents` and `invalid_self_review` (excluding self-reviews from verdicts/denominators).
   - Deterministic versioned S/M/L complexity classifier (`COMPLEXITY_CLASSIFIER_VERSION = "1.0.0"`) ignoring agent self-reports.
   - `compare_agent_profiles()` refuses to rank mismatched strata (`incomparable_strata`).
   - `cost_per_verified_task_usd` uses only authoritative non-estimated billing evidence (`unavailable` / `None` otherwise).
   - Full provenance envelope: `evaluator_version`, `metric_definition_version`, `complexity_classifier_version`, `generated_at_utc`, `source_run_ids`, `sources` (with SHA-256), `missing_evidence_count`, `corrupted_records_count`, `conflicting_records_count`, `duplicate_records_deduplicated`, `invalid_claim_count`, `read_only: True`.
2. `tests/unit/test_eval_intelligence.py` (new, `??` untracked) — **11 tests passing** covering missing `exit_code`, corrupted JSON, deduplication & conflicting duplicates, false-pass & invalid self-review detection, empty denominators & Wilson edge cases, continuous bootstrap vs Wilson, incomparable strata & small-sample warning, actual vs estimated vs missing cost, SHA-256 provenance determinism & read-only source integrity, versioned complexity classifier, and parallel-vs-sequential efficiency.

### Verification Results (Exact)
- `ruff check scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py` → `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict --explicit-package-bases scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
- `pytest -vv tests/unit/test_eval_intelligence.py` → `PYTEST_EI_EXIT=0` (`11 passed in 0.70s`)
- `pytest -q tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`75 passed, 1 skipped` — POSIX test skipped on Windows)
- `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- Total across `TASK-002`–`TASK-006`: **86 passed, 1 skipped, 0 failed**.
- All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all existing infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.

### Final Data-Integrity & Statistical Checks A, B & C (`READY_FOR_APPROVAL`)
- **Check A — Retry vs. duplicate identity (`scripts/eval_intelligence.py` v1.1.0):**
  - Deduplication now keys on stable attempt identity `(run_id, task_id, attempt_index)`.
  - Preserves retry histories from `attempt_records[task_id]` or list entries in `execution_records[task_id]`; deduplicates identical re-ingested attempts; rejects genuinely conflicting duplicates as `conflicting_duplicate`.
  - Computes task-level `first_pass_success_rate` (earliest attempt), task-level `final_verified_success_rate` (latest attempt), and attempt-level `attempt_success_rate` across preserved retry histories.
  - Verified by `test_retry_history_vs_duplicate_ingestion_identity`.
- **Check B — Cluster-aware uncertainty (`scripts/eval_intelligence.py` v1.1.0):**
  - Preserves Wilson 95% CI for binary proportions **and** attaches `cluster_analysis` using `cluster_id`/`project_id`/`task_family`/`run_id`.
  - Computes seeded cluster-bootstrap 95% CI resampling whole clusters **only** when `unique_clusters >= min_clusters_for_ci` (default `5`); withholds CI (`None`, `status="insufficient_clusters"`) otherwise.
  - Explicitly discloses i.i.d. Wilson assumption vs. cluster-resampling assumption.
  - Verified by `test_cluster_aware_uncertainty_with_correlated_clusters`.
- **Check C — Deterministic evaluation identity (`scripts/eval_intelligence.py` v1.1.0):**
  - Separates deterministic results, volatile `generation_metadata` (`generated_at_utc`, `read_only`), and `content_addressed_evaluation_id` (SHA-256 over versions, `source_sha256s`, config, and `deterministic_results`, excluding timestamp).
  - Verified by `test_content_addressed_evaluation_id_excludes_timestamp`.
- **Final verification results (exact):**
  - `ruff check scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/eval_intelligence.py tests/unit/test_eval_intelligence.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_eval_intelligence.py` → `PYTEST_EI_EXIT=0` (`14 passed in 0.82s`)
  - `pytest -q tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`75 passed, 1 skipped` — POSIX test skipped on Windows)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Total across `TASK-002`–`TASK-006`: **89 passed, 1 skipped, 0 failed**.
  - All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all existing infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` *(final engineering approval received; zero Git mutations performed).*
  - **Statistical Qualification:**
    - Fewer than 5 independent clusters: withhold cluster CI.
    - 5–19 independent clusters: exploratory interval with high-uncertainty warning.
    - 20+ clusters: eligible for stronger interpretation, subject to statistical assumptions and stability checks.

---

## TASK-007 Phase 1 Implementation Record (`READY_FOR_REVIEW`)

- **Task ID:** `TASK-007` (Phase 1 MVP — Persistent Engineering Memory & Failure Intelligence)
- **Status:** `READY_FOR_REVIEW` *(not auto-approved; zero Git mutations)*
- **Contract:** [TASK-007.md](TASK-007.md)

### Exact Files Created (Strict 2-File Allowlist)
1. `scripts/engineering_memory.py` (new, `??` untracked) — immutable append-only event-sourced JSONL store:
   - Event types: `entry_added`, `entry_superseded`, `entry_retracted`; current state derived strictly via `replay()`, preserving all historical entries.
   - Content-addressed SHA-256 `entry_id` excluding volatile timestamps (`ingested_at_utc`, `recorded_at_utc`, `generated_at_utc`); deduplicates identical entries and rejects conflicting records.
   - Strict evidence validation distinguishing `verified_knowledge`, `unverified_observation`, and `rejected_claim` (rejects agent prose claims and `invalid_self_review` records).
   - Cross-process OS-level kernel lock (`Win32 LockFileEx` / `POSIX fcntl.flock`) on `memory.lock`, durable `os.fsync` append, and line-level JSONL corruption reporting without discarding valid prior events.
   - Storage path validation (rejects `..`, null bytes, and `.agents`/`src`/`tests`/`scripts`), `redact_secrets()`, deterministic `entry_id`-sorted retrieval (`query_entries()`), failure taxonomy clustering (`cluster_failures()`), cluster-safe `split_train_holdout_by_cluster()`, advisory-only `advise_delegation()`, and non-self-approvable `create_proposal()`.
2. `tests/unit/test_engineering_memory.py` (new, `??` untracked) — **10 tests passing** covering canonical hash determinism & duplicates, invalid evidence & self-review rejection, append-only supersession & retraction, corrupted JSONL recovery, real cross-process concurrent writer blocking & kill recovery, storage path validation & secret redaction, deterministic read-only retrieval, failure intelligence taxonomy clustering, cluster-safe train/holdout split & non-self-approvable proposals, and conflicting record rejection.

### Verification Results (Exact)
- `ruff check scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `RUFF_EXIT=0` (`All checks passed!`)
- `mypy --strict --explicit-package-bases scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
- `pytest -vv tests/unit/test_engineering_memory.py` → `PYTEST_EM_EXIT=0` (`10 passed in 0.96s`)
- `pytest -q tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`89 passed, 1 skipped` — POSIX test skipped on Windows)
- `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
- Total across `TASK-002`–`TASK-007`: **99 passed, 1 skipped, 0 failed**.
- All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all existing infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.

### Final Integrity Reviews: Checks A, B & C (`READY_FOR_APPROVAL`)
- **Check A — Interrupted append recovery (`scripts/engineering_memory.py`):**
  - `_append_event_locked()` inspects the last byte of non-empty `events.jsonl` and prepends `\n` if missing, preventing a valid append from fusing onto a truncated prior line.
  - Prior valid events remain readable, truncated lines are explicitly reported in `corrupted_lines`, and subsequent valid appends remain readable and deterministic.
  - Verified by `test_interrupted_append_preserves_prior_and_allows_subsequent_append`.
- **Check B — Storage path security (`scripts/engineering_memory.py`):**
  - Added `default_store_dir()` pointing strictly outside the repository (`<tempdir>/patchproof-memory`).
  - Hardened `validate_store_dir(..., allowed_root=...)` rejecting traversal (`..`), null bytes, protected repo directories (`.agents`, `src`, `tests`, `scripts`), and symlink/junction escapes outside `allowed_root`.
  - In `test_default_store_outside_repo_and_escape_rejection`, default-outside-repo and direct-outside checks ran and passed; Windows `mklink /J` was denied (`Access is denied`) inside the sandbox so that sub-check skipped cleanly.
- **Check C — Evidence authenticity & event-chain integrity (`scripts/engineering_memory.py`):**
  - Added tamper-evident hash chain (`prev_event_hash`, `event_hash`, `GENESIS_HASH`) verified on every `replay()` (`chain_integrity_ok`, `chain_errors`).
  - Verified modification (`event_hash_tampered`), deletion (`prev_event_hash_mismatch`), and reordering (`prev_event_hash_mismatch`) detection in `test_event_chain_detects_modification_deletion_and_reordering`.
  - Verified agent status alone cannot establish `verified_knowledge` in `test_agent_status_alone_cannot_establish_verified_knowledge`.
- **Read-only OpenCode review attempt (`task-604`, `opencode/nemotron-3.5-lightning-free`, `timeout_s=60s`):**
  - **Timed out** at `60s` (killed cleanly in **`0.002s`** by Windows Job Object, zero files modified). **NOT counted as a completed review.**
- **Final verification results (exact):**
  - `ruff check scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_engineering_memory.py` → `PYTEST_EM_EXIT=0` (`13 passed, 1 skipped in 1.05s`)
  - `pytest -q tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`89 passed, 1 skipped`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Total across `TASK-002`–`TASK-007`: **102 passed, 2 skipped, 0 failed** (POSIX test skipped on Windows + junction creation skipped inside sandbox).
  - All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all approved infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `READY_FOR_APPROVAL` (not auto-approved).

### Final Coordinated Review Round (`task-617` — `READY_FOR_APPROVAL`)
- **OpenCode read-only review status: INCOMPLETE (NOT counted as completed):**
  - Executed all 3 focused reviews (`r1_crypto_evidence`, `r2_durability_concurrency`, `r3_storage_secrets`) across 3 fallback models (`opencode/nemotron-3.5-lightning-free`, `opencode/deepseek-v4.1-flash-free`, `opencode/big-pickle`), `timeout_s=90s`, supervised by `scripts/process_safety.py` Windows Job Object.
  - **All 9 attempts timed out at 90s** and were terminated cleanly in `0.005s`–`0.011s` (`CLEANUP=forced_kill`; zero files modified).
  - Note: `r2_durability_concurrency [opencode/big-pickle]` attempted to run `git status ... | head -10` in PowerShell despite the read-only instruction (no files modified).
- **Independent Antigravity audit (strictly read-only; no files modified):**
  - **CRITICAL / HIGH confirmed defects:** `0`
  - **MEDIUM confirmed defects (recommended follow-up, non-blocking for Phase 1 MVP):**
    1. *Cryptographic integrity (`scripts/engineering_memory.py`, `replay()`):* Checking `if isinstance(recorded_hash, str) and isinstance(recorded_prev, str):` skips hash-chain verification if an attacker strips both fields from an event line. Follow-up: emit `missing_event_hash` chain error for unchained events.
    2. *Storage path validation (`scripts/engineering_memory.py`, `validate_store_dir()`):* Checking only `resolved.parts[-3:]` for `.agents`/`src`/`tests`/`scripts` could miss deeply nested targets (4+ levels deep inside `src/`) when `allowed_root` is omitted. Follow-up: enforce `is_relative_to(repo_root)` check explicitly when `allowed_root` is unset.
  - **LOW / Theoretical concerns:**
    - Hash chain detects accidental corruption/deletion/reordering, not a write-privileged attacker who recomputes the entire chain (requires external signing/HMAC key for full authenticity).
    - `_append_event_locked()` calls `replay()` on each append (`O(n)` per write); acceptable for MVP.
    - Windows `mklink /J` junction test remains skipped inside sandbox (`Access is denied`).
- **Implementation & test files modified during this review:** None (`scripts/engineering_memory.py` and `tests/unit/test_engineering_memory.py` untouched).
- **Status:** `READY_FOR_APPROVAL` (0 unresolved CRITICAL/HIGH defects; OpenCode review explicitly recorded as **INCOMPLETE**).

### Final Authorized Corrections: Checks A & B & Final Approval (`APPROVED`)
- **Check A — Hash-chain field stripping (`scripts/engineering_memory.py`, `replay()`):**
  - Both `prev_event_hash` and `event_hash` are now mandatory non-empty strings on every event (no silent legacy bypass).
  - Stripping either or both fields, or supplying non-string/empty values, records an explicit `{"event_index": idx, "reason": "missing_event_hash", "missing_fields": [...]}` chain error (`chain_integrity_ok=False`) while preserving all prior valid records.
  - Verified by `test_event_chain_rejects_stripped_or_malformed_chain_fields`.
- **Check B — Nested protected storage paths (`scripts/engineering_memory.py`, `validate_store_dir()`):**
  - Replaced `resolved.parts[-3:]` check with anchored canonical `is_relative_to()` comparisons against resolved protected repository roots (`.agents`, `src`, `tests`, `scripts`) at **any** nesting depth.
  - Preserves legitimate external storage directories (`default_store_dir()`, `tmp_path / "external_memory"`).
  - Verified by `test_nested_protected_storage_paths_rejected_at_any_depth`.
- **Independent review status (honest disclosure):**
  - The 9 prior OpenCode review attempts (`task-617`) timed out and remain recorded as **INCOMPLETE** (no independent OpenCode approval is claimed).
- **Documented Limitations (Preserved on Approval):**
  1. No completed independent OpenCode review (all 9 prior review attempts in `task-617` timed out and remain incomplete).
  2. Unkeyed SHA-256 chain is tamper-evident, not authenticated against privileged full-history rewriting (external signing/HMAC key required for full authenticity).
  3. Windows junction test skipped due to sandbox permissions (`mklink /J` `Access is denied`).
  4. POSIX validation pending Linux/macOS CI (`TASK-004` process-group validation).
  5. `O(n)` append performance for the MVP (`_append_event_locked()` calls `replay()` on each append).
- **Final verification results (exact):**
  - `ruff check scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `RUFF_EXIT=0` (`All checks passed!`)
  - `mypy --strict --explicit-package-bases scripts/engineering_memory.py tests/unit/test_engineering_memory.py` → `MYPY_EXIT=0` (`Success: no issues found in 2 source files`)
  - `pytest -vv tests/unit/test_engineering_memory.py` → `PYTEST_EM_EXIT=0` (`15 passed, 1 skipped`)
  - `pytest -q tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` → `PYTEST_REG_EXIT=0` (`89 passed, 1 skipped`)
  - `git diff --check` → `DIFF_CHECK_EXIT=0` (pre-existing CRLF warnings on 3 unrelated files only)
  - Total across `TASK-002`–`TASK-007`: **104 passed, 2 skipped, 0 failed**.
  - All 5 scratch scripts (`True` × 5), all `36` `run_*` directories, all approved infrastructure modules, and all pre-existing dirty files untouched; zero Git mutations.
  - **Final status:** `APPROVED` (final engineering approval granted 2026-12-22; no implementation files modified for this status update).

---

## Implementation Handoff Template (Filled by OpenCode)

> Replace placeholders below after completing an assigned task. Never fabricate command output or omit failures.

- **Task ID:** `<TASK-XXX>`
- **Status:** `READY_FOR_REVIEW` | `BLOCKED`
- **Model / Session:** `<model id or session title>`
- **Files Created / Modified:**
  - `<repo-relative path>`
- **Summary of Changes:**
  - `<concise bullet points>`
- **Verification Evidence (verbatim exit codes & summaries):**
  - `ruff check ...` -> `<not run (docs-only) | exit 0 | output>`
  - `mypy --strict ...` -> `<not run (docs-only) | exit 0 | output>`
  - `pytest -q ...` -> `<not run (docs-only) | exit 0 | output>`
  - `git diff --check` -> `<exit 0 | output>`
  - Harness result JSON -> `<status / exit code / log_dir>`
- **Deviations / Edge Cases / Open Questions:**
  - `<none or specifics>`

---

## Failure Report Template (Required on Any Non-Zero Exit or Block)

- **Task ID:** `<TASK-XXX>`
- **Failure Category:** `allowlist_violation` | `failed_verification` | `timeout` | `quota_exhausted` | `blocked` | `test_tampering` | `review_rejection`
- **Exit Code / Status:** `<code / status string>`
- **Failing Command:** `<exact command>`
- **Error Tail:**
  ```text
  <paste concise verbatim error output>
  ```
- **Files Touched So Far:** `<list; do NOT revert pre-existing work>`
- **Recommended Next Action:** `<narrow fix | retry | orchestrator scope update | human decision>`

---

## Orchestrator Review Template (Filled by Antigravity)

- **Task ID:** `<TASK-XXX>`
- **Review Decision:** `APPROVED` | `CHANGES_REQUESTED` | `BLOCKED`
- **Independent Verification Checks:**
  - [ ] `git status --short` confirms only `Allowed files` were modified
  - [ ] Pre-existing uncommitted work is intact
  - [ ] `git diff --check` exited `0`
  - [ ] Applicable `ruff` / `mypy --strict` / `pytest -q` gates verified independently
  - [ ] No weakened assertions, skipped tests, or out-of-scope edits (`TEST_TAMPERING` check)
- **Feedback / Required Fixes (if `CHANGES_REQUESTED`):**
  - `<concrete file/line reference and minimal fix instruction>`
- **Human Approval Required:**
  - All changes remain **uncommitted** until the human approves staging, commit, and push.
