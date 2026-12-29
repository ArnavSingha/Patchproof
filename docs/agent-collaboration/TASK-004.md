# Task Contract: TASK-004

- **Task ID:** `TASK-004`
- **Title:** Agent Execution Isolation & Process Safety
- **Status:** `APPROVED` *(Phase 1 approved; Phase 2 drafted separately in [TASK-004-PHASE2.md](TASK-004-PHASE2.md) at `DRAFT_FOR_REVIEW` — zero Git mutations performed)*
- **Orchestrator:** Antigravity
- **Prerequisites:**
  - `TASK-002` (fail-closed `scripts/opencode_harness.py`, exit codes `0`–`6`) — **approved**
  - `TASK-003` Phase 1 (`scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, `NEEDS_RECONCILIATION`, OS-level `run.lock`) — **approved**

---

## 1. Objective

Eliminate orphaned child-process hangs, bound cleanup time after timeouts, isolate temporary agent artifacts from the repository root, and improve post-hoc artifact provenance — while clearly distinguishing **filesystem monitoring / allowlist detection** from **actual OS/container write prevention**.

---

## 2. Verified Problems Driving This Design

1. **Orphaned Windows process tree (`240s` timeout → `23m24s` wall-clock):**
   - In `scripts/opencode_harness.py:_run_subprocess()`, `subprocess.run(..., capture_output=True, timeout=240)` sends `TerminateProcess` only to the immediate wrapper (`opencode.cmd`), **not** `opencode.exe` or its descendants.
   - Surviving descendants hold inherited `stdout`/`stderr` pipe handles open, blocking `communicate()` until the entire orphaned tree finishes (observed in `TASK-003`: OpenCode kept writing `fix_ce2.py` ~19 minutes after its 240s deadline).
2. **Repo-root artifact pollution:**
   - During `TASK-003`, OpenCode created 5 scratch helper scripts (`fix_ce.py`, `fix_ce2.py`, `fix_ruff.py`, `fix_ruff2.py`, `test_mock.py`) and 36 `run_<uuid>/` directories directly inside the repository root because `TMP`/`TEMP` and scratch paths were not directed to a dedicated per-run directory.
3. **Lack of artifact provenance:**
   - Currently `detect_changed_files()` reports `changed_files` and `unexpected_files`, but does not record *which* task/attempt/run produced an unexpected file or classify its type (new vs modified vs deleted, SHA-256, size, timestamp).
4. **No true write prevention on host runs:**
   - The `--allow` flag in `scripts/opencode_harness.py` is strictly **post-hoc detection** (comparing before/after SHA-256 worktree snapshots). It **cannot** prevent an agent process running with host OS user privileges from writing, modifying, or deleting files outside `--allow` while executing.

---

## 3. Architecture & Design Rationale

### 3.1 Windows Process-Tree Lifecycle Management (Windows Job Objects)

**Why Windows Job Objects are superior to `taskkill /T /F` alone:**
- `taskkill /T /F /PID <pid>` walks the parent-PID snapshot at kill time. If the wrapper (`opencode.cmd`) already exited or a descendant reparented/spawned concurrently, `taskkill` can miss grandchildren.
- A **Windows Job Object** (`CreateJobObjectW` + `SetInformationJobObject(JobObjectExtendedLimitInformation)` with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) binds every process in the spawned tree at kernel level:
  - Assigning the root process (`CREATE_SUSPENDED` → `AssignProcessToJobObject` → `ResumeThread`) guarantees **zero escape window** before any child is spawned.
  - All descendants inherit Job Object membership automatically.
  - Calling `TerminateJobObject(job, 1)` (or simply closing the job handle) terminates **every** descendant atomically — even if `opencode.cmd` already exited or reparented.
  - Closing the job handle also guarantees **automatic cleanup** if the harness itself crashes abruptly.
- **POSIX equivalent:** Spawn with `start_new_session=True` and terminate the entire process group via `os.killpg(proc.pid, signal.SIGKILL)`.

### 3.2 Bounded Process Cleanup
- Replace unbounded `subprocess.run(..., capture_output=True, timeout=timeout)` with explicit `subprocess.Popen` + bounded reader/wait:
  1. Wait up to `timeout` seconds for the root process.
  2. On timeout: call `TerminateJobObject` (Windows) or `os.killpg` (POSIX).
  3. Wait up to a **hard bounded `cleanup_timeout_s`** (default `5s`, max `15s`) for the process tree to exit and pipes to drain.
  4. Force-close inherited pipe handles if any grandchild still lingers, and record `cleanup_status` (`"clean"`, `"forced_kill"`, `"cleanup_timeout"`) and `cleanup_duration_s` in the harness JSON result.
  5. **Fallback:** If `AssignProcessToJobObject` fails (e.g., restricted nested job policy on older environments), log the degradation explicitly and fall back to `taskkill /T /F /PID <pid>` (Windows) with the same bounded `cleanup_timeout_s`. Never silently pretend Job Object containment is active when fallback was used.

### 3.3 Dedicated Per-Run Temporary Directories
- Create a dedicated, per-attempt directory outside the repository root (e.g., `<system-temp>/patchproof-runs/<run_id>/<attempt>/`):
  - Set `TMP`, `TEMP`, and `TMPDIR` for the child process to that directory (without modifying host env vars or leaking secrets).
  - Store prompt files, retry prompts, stdout/stderr logs, and harness metadata inside that directory.
  - Note: OpenCode itself writes its internal log to `C:\Users\<user>\.local\share\opencode\log\opencode.log` (which causes `EPERM` inside Antigravity's standard sandbox); `TMP`/`TEMP` isolation does **not** eliminate that external OpenCode path.
  - Never delete the run temp directory automatically on failure (`opencode_error`, `timeout`, `allowlist_violation`) so evidence remains inspectable.

### 3.4 Filesystem Monitoring vs. Actual Write Prevention

| Mechanism | Layer | What It Guarantees | What It Does **NOT** Guarantee |
| --- | --- | --- | --- |
| `--allow` SHA-256 snapshot diff | **Post-hoc monitoring** (detection) | Detects added, modified, or deleted files inside the repo after the process finishes or times out; exits `5` (`allowlist_violation`). | Does **not** prevent writes during execution; does **not** protect files outside the repo (e.g., `$HOME`, `%USERPROFILE%`, network). |
| Per-run `TMP`/`TEMP` | **Convention / steering** | Redirects well-behaved tools' scratch/temp files away from the repo root. | Does **not** stop a process from writing directly to arbitrary repo or host paths. |
| Git worktree | **File-layout isolation** | Separates working-tree files from `main` branch. | **NOT a security sandbox** — full host user privileges, env vars, and network remain accessible. |
| Isolated Docker container (`--network none`, unprivileged UID, read-only mounts, CPU/memory caps) | **Actual write prevention / containment** | Enforces OS-level mount, user, capability, and network boundaries. | Not applicable to host-side OpenCode CLI calls that require network model API access or host user config. |

> **Binding Rule:** An allowlist (`--allow`) is a **verification/detection guard**, **never** a security sandbox. Never market or rely on it as write prevention.

### 3.5 Unexpected Artifact Detection & Provenance
Extend snapshot diffing into a lightweight provenance record written per attempt (`artifacts.json`):
- For every path in `changed_files` / `unexpected_files`:
  - `path` (normalized POSIX relative path)
  - `change_type`: `"added"` | `"modified"` | `"deleted"`
  - `in_allowlist`: `bool`
  - `sha256_before`: `str | None`
  - `sha256_after`: `str | None`
  - `size_bytes`: `int | None`
  - `task_id` / `run_id` / `attempt` / `model_used`
  - `recorded_at_utc`: ISO-8601 timestamp
- Never automatically delete, move, or revert unexpected artifacts — preserve them for human inspection.

### 3.6 Safe Recovery Following Process Termination
- On timeout (`exit_code=4`) or crash (`exit_code=6`):
  1. Terminate the full Job Object / process group within `cleanup_timeout_s`.
  2. Capture post-termination snapshot + `artifacts.json` provenance.
  3. Preserve all partial edits and log files.
  4. In `collaboration_engine.py`, `run.lock` (OS-level `LockFileEx`/`flock`) auto-releases on termination and any ambiguous `RUNNING` state transitions to `NEEDS_RECONCILIATION` (never auto-rerun without `--allow-retry-ambiguous`).

---

## 4. Exact Allowed Files (Proposed for Implementation)

1. `scripts/process_safety.py` *(new)* — reusable, strictly-typed process-tree launcher & bounded killer (Windows Job Objects + `taskkill` fallback, POSIX process groups, per-run temp dir helper).
2. `scripts/opencode_harness.py` *(modified — only after explicit approval)* — delegate subprocess execution to `scripts/process_safety.py`, add `cleanup_status`, `cleanup_duration_s`, `containment_mode`, and `artifacts_file` to the JSON output schema while preserving exit codes `0`–`6`.
3. `tests/unit/test_process_safety.py` *(new)* — real subprocess tests spawning a parent + grandchild process tree, triggering timeout, verifying **both** parent and grandchild are terminated within bounded cleanup time, plus Job Object fallback, temp-dir isolation, and provenance schema tests.
4. `tests/unit/test_opencode_harness.py` *(modified — only after explicit approval)* — add regression tests for new JSON fields and bounded-cleanup timeout handling.

**Explicitly untouched:**
- `scripts/collaboration_engine.py` and `scripts/eval_collaboration.py` (no changes required for Phase 1 of `TASK-004`).
- `src/` and all existing `tests/` outside `test_opencode_harness.py`.
- All 5 scratch scripts (`fix_ce.py`, `fix_ce2.py`, `fix_ruff.py`, `fix_ruff2.py`, `test_mock.py`) and all 36 `run_*` directories.
- All pre-existing uncommitted work.

---

## 5. Failure Scenarios

| Scenario | Expected Behavior |
| --- | --- |
| Wrapper spawns grandchild that sleeps 120s and holds stdout pipe open; harness `timeout=30s` | Job Object / process group killed immediately at ~30s; grandchild dead within `cleanup_timeout_s` (`<=5s`); returns `exit_code=4`, `cleanup_status="forced_kill"`. |
| Wrapper exits before grandchild exits | Job Object still contains grandchild; termination kills it cleanly. |
| Harness itself is killed (`TerminateProcess` / `SIGKILL`) mid-run | Kernel closes Job Object handle (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), terminating entire OpenCode tree automatically. |
| Nested Job Object restriction causes `AssignProcessToJobObject` to fail | Logs warning, sets `containment_mode="fallback_taskkill"`, executes bounded `taskkill /T /F /PID`. |
| Process creates unexpected files in repo root before crashing/timing out | Files preserved intact; recorded in `unexpected_files` and `artifacts.json` with SHA-256 and `change_type`. |
| Process ignores `TMP`/`TEMP` and writes outside `--allow` | Post-hoc allowlist detects violation (`exit_code=5` on exit `0`; recorded in `artifacts.json` on crash/timeout). Documented honestly as detection, not prevention. |

---

## 6. Security Limitations (Explicit Disclosure)

- **Not a security sandbox:** Neither Windows Job Objects nor `--allow` SHA-256 snapshots nor `TMP`/`TEMP` prevent arbitrary filesystem writes, network access, or credential reads by a host-side OpenCode process.
- **Job Objects isolate process lifetime, not permissions:** They guarantee tree termination and cleanup, not filesystem/network access control.
- **True write prevention / untrusted code execution** requires an isolated Docker container (`--network none`, unprivileged UID, read-only host mounts, CPU/memory limits) as specified in [AGENTS.md](../../AGENTS.md).
- **Host user config/logs:** OpenCode still accesses its own user-level log/config path outside the per-run temp directory.

---

## 7. Acceptance Criteria (Approved for Phase 1)

**Strict Phase 1 File Allowlist (ONLY these 2 files may be created/modified):**
1. `scripts/process_safety.py` *(new)*
2. `tests/unit/test_process_safety.py` *(new)*

Do **not** modify `scripts/opencode_harness.py`, `tests/unit/test_opencode_harness.py`, `scripts/collaboration_engine.py`, `scripts/eval_collaboration.py`, or any existing files.

**Mandatory Requirements:**
- [ ] Windows Job Object implementation uses `CreateProcessW` with `CREATE_SUSPENDED` (with `bInheritHandles=False` / explicit handle non-inheritance so the Job Object handle is **never** inherited by the child process tree), retains the real primary thread handle (`hThread`), assigns `hProcess` via `AssignProcessToJobObject`, resumes via `ResumeThread(hThread)`, and closes `hThread` safely in `finally`.
- [ ] Configures `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` via `SetInformationJobObject(JobObjectExtendedLimitInformation)` and guarantees `SetHandleInformation(job_handle, HANDLE_FLAG_INHERIT, 0)`.
- [ ] Checks and reports actual Win32 error codes (`ctypes.get_last_error()` / `use_last_error=True`) on any Job Object creation, configuration, assignment, or nested-job failure.
- [ ] Never silently downgrades from Job Object containment to best-effort termination while reporting equivalent guarantees: explicitly records `containment_mode` (`"windows_job_object"` | `"windows_taskkill_fallback"` | `"posix_process_group"` | `"uncontained_fallback"`) and `containment_error: str | None`.
- [ ] Records `cleanup_status` (`"clean"` | `"forced_kill"` | `"cleanup_timeout"`), `cleanup_duration_s`, `timed_out`, `returncode`, `stdout`, `stderr`, `temp_dir`, and `containment_mode` accurately in a frozen dataclass result (`ProcessRunResult`).
- [ ] Bounded cleanup finishes within `cleanup_timeout_s` (default `5.0`, clamped `1.0..15.0`) even when a grandchild sleeps and holds `stdout`/`stderr` pipes open (reads pipes on daemon threads and force-closes pipes after cleanup deadline).
- [ ] Dedicated per-run/per-attempt temporary directory helper creates a unique directory outside the repo root (`<base>/<run_id>/<attempt>-<unique>`), sets `TMP`/`TEMP`/`TMPDIR`, and **never** automatically deletes temporary artifacts on failure.
- [ ] Artifact provenance helper builds structured `artifacts` records (`path`, `change_type`, `in_allowlist`, `sha256_before`, `sha256_after`, `size_bytes`, `task_id`, `run_id`, `attempt`, `model_used`, `recorded_at_utc`) purely read-only without deleting, modifying, or reverting pre-existing dirty/untracked files.
- [ ] Clearly documents that monitoring/allowlists are **post-hoc detection only**, never write prevention or a security sandbox.
- [ ] Real integration tests in `tests/unit/test_process_safety.py`:
  - [ ] Real Windows parent spawning a sleeping grandchild holding stdout open → timeout kills **both** parent and grandchild within bounded cleanup time (`containment_mode == "windows_job_object"` when supported, or explicit Win32 fallback recorded).
  - [ ] Real Windows Job Object kill-on-close test (closing job handle terminates child tree).
  - [ ] Real POSIX process-group test (skipped cleanly on Windows with `pytest.mark.skipif`).
  - [ ] Process timeout, forced termination, bounded cleanup, and pipe closure tests.
  - [ ] Unique per-run/per-attempt temp directory creation and non-deletion on failure.
  - [ ] Read-only artifact provenance discovery preserving pre-existing dirty/untracked files.
  - [ ] Explicit containment fallback test (simulated `AssignProcessToJobObject` failure reports non-equivalent `containment_mode` and actual error string).
- [ ] `ruff check`, `mypy --strict --explicit-package-bases`, `pytest -q tests/unit/test_process_safety.py`, and `git diff --check` all exit `0`.
- [ ] Do **not** create scratch scripts or test artifacts in the repo root (use `tmp_path` exclusively).

---

## 8. Verification Strategy

```powershell
ruff check scripts/process_safety.py scripts/opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_opencode_harness.py
mypy --strict --explicit-package-bases scripts/process_safety.py scripts/opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_opencode_harness.py
pytest -q tests/unit/test_process_safety.py tests/unit/test_opencode_harness.py tests/unit/test_collaboration_engine.py
git diff --check
```

---

## 9. Implementation Phases

1. **Phase 1 (Recommended first):** Implement `scripts/process_safety.py` (Job Objects + fallback + POSIX process group + per-run temp dir) and `tests/unit/test_process_safety.py` **standalone** — zero changes to `scripts/opencode_harness.py` until proven.
2. **Phase 2:** Wire `scripts/opencode_harness.py` to `scripts/process_safety.py`, add `artifacts.json` provenance writer, add regression tests in `tests/unit/test_opencode_harness.py`.
3. **Phase 3 (Optional, future):** Explore Docker-wrapped execution for untrusted test verification (not required for host-side OpenCode CLI calls).

---

## 10. Preparation Status

- **Current Status:** `DRAFT_FOR_REVIEW`
- No source code, harness code, or collaboration engine code was modified.
- `TASK-003` was updated to `APPROVED` per final engineering approval.
- All 5 scratch scripts, 36 `run_*` directories, and pre-existing dirty files remain untouched.
- No Git staging, commit, push, reset, stash, or deletion was performed.
