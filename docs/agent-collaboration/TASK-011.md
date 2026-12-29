# TASK-011 — Cross-Platform Portability & Real OpenCode CLI Integration

- **Status:** `PROPOSED` *(plan only — **NOT** authorized for implementation)*
- **Created:** December 24, 2026
- **Prepared By:** Antigravity (Engineering Orchestrator)
- **Prerequisite Baseline:** [TASK-010.md](TASK-010.md) (`APPROVED_WITH_QUALIFICATIONS` & `FROZEN` — **MUST remain unchanged**)
- **Phase 2B / Phase 2C Status:** **`DEFERRED` / `NOT AUTHORIZED`**
- **Live Model / Provider Calls:** **`BLOCKED`** until explicit human authorization

---

## 1. Objective

Close the two remaining major capability gaps in PatchProof without modifying the frozen `TASK-010` baseline:

- **Track A — Cross-platform portability:** Validate and harden OS-specific file locking, process containment/termination, path safety (symlinks/junctions), crash recovery/persistence, and CI matrix coverage across **Windows 11**, **Ubuntu Linux**, and **macOS**.
- **Track B — Real OpenCode CLI integration:** Validate actual `opencode` CLI workers (discovery, version, auth check, execution, parsing, timeouts/retries/cancellation, parallel orchestration, DAG integration, and isolated end-to-end execution) inside a **disposable test repository**, never against the live PatchProof working tree.

---

## 2. Verified Baseline vs. Unverified Assumptions

| Area | Verified Fact (Observed in Repo / Runtime) | Unverified / Pending Assumption |
|---|---|---|
| **Frozen `TASK-010`** | `scripts/skill_evolution.py` (`117456` B, `2813` L, `b1e7b880...`) and `tests/unit/test_skill_evolution.py` (`98838` B, `2521` L, `1e8a4085...`) passed `151 passed, 2 skipped` (`task-1177`) and audit `43f0751a` (`PASS`). | Runtime `fcntl.flock` on Linux/macOS and real junction/symlink creation on Windows 11 have **not** been executed. |
| **CI Runners** | All 5 workflows (`.github/workflows/ci.yml`, `patchproof-gate.yml`, `publish-runner.yml`, `publish.yml`, `software_factory.yml`) use `runs-on: ubuntu-latest` only; `ci.yml` tests Python `3.11` & `3.12` on `ubuntu-latest`. | Zero `windows-latest` and zero `macos-latest` CI jobs exist today. Python `3.13` is not in the CI matrix. |
| **CI Checks Scope** | `ci.yml` runs `mypy --strict src/ tests/` and `pytest -q`; it does **not** run `mypy --strict` on `scripts/`. | `scripts/*.py` cross-platform typing/linting is not yet enforced in CI. |
| **Process Safety** | `scripts/process_safety.py` (`782` L) implements Windows Job Objects + `windows_taskkill_fallback` and POSIX process groups; `tests/unit/test_process_safety.py` (`405` L) has **10** skip points (`8` win32-only + `2` runtime Job Object skips). | POSIX process-group teardown has never been executed on real Ubuntu or macOS runners. |
| **Engineering Memory** | `scripts/engineering_memory.py` (`817` L) includes symlink/junction checks; `tests/unit/test_engineering_memory.py` (`468` L) has `1` skip at L348 (`Windows junction creation denied`). | Real Windows junction (`mklink /J`) and symlink (`os.symlink`) execution remains untested in this sandbox. |
| **OpenCode Harness** | `scripts/opencode_harness.py` (`976` L) resolves `opencode.cmd` / `opencode.exe` / `opencode` (`_resolve_opencode_bin()`), delegates execution to `run_contained_process()`, defines exit codes `0`–`6`, and has `1` win32 skip (`L501`). | `opencode` exists at `C:\Users\ARNAV\AppData\Roaming\npm\opencode.ps1`, but even `opencode --version` fails inside this sandbox with `EPERM: open 'C:\Users\ARNAV\.local\share\opencode\log\opencode.log'`. |
| **Parallel Orchestrator** | `scripts/parallel_orchestrator.py` (`1286` L) has been verified with two **fake** worker subprocesses and separate Git worktrees. | Two **real** LLM-powered OpenCode workers running concurrently in separate Git worktrees have **never** completed an end-to-end run. |
| **Local Environment** | Local host is `Windows-11-10.0.26300-SP0`, Python `3.13.4`. Sandbox denies `mklink /J`, `os.symlink` (`WinError 1314`), and `wsl` (`Wsl/E_ACCESSDENIED`). | Real OS-level validation requires either an elevated/developer-mode Windows host or GitHub Actions runners (`windows-latest`, `ubuntu-latest`, `macos-latest`). |

---

## 3. Exact Files Expected to Change (Upon Approval)

> **Frozen / Protected:** `scripts/skill_evolution.py`, `tests/unit/test_skill_evolution.py`, `docs/agent-collaboration/TASK-010.md`, `HANDOFF.md`, `.agents/`, all 5 scratch scripts, all 36 `run_*` directories, and all backups remain **read-only / excluded**.

### Track A — Cross-Platform Portability
| File | Planned Change |
|---|---|
| `.github/workflows/ci.yml` | Add a dedicated cross-platform portability matrix job (`ubuntu-latest`, `windows-latest`, `macos-latest`; Python `3.11`, `3.12`, `3.13`) running `ruff`, `mypy --strict` (including `scripts/`), and the portability test suites with explicit reporting of any skipped tests. |
| `scripts/process_safety.py` | Only if real Linux/macOS/Windows CI runs expose defects: ensure unsupported containment modes fail closed with explicit `ContainmentRequiredError` and verify clean pipe/group teardown on macOS & Linux. |
| `tests/unit/test_process_safety.py` | Add/enable real POSIX process-group termination, timeout, and pipe-closure assertions on Linux/macOS; tighten skip reasons so CI fails if required platform tests unexpectedly skip. |
| `tests/unit/test_engineering_memory.py` | Validate real symlink/junction behavior on runners where OS permissions allow; explicitly verify fail-closed detection without modifying frozen `TASK-010` files. |
| `tests/unit/test_cross_platform_portability.py` *(new)* | Dedicated non-invasive test suite verifying `skill_evolution.py` (imported read-only, never edited!) and `engineering_memory.py` locking (`fcntl.flock` on Linux/macOS, `LockFileEx` on Windows), crash recovery, dangling symlinks, and concurrency across OSes. |

### Track B — Real OpenCode CLI Integration
| File | Planned Change |
|---|---|
| `scripts/opencode_harness.py` | Add structured CLI discovery (`opencode --version`, launcher resolution including `.ps1`/`.cmd`/POSIX binary), log-dir/environment preflight (`XDG_DATA_HOME` handling for sandboxed/isolated runs), non-leaking auth-presence check (boolean only, never logging secrets), and strict result parsing/validation. |
| `scripts/parallel_orchestrator.py` | Wire real OpenCode worker preflight, cancellation propagation, resource caps (`max_workers`), and DAG-to-worker audit-log correlation (reusing `run_contained_process()`). |
| `tests/integration/test_opencode_cli_integration.py` *(new, opt-in marker `@pytest.mark.live_opencode`)* | Opt-in end-to-end tests creating a **disposable temporary Git repository** under `tmp_path`: (1) CLI discovery & version check (no LLM cost), (2) auth presence check (boolean), (3) single-worker controlled edit + verification gates, (4) timeout/cancellation/tree termination, (5) two concurrent real workers on disjoint files in isolated Git worktrees via DAG orchestration. |

---

## 4. Detailed Gap Analysis

### Track A — Platform-Specific Implementation Gaps
1. **No Windows or macOS CI coverage:** All 5 workflow files run exclusively on `ubuntu-latest`. Windows Job Object and macOS `fcntl.flock`/process-group paths have zero automated CI evidence.
2. **POSIX `fcntl.flock` runtime gap:** `skill_evolution.py` and `engineering_memory.py` lock paths have never been exercised on Linux or macOS (`wsl` denied in sandbox).
3. **Real Windows junction/symlink gap:** `mklink /J` and `os.symlink` are blocked in the local sandbox; real OS reparse-point tests must run on a Developer-Mode Windows 11 host or `windows-latest` CI runner.
4. **macOS-specific quirks unverified:** `/var` → `/private/var` symlinked `tmp_path` resolution, `os.killpg` error behavior (`ProcessLookupError`/`PermissionError` differences vs. Linux), and APFS case-insensitivity vs. POSIX path comparisons.
5. **No `scripts/` gate in `ci.yml`:** Currently `ci.yml` runs `mypy --strict src/ tests/` only, leaving `scripts/*.py` unchecked in CI.
6. **Silent skip risk:** Tests using `pytest.skip(...)` can report green even when a critical platform capability was never actually tested. Track A should add CI assertions that required tests execute (not skip) on their target OS.

### Track B — OpenCode CLI Integration Gaps
1. **Launcher & log-path handling:** Local Windows installs expose `opencode.ps1` (PowerShell wrapper) alongside `.cmd` shims, while `_resolve_opencode_bin()` only searches `("opencode.cmd", "opencode.exe", "opencode")`. Additionally, OpenCode attempts to write `%USERPROFILE%\.local\share\opencode\log\opencode.log`, causing immediate `EPERM` in restricted sandboxes unless redirected or run unsandboxed.
2. **No structured preflight check:** There is no dedicated helper checking CLI availability, parsed version compatibility, and credential/auth presence (boolean only) before launching a worker or consuming quota.
3. **Unvalidated real worker output parsing:** Result extraction, quota-marker detection, and partial-edit diff capture have been tested primarily with mocked subprocesses; real CLI stdout/stderr formatting across versions needs empirical verification.
4. **Cancellation & cleanup under real OpenCode trees:** Timeout/forced-kill handling has been tested with synthetic child trees, not a live Bun-based `opencode` process tree spawning tool subprocesses.
5. **No live E2E DAG test:** `scripts/parallel_orchestrator.py` + `scripts/collaboration_engine.py` have not yet been validated end-to-end with two real OpenCode CLI workers operating on isolated Git worktrees.
6. **Reproducibility & audit correlation:** Real worker runs must record CLI version, model ID, exit code, containment mode, attempt directory, duration, and exact changed-file SHA-256s without leaking prompts/tokens containing secrets.

---

## 5. Test Strategy & Acceptance Criteria

### Track A Acceptance Criteria
1. **CI matrix green on all 3 OSes:** `ubuntu-latest`, `windows-latest`, and `macos-latest` pass portability suites across Python `3.11`, `3.12`, and `3.13` with zero unexpected skips on target-OS tests.
2. **Locking & concurrency:** Multi-process contention tests pass using `LockFileEx` (Windows) and `fcntl.flock` (Linux/macOS); stale locks recover cleanly on abrupt termination.
3. **Process containment:** Real parent-spawning-child timeout and forced-termination tests leave zero surviving descendants on Windows (Job Object) and POSIX (process group); unavailable containment fails closed (`ContainmentRequiredError`).
4. **Path safety:** Real symlinks and Windows junctions/reparse points are detected and rejected (including dangling symlinks and `/private/var` canonicalization on macOS).
5. **Crash recovery:** Truncated/partial JSONL recovery and `skill_evolution.py` persistence pass identically across all 3 OSes without editing frozen `TASK-010` files.
6. **Explicit result table:** Actual CI run URLs/logs and per-OS pass/skip/fail counts recorded verbatim.

### Track B Acceptance Criteria
1. **Disposable repo only:** Every integration test operates in a temporary Git repository (`tmp_path`); the real PatchProof working tree remains byte-for-byte unchanged.
2. **CLI preflight:** Discovery, version parsing, and boolean auth-presence checks pass without exposing any token or key value in stdout, stderr, or JSON logs.
3. **Single-worker E2E:** One real OpenCode worker completes a deterministic, minimal software task (e.g., fixing a planted bug in a 2-file toy repo) and passes `ruff`, `mypy --strict`, `pytest`, and allowlist checks.
4. **Failure & recovery paths:** Timeout triggers bounded process-tree termination with zero orphan processes; out-of-scope edits trigger exit code `5` without reverting; non-zero CLI failures trigger exit code `6`; quota markers trigger model fallback or exit code `3`.
5. **Parallel DAG E2E:** Two real OpenCode workers execute concurrently in separate Git worktrees on disjoint files under `max_workers=2`, with overlapping execution intervals, independent audit logs, and zero main-worktree mutations.
6. **Clean redaction:** Automated log scan confirms zero credential patterns (`sk-*`, `Bearer *`, PEM headers, env secret values) appear in emitted harness/orchestrator artifacts.

---

## 6. CI Runner Requirements

| Runner | Purpose | Estimated Minutes / Run | Notes |
|---|---|---:|---|
| `ubuntu-latest` | Linux `fcntl.flock`, POSIX process groups, symlinks, `ruff`, `mypy --strict` | ~3–5 min | Already configured in `ci.yml`. |
| `windows-latest` | Windows Job Objects, `LockFileEx`, real junctions/symlinks, `.cmd`/`.ps1` launcher tests | ~5–8 min | Confirm Developer Mode / symlink privilege availability on runner; if denied, fail clearly or document exact runner error. |
| `macos-latest` | macOS `fcntl.flock`, `os.killpg`, `/private/var` canonicalization, APFS case behavior | ~5–8 min | Higher GitHub Actions multiplier on private repos (check billing quota before enabling on every push). |

Live OpenCode CLI tests (`@pytest.mark.live_opencode`) must **NOT** run automatically on every PR/push; they should be opt-in (`workflow_dispatch` or explicit local invocation) to avoid unexpected cost, rate limits, and credential exposure.

---

## 7. External Credentials, Permissions & Potential Costs

| Item | Requirement | Cost / Risk |
|---|---|---|
| **GitHub Actions runners** | Repository access to `ubuntu-latest`, `windows-latest`, `macos-latest`. | Free on public repos; private repos consume Actions minutes (`windows` ~2×, `macos` ~10× multiplier vs. Linux). |
| **OpenCode CLI & Provider Auth** | Authenticated `opencode` CLI session (or provider API key injected strictly via environment variables / CI secrets — never committed or logged). | **Potential API cost** depending on provider/model tier. Free-tier models (`DEFAULT_MODELS`) are subject to rate limits (`429`/quota exhaustion). |
| **Sandbox / Log Dir Permissions** | Local Windows sandbox blocks `%USERPROFILE%\.local\share\opencode\log\opencode.log` (`EPERM`). | Requires either unsandboxed execution approved by user or verified writable `XDG_DATA_HOME` redirection. |
| **Windows Elevation / Developer Mode** | Required for local `os.symlink` / `mklink /J` validation if not run on `windows-latest` CI. | No cost; security-sensitive OS setting — prefer `windows-latest` CI runner over relaxing local machine permissions. |

**Mandatory gate:** Zero live model/provider calls will be executed until explicitly authorized by the user with model/budget limits.

---

## 8. Security Risks & Rollback Strategy

| Risk | Severity | Mitigation |
|---|---|---|
| **Credential leakage in logs/prompts** | HIGH | Boolean-only auth checks; pass secrets via process env only; run secret-pattern scanner on all captured harness/orchestrator artifacts; never pass `env` dumps to logs. |
| **Unintended edits to real PatchProof repo** | HIGH | Track B tests run exclusively inside disposable `tmp_path` Git repos with explicit allowlists; snapshot PatchProof `git status` + SHA-256 before/after and fail if altered. |
| **Orphaned real OpenCode / Bun child processes** | MEDIUM | All launches route through `process_safety.run_contained_process()` with strict containment (`require_containment=True` default) and bounded cleanup timeouts. |
| **Unbounded API spend / retry loops** | MEDIUM | Cap `--max-retries`, enforce per-attempt `--timeout`, restrict live tests to opt-in marker, and require explicit human approval for model list and run budget. |
| **CI drift / accidental `TASK-010` mutation** | HIGH | Check `scripts/skill_evolution.py` (`b1e7b880...`) and `tests/unit/test_skill_evolution.py` (`1e8a4085...`) SHA-256s in a read-only guard check before/after every `TASK-011` phase. |

**Rollback strategy:**
- All changes are strictly additive/scoped (no history rewrites, no force operations, no edits to frozen `TASK-010` files).
- If any Track A CI or Track B harness change regresses existing suites, revert only the specific `TASK-011` edit (preserving all pre-existing dirty files, 5 scratch scripts, 36 `run_*` directories, and backups) and record the failure before retrying.

---

## 9. Independent Verification Plan

1. **Pre-implementation gate:** Human reviews and approves this plan (optionally splitting into `TASK-011A` Track A and `TASK-011B` Track B for smaller diffs).
2. **Track A verification:** Real CI execution across `ubuntu-latest`, `windows-latest`, and `macos-latest` with zero unexpected skips on target-OS tests, plus `ruff`, `mypy --strict` (including `scripts/`), and `TASK-010` checksum invariance check.
3. **Track B verification:** Opt-in live OpenCode execution inside disposable temp repo (only after explicit credential/budget authorization), artifact secret-scan, orphan-process check, and PatchProof working-tree invariance check.
4. **Independent adversarial audit:** Read-only `egm-codebase-details` audit inspecting exact final diffs, skip-guard discipline, containment enforcement, and secret redaction.
5. **Final gate:** Keep `TASK-011` at `READY_FOR_REVIEW` until explicit human approval. Never auto-approve or auto-commit.
