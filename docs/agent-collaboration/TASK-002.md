# Task Contract: TASK-002

- **Task ID:** `TASK-002`
- **Title:** Reliable Agent Execution & Delegation
- **Status:** `APPROVED` *(reconciled to reflect earlier final engineering approval; zero Git mutations performed)*
- **Orchestrator:** Antigravity
- **Target Implementation Agent:** OpenCode (via `scripts/opencode_harness.py`)
- **Related Artifacts:**
  - [docs/agent-collaboration/PROTOCOL.md](PROTOCOL.md) (`TASK-001`, pending review)
  - [docs/agent-collaboration/ACTIVE_TASK.md](ACTIVE_TASK.md) (`TASK-001`, pending review — **not overwritten**)
  - [docs/agent-collaboration/HANDOFF.md](HANDOFF.md) (`TASK-001` execution record)
  - [scripts/opencode_harness.py](../../scripts/opencode_harness.py)
  - [.agents/agents/patchproof-reviewer.md](../../.agents/agents/patchproof-reviewer.md) (subagent frontmatter convention)

---

## 1. Objective

Make OpenCode execution and delegation fail-closed, observable, and testable by:
1. Fixing the non-zero exit-code bypass in `scripts/opencode_harness.py`.
2. Standardizing structured JSON execution results with exit code, OpenCode return code, failure reason, log paths, and verification status.
3. Creating the real `.agents/agents/opencode-executor.md` Antigravity subagent definition invoking `scripts/opencode_harness.py` (which invokes the actual OpenCode CLI).
4. Adding deterministic unit tests covering non-zero exits, quota failures, timeouts, allowlist violations, verification retries, and successful execution.
5. Aligning handoff and execution status transitions with the fail-closed outcomes.

---

## 2. Root Cause Analysis (Verified)

In [scripts/opencode_harness.py](../../scripts/opencode_harness.py#L370-L415):

```python
if proc.returncode != 0 and _looks_like_quota_error(combined_out):
    ...
    model_idx += 1
    continue

after_snap = snapshot_worktree(repo_root)
changed = detect_changed_files(before_snap, after_snap)
unexpected = [p for p in changed if p not in allowed_set]
if unexpected:
    ...
    return 5

checks = _run_checks(repo_root, allowed, test_targets, args.skip_mypy, timeout)
failed = [c for c in checks if not c.passed]
if not failed:
    _emit_summary({"status": "passed", ...})
    return 0
```

**Compounding defects:**
1. **Unchecked non-zero return code:** When `proc.returncode != 0` and `_looks_like_quota_error(combined_out)` is `False` (such as `PermissionDenied: EPERM` writing `opencode.log`, CLI errors, auth failures, or runtime crashes), the harness does not abort or report failure. It falls straight through to `snapshot_worktree()` and `_run_checks()`.
2. **Vacuous pass on untouched worktree:** Because a crashed OpenCode run modifies no files, `changed` and `unexpected` are both `[]`. On docs-only tasks where `ruff`/`mypy`/`pytest` are skipped, `git diff --check` exits `0`, causing the harness to falsely emit `"status": "passed"` and exit code `0`.
3. **Incomplete result schema:** Current JSON output omits `exit_code`, `opencode_returncode`, `failure_reason`, `log_file`, `error_tail`, and structured verification status across all failure branches.

**Observed reproduction (`TASK-001` Attempt 1):**
- Log: `C:\Users\ARNAV\AppData\Local\Temp\opencode-harness-kemhbpld\attempt_0_opencode_nemotron-3.5-lightning-free.log`
- OpenCode crashed with `PlatformError: PermissionDenied: EPERM: operation not permitted, open 'C:\Users\ARNAV\.local\share\opencode\log\opencode.log'`.
- Harness falsely exited `0` with `"status": "passed"`.

---

## 3. Fail-Closed Execution Semantics

Evaluate outcomes strictly in this order after each OpenCode invocation:

| Condition | Harness Status | Harness Exit Code | Retries / Fallback? | Verification Gates Run? |
| --- | --- | --- | --- | --- |
| Task file missing / invalid args | `error` | `2` | No | No |
| `subprocess.TimeoutExpired` | `timeout` | `4` | No (stop immediately) | No |
| `proc.returncode != 0` and matches `QUOTA_MARKERS` | Switch model; if exhausted: `quota_exhausted` | `3` (when exhausted) | Model fallback only | No |
| `proc.returncode != 0` and non-quota error | `opencode_error` | `6` | No (fail closed) | No (still snapshot for `changed_files` visibility!) |
| `unexpected` files outside `--allow` | `allowlist_violation` | `5` | No (stop immediately) | No |
| One or more deterministic checks failed | `failed_verification` (after retries exhausted) | `1` | Up to `--max-retries` | Yes |
| `proc.returncode == 0`, allowlist clean, all checks passed | `passed` | `0` | N/A | Yes |
| `--dry-run` valid | `dry_run` | `0` | N/A | No |

> **Important safety invariant:** On `opencode_error` (`proc.returncode != 0`), still run `snapshot_worktree` + `detect_changed_files` so any partial edits made before crashing are truthfully reported in `changed_files` / `unexpected_files` (never silently hidden and never reverted).

---

## 4. Structured Execution Result Schema

Every terminal code path emits a consistent JSON object to stdout:

```json
{
  "status": "passed | dry_run | failed_verification | error | quota_exhausted | timeout | allowlist_violation | opencode_error",
  "exit_code": 0,
  "opencode_returncode": 0,
  "failure_reason": null,
  "model_used": "opencode/nemotron-3.5-lightning-free",
  "attempts": 1,
  "changed_files": [],
  "unexpected_files": [],
  "checks": [
    {
      "name": "git_diff_check",
      "passed": true,
      "returncode": 0,
      "output_tail": ""
    }
  ],
  "verification_status": "passed | failed | skipped",
  "model_switches": [],
  "log_dir": "...",
  "log_file": "...",
  "error_tail": ""
}
```

Rules:
- `exit_code` in JSON **always** matches the process return code.
- `opencode_returncode` is `int | None` (`None` on `dry_run`, `error`, `timeout`).
- `failure_reason` is `str | None` (e.g., `"non_zero_exit"`, `"quota_exhausted"`, `"timeout"`, `"allowlist_violation"`, `"verification_failed"`, `"task_not_found"`, `"opencode_not_found"`).
- `verification_status` is `"skipped"` whenever verification gates did not run (including `opencode_error`, `timeout`, `quota_exhausted`, `allowlist_violation`, `dry_run`, `error`).
- `error_tail` is capped (e.g., last 1,500 chars) and never includes host environment variables or secrets.

---

## 5. Subagent Definition: `.agents/agents/opencode-executor.md`

Following the verified frontmatter convention in [.agents/agents/patchproof-reviewer.md](../../.agents/agents/patchproof-reviewer.md):

- **Name:** `opencode-executor`
- **Role:** Dedicated Antigravity subagent that executes an approved task contract strictly through `python scripts/opencode_harness.py` (which invokes the actual OpenCode CLI).
- **Frontmatter:** `name: opencode-executor`, `description: ...`, `model: inherit`, `mainAgent: false`, `subagent: true`, minimal required tools (`read_file`, `run_command`).
- **Behavioral constraints:**
  1. Requires an approved contract file path, explicit `--allow` list, and session `--title`.
  2. Never invents or expands `--allow`.
  3. Always checks the JSON result **and** reads the verbatim `log_file` tail before reporting.
  4. Never masks non-zero exits, never marks a task `APPROVED`, and never stages, commits, pushes, resets, or stashes.
  5. Reports `status`, `exit_code`, `opencode_returncode`, `failure_reason`, `changed_files`, `unexpected_files`, `checks`, `verification_status`, and `log_file` verbatim.

---

## 6. Explicit Handoff & Execution Status Transitions

On completion of any harness run, map harness `status` to `HANDOFF.md` / `ACTIVE_TASK.md` transitions deterministically:

| Harness `status` (exit code) | Task Status Transition | Handoff Record Required |
| --- | --- | --- |
| `passed` (`0`) | `IN_PROGRESS` → `READY_FOR_REVIEW` | Implementation summary, changed files, checks, `log_file` |
| `failed_verification` (`1`) | `IN_PROGRESS` → `CHANGES_REQUESTED` or `BLOCKED` | Failure report with failing check output tail and next action |
| `error` (`2`) | `BLOCKED` | Invalid invocation / missing contract or binary details |
| `quota_exhausted` (`3`) | `BLOCKED` | Model switches tried and quota exhaustion note |
| `timeout` (`4`) | `BLOCKED` | Timeout duration, `model_used`, `log_file` |
| `allowlist_violation` (`5`) | `BLOCKED` | Exact `unexpected_files` list; no automatic revert |
| `opencode_error` (`6`) | `BLOCKED` | `opencode_returncode`, `error_tail`, `changed_files`, `log_file` |

Never transition directly from execution to `APPROVED` without independent orchestrator verification and human review.

---

## 7. Allowed Files (Strict Ownership for TASK-002 Implementation)

1. `scripts/opencode_harness.py` — fail-closed exit-code handling + structured JSON result schema.
2. `tests/unit/test_opencode_harness.py` — comprehensive mocked unit tests (no real network/OpenCode calls).
3. `.agents/agents/opencode-executor.md` — real Antigravity subagent definition invoking `scripts/opencode_harness.py`.
4. `docs/agent-collaboration/PROTOCOL.md` — *only after explicit approval to amend `TASK-001` artifact*: add exit code `6` (`opencode_error`) and execution-to-handoff status transition table.

**Forbidden during TASK-002:**
- Do **not** modify `src/`, existing `tests/`, other `scripts/`, existing `docs/` (other than `PROTOCOL.md` if explicitly authorized), `AGENTS.md`, or existing skills/agents.
- Do **not** overwrite or alter `TASK-001`'s `ACTIVE_TASK.md` or `HANDOFF.md` history.
- Do **not** alter, revert, stage, commit, push, reset, or stash any pre-existing uncommitted work.

---

## 8. Acceptance Criteria

- [ ] `scripts/opencode_harness.py` exits `6` with `status="opencode_error"`, `failure_reason="non_zero_exit"`, `verification_status="skipped"`, `opencode_returncode=<n>`, `log_file`, `error_tail`, and `changed_files` whenever OpenCode exits non-zero on a non-quota error.
- [ ] `scripts/opencode_harness.py` **never** reports `status="passed"` when `proc.returncode != 0`.
- [ ] Every exit path emits JSON matching the structured schema with `json["exit_code"] == process_exit_code`.
- [ ] `opencode_harness.py` preserves existing behaviors: quota fallback (`3`), timeout (`4`), allowlist violation (`5`), verification failure retries (`1`), invalid task/missing binary (`2`), and successful pass (`0`).
- [ ] `tests/unit/test_opencode_harness.py` tests all scenarios without invoking the real OpenCode CLI or network:
  - [ ] Non-zero non-quota exit (e.g., `EPERM` crash, exit `1`) -> `opencode_error` (`6`)
  - [ ] Non-zero non-quota exit with partial edits inside/outside `--allow` -> reports `changed_files` / `unexpected_files` truthfully
  - [ ] Quota/429 failure -> switches model; all exhausted -> `quota_exhausted` (`3`)
  - [ ] Timeout (`TimeoutExpired`) -> `timeout` (`4`)
  - [ ] Allowlist violation on exit `0` -> `allowlist_violation` (`5`)
  - [ ] Verification failure -> retries up to `--max-retries` then `failed_verification` (`1`)
  - [ ] Successful execution -> `passed` (`0`) with `verification_status="passed"`
- [ ] `.agents/agents/opencode-executor.md` exists, follows `.agents/agents/patchproof-reviewer.md` frontmatter schema, and invokes `scripts/opencode_harness.py` with strict fail-closed reporting rules.
- [ ] `ruff check scripts/opencode_harness.py tests/unit/test_opencode_harness.py` exits `0`.
- [ ] `mypy --strict scripts/opencode_harness.py tests/unit/test_opencode_harness.py` exits `0`.
- [ ] `pytest -q tests/unit/test_opencode_harness.py` exits `0` with all new tests passing.
- [ ] `git diff --check` exits `0` and zero pre-existing uncommitted files are altered.

---

## 9. Risks and Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Non-quota error text accidentally matches a broad `QUOTA_MARKERS` substring (e.g. `"429"` in a file path or line number) | False model fallback instead of fail-closed `opencode_error` | Keep marker matching conservative; test non-quota crash messages explicitly; document follow-up if regex tightening is needed. |
| Changing JSON schema breaks callers expecting old keys | Regression in scripts/workflows | Keep all existing keys (`status`, `model_used`, `attempts`, `changed_files`, `checks`, `model_switches`, `log_dir`) and add new fields strictly additively. |
| `.agents/` is gitignored so `.agents/agents/opencode-executor.md` will not appear in `git status` | Missed file during review | Explicitly verify with `Test-Path` and `read_file` during orchestrator inspection and note it in the review report. |
| Subagent `opencode-executor` run inside sandbox hits `EPERM` on `opencode.log` | OpenCode crashes immediately | Expected with fail-closed fix: harness now reports `opencode_error` (`6`) cleanly instead of false `passed` (`0`). |
| Overlapping with unapproved `TASK-001` changes | Confusion in `PROTOCOL.md` / `ACTIVE_TASK.md` | Keep `TASK-002` in its own contract file (`TASK-002.md`); make `PROTOCOL.md` edit strictly conditional on human approval. |

---

## 10. Verification Commands (Post-Implementation)

```powershell
ruff check scripts/opencode_harness.py tests/unit/test_opencode_harness.py
mypy --strict scripts/opencode_harness.py tests/unit/test_opencode_harness.py
pytest -q tests/unit/test_opencode_harness.py
git diff --check
git status --short
Test-Path .agents/agents/opencode-executor.md
python scripts/opencode_harness.py --dry-run `
  --task docs/agent-collaboration/TASK-002.md `
  --allow scripts/opencode_harness.py tests/unit/test_opencode_harness.py .agents/agents/opencode-executor.md `
  --test tests/unit/test_opencode_harness.py `
  --title "TASK-002: Reliable Agent Execution & Delegation"
```

---

## 11. Preparation Status

- No source code, test code, or agent definition has been modified yet.
- `TASK-001` artifacts (`ACTIVE_TASK.md`, `PROTOCOL.md`, `HANDOFF.md`) were left untouched and unassumed.
- No Git staging, commit, push, reset, or stash was performed.
- **Next step:** Human reviews and approves (or adjusts) this `TASK-002` contract before implementation begins.
