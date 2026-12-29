# Task Contract: TASK-004 Phase 2

- **Task ID:** `TASK-004-PHASE2`
- **Title:** Wire `scripts/opencode_harness.py` to `scripts/process_safety.py` & Artifact Provenance
- **Status:** `APPROVED` *(final engineering approval received; both `TASK-004` Phase 1 and Phase 2 are `APPROVED` — zero Git mutations performed)*
- **Qualification:**
  - Windows integration and verification passed (`63 passed, 1 skipped`).
  - One POSIX-specific test (`test_posix_process_group_timeout_kills_tree`) remains skipped on the Windows development environment.
  - Linux/macOS CI validation is still pending.
- **Orchestrator:** Antigravity
- **Prerequisites:**
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`, exit codes `0`–`6`) — **approved**
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `NEEDS_RECONCILIATION`, OS-level `run.lock`) — **approved**
  - `TASK-004` Phase 1 (`scripts/process_safety.py`, `tests/unit/test_process_safety.py`) — **approved**

---

## 1. Objective

Integrate the approved `scripts/process_safety.py` containment runner into `scripts/opencode_harness.py` so every real OpenCode execution benefits from:
1. Windows Job Object process-tree containment (`STARTUPINFOEXW` + `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and POSIX process-group cleanup.
2. Bounded post-timeout cleanup (eliminating the `240s` → `23m24s` orphaned-pipe hang).
3. Dedicated per-run / per-attempt temporary directories (`TMP`/`TEMP`/`TMPDIR`) outside the repository root, preserved on failure.
4. Read-only post-hoc artifact provenance (`artifacts.json`) recorded per attempt without deleting, moving, or reverting any file.
5. Explicit `containment_mode`, `containment_guarantee`, `is_degraded`, `containment_error`, `cleanup_status`, `cleanup_duration_s`, `temp_dir`, and `artifacts_file` fields in the harness JSON result — while keeping **all** existing keys and exit codes `0`–`6` backward-compatible.

---

## 2. Preserved Phase 1 Limitations

1. POSIX integration validation remains pending on Linux/macOS CI.
2. Two of the three focused Phase 1 OpenCode reviews (`r1_winapi`, `r2_tree`) timed out and are **not** completed reviews; only `r3_posix_tests` completed.
3. POSIX process groups (`os.killpg`) are **not** a complete security boundary.
4. `--allow` SHA-256 snapshots and `artifacts.json` are **post-hoc monitoring / detection only**, never write prevention or a security sandbox.

---

## 3. Architecture & Minimal Changes

### 3.1 Module Loading & Dependency
- Load `scripts/process_safety.py` cleanly via `importlib.util` (or sibling import relative to `Path(__file__).resolve().parent`) so `scripts/opencode_harness.py` works regardless of `cwd` or `sys.path`.
- Do **not** duplicate Win32 ctypes or Job Object logic inside `scripts/opencode_harness.py`.

### 3.2 Subprocess Execution Integration
Replace `subprocess.run(..., capture_output=True, timeout=timeout)` inside `_run_subprocess()` (or introduce `_run_contained_attempt()`) to call:
```python
run_contained_process(
    cmd,
    cwd=repo_root,
    timeout_s=timeout,
    cleanup_timeout_s=cleanup_timeout,
    run_id=run_id,
    attempt=attempt,
    require_containment=not allow_degraded_containment,
)
```
New optional CLI flags on `scripts/opencode_harness.py` (strictly additive, safe defaults):
- `--cleanup-timeout` (default `5.0`, clamped `1.0..15.0`)
- `--run-id` (optional persistent ID for temp-dir grouping & provenance)
- `--allow-degraded-containment` (opt-in flag; default `False` → `require_containment=True`)

### 3.3 Fail-Closed `ContainmentRequiredError` Handling
- If `run_contained_process()` raises `ContainmentRequiredError` (e.g., Job Object denied and `--allow-degraded-containment` not passed):
  - Emit structured JSON with `status="opencode_error"`, `exit_code=6`, `failure_reason="containment_unavailable"`, `verification_status="skipped"`, `containment_mode`, `containment_guarantee="degraded_best_effort"`, `is_degraded=True`, `containment_error`, and `changed_files` / `unexpected_files` (read-only snapshot).
  - Never silently downgrade or run OpenCode uncontained.

### 3.4 Artifact Provenance (`artifacts.json`)
- On every attempt outcome (`passed`, `allowlist_violation`, `opencode_error`, `timeout`, `failed_verification`), write `<log_dir>/artifacts_attempt_<n>.json` using `build_artifact_provenance(...)` (strictly read-only on repo files).
- Include `"artifacts_file": str(artifacts_path)` in the harness JSON result.
- Never delete, move, or revert any unexpected or partial artifact in the repository.

### 3.5 Backward-Compatible JSON Output Schema
Preserve all existing 14 keys (`status`, `exit_code`, `opencode_returncode`, `failure_reason`, `model_used`, `attempts`, `changed_files`, `unexpected_files`, `checks`, `verification_status`, `model_switches`, `log_dir`, `log_file`, `error_tail`) and add:
- `containment_mode`: `str | None`
- `containment_guarantee`: `str | None`
- `is_degraded`: `bool | None`
- `containment_error`: `str | None`
- `cleanup_status`: `str | None`
- `cleanup_duration_s`: `float | None`
- `temp_dir`: `str | None`
- `artifacts_file`: `str | None`

---

## 4. Exact Allowed Files (Proposed for Phase 2)

1. `scripts/opencode_harness.py` *(modified)*
2. `tests/unit/test_opencode_harness.py` *(modified)*

**Explicitly untouched:**
- `scripts/process_safety.py` and `tests/unit/test_process_safety.py` (already approved in Phase 1)
- `scripts/collaboration_engine.py` and `scripts/eval_collaboration.py`
- `src/` and all other `tests/`
- All 5 scratch scripts, all 36 `run_*` directories, and all pre-existing dirty files

---

## 5. Failure Scenarios

| Scenario | Expected Behavior |
| --- | --- |
| OpenCode child tree hangs past `--timeout` | Job Object kills entire tree within `--cleanup-timeout`; emits `status="timeout"`, `exit_code=4`, `cleanup_status="forced_kill"`, `artifacts_file` written, partial edits preserved. |
| Job Object unavailable without `--allow-degraded-containment` | Fails closed with `status="opencode_error"`, `exit_code=6`, `failure_reason="containment_unavailable"`, `is_degraded=True`; OpenCode never runs uncontained. |
| Job Object unavailable **with** `--allow-degraded-containment` | Runs in `windows_taskkill_fallback`, clearly reports `containment_guarantee="degraded_best_effort"`, `is_degraded=True`, and exact `containment_error`. |
| Unexpected files written to repo root | Preserved intact; recorded in `unexpected_files` and `artifacts_attempt_<n>.json` with SHA-256 and `change_type`. |
| Existing caller passes old CLI args (no new flags) | Works identically with safe defaults (`require_containment=True`, `cleanup_timeout=5.0`). |

---

## 6. Acceptance Criteria (Approved for Phase 2)

- [ ] `scripts/opencode_harness.py` delegates OpenCode subprocess execution to `scripts/process_safety.py:run_contained_process()` with zero duplicated Win32/Job Object code.
- [ ] Strict containment remains the default (`require_containment=True`).
- [ ] Correctly distinguishes containment unavailable (execution never started), Windows Job Object execution, POSIX process-group execution, and explicit degraded Windows `taskkill` execution.
- [ ] `is_degraded` always describes the **actual** execution mode (never `False` when degraded fallback ran).
- [ ] `execution_started: bool` clearly distinguishes blocked launches (`False`) from actual executions (`True`).
- [ ] `--allow-degraded-containment` permits only degraded Windows `taskkill` fallback — never completely uncontained execution (`uncontained_fallback`).
- [ ] All existing exit codes `0`–`6`, all 14 existing JSON keys, quota fallback, retry behavior, allowlist enforcement, and verification gates are preserved.
- [ ] `run_id` is validated against path traversal and unsafe identifiers; resolved temp paths cannot escape the dedicated run directory.
- [ ] Artifact provenance (`artifacts_attempt_<n>.json`) is written outside the repo on every attempt outcome (including timeouts and launch failures) with zero env secrets or file contents.
- [ ] Windows `.cmd`/`.bat` launchers are invoked via `cmd.exe /d /s /c` so `CreateProcessW` executes them reliably.
- [ ] Partial changes and unexpected files are preserved and reported — never automatically reverted.
- [ ] `tests/unit/test_opencode_harness.py` covers: successful execution, Windows `.cmd` execution, parent/child/grandchild termination, timeout & bounded cleanup, quota retries with unique attempt dirs, strict containment failure, explicit degraded fallback, missing executable, launch failure, all exit codes `0`–`6`, consistent JSON results, artifact provenance on every outcome, path traversal rejection, and existing regressions.
- [ ] `scripts/process_safety.py` is **not** modified.
- [ ] `ruff check`, `mypy --strict --explicit-package-bases`, `pytest -q tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py`, and `git diff --check` all exit `0`.
- [ ] Zero unrelated dirty files modified; zero Git mutations.

---

## 7. Verification Commands (Post-Implementation)

```powershell
ruff check scripts/opencode_harness.py scripts/process_safety.py tests/unit/test_opencode_harness.py
mypy --strict --explicit-package-bases scripts/opencode_harness.py scripts/process_safety.py tests/unit/test_opencode_harness.py
pytest -q tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 8. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- No source code or harness code has been modified.
- Waiting for explicit human approval before starting Phase 2 implementation.
