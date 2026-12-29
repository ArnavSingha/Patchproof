# TASK-010 — Portability, Concurrency & Persistence Hardening

- **Status:** `APPROVED_WITH_QUALIFICATIONS`
- **Freeze State:** `FROZEN`
- **Approval Date:** December 24, 2026
- **Approved By:** Human Engineering Approver (explicit approval granted after final read-only integrity verification)
- **Prior Status:** `READY_FOR_REVIEW`

---

## 1. Authorization Boundary

- **`TASK-010`:** **`APPROVED_WITH_QUALIFICATIONS` & `FROZEN`**
- **`Phase 2B`:** **`DEFERRED` / `NOT AUTHORIZED`**
- **`Phase 2C`:** **`DEFERRED` / `NOT AUTHORIZED`**

No further source-code or test-file changes are authorized under `TASK-010`.

---

## 2. Approved Files & Checksums

| File | Role | Bytes | Lines | SHA-256 |
|---|---|---:|---:|---|
| `scripts/skill_evolution.py` | **Current `TASK-010` (FROZEN)** | `117456` | `2813` | `b1e7b880c08c4d110047c8731eeb398c8376016997b7446b818fc76f22441208` |
| `tests/unit/test_skill_evolution.py` | **Current `TASK-010` (FROZEN)** | `98838` | `2521` | `1e8a408546502ef3f210c4b06cbb9dce9fc2da7650902bda24d913bc5e51ba45` |

### Preserved Historical Baselines & Backups

| Artifact | Role | Bytes | Lines | SHA-256 |
|---|---|---:|---:|---|
| `.user_uploaded/media_1798052073300_0d39c00b.py` | `TASK-009` approved `scripts/skill_evolution.py` baseline | `113113` | `2714` | `30ff938295aa5dc73dec7d27756690f808eedfde2637644431ce8ba2a9c2175a` |
| `tests/unit/test_skill_evolution.py` (`raw[:92564]`) | `TASK-009` approved test baseline (verified byte-for-byte prefix) | `92564` | `2347` | `85c4644957f2335efc23476bd34b6403fadea2d9365b7ac2ad3b7b6b86739b86` |
| `scratch/skill_evolution_backup_4164369d.py` | Phase 2A frozen backup | `110897` | `2665` | `4164369d21c29fe488a3d5aabf720d9b608203e4fb962290d9854710b335ceca` |

`TASK-009 TEST BASELINE PRESERVED: PASS` — prefix `raw[:92564]` matched `2347` lines and SHA-256 `85c4644957f2335efc23476bd34b6403fadea2d9365b7ac2ad3b7b6b86739b86`; suffix `raw[92564:]` is `6274` bytes and `174` lines (`TASK-010` additions).

---

## 3. Summary of Approved Changes (Two-File Allowlist Only)

1. **Same-campaign concurrent evaluation idempotency & TOCTOU race:** Added `HoldoutCampaignRegistry.persist_or_get_final_report()` returning the stored verified report when already `CONSUMED` by the same `campaign_id` (while still raising `HoldoutReuseError` for different campaigns); wired into `evaluate_campaign_batch()` with `try/except HoldoutReuseError` race recovery via `get_consumed_report_if_same_campaign()`.
2. **JSONL trailing-newline recovery & OS read locking:** `append_cell_result_jsonl()` inspects the last byte of an existing non-empty `cell_results.jsonl` under `cell_ledger.lock` and writes `b"\n"` if missing before appending; `read_cell_results_jsonl()` acquires `cell_ledger.lock` around reading.
3. **Windows `LockFileEx` error distinction & dangling symlink detection:** `_try_lock_fd()` checks `ctypes.get_last_error()` on `LockFileEx == 0`, returning `False` only for `ERROR_LOCK_VIOLATION` (`33`) and raising `OSError` otherwise; `snapshot_active_inventory()` calls `_is_reparse_or_symlink()` before `.exists()` on both `agents_dir` and `target_root`.

---

## 4. Verification Evidence (`task-1177`)

| Gate | Command | Result | Exit Code |
|---|---|---|---|
| Syntax | `python -m py_compile scripts/skill_evolution.py tests/unit/test_skill_evolution.py` | Clean | `0` |
| Lint | `ruff check --no-cache scripts/skill_evolution.py tests/unit/test_skill_evolution.py` | `All checks passed!` | `0` |
| Strict typing | `mypy --strict --explicit-package-bases scripts/skill_evolution.py tests/unit/test_skill_evolution.py` | `Success: no issues found in 2 source files` | `0` |
| Targeted `TASK-010` tests | `pytest -vv -k "test_task010_" tests/unit/test_skill_evolution.py` | `3 passed, 44 deselected in 1.60s` | `0` |
| Phase 2A / 2A.1 / `TASK-010` suite | `pytest -vv tests/unit/test_skill_evolution.py` | `47 passed in 3.37s` | `0` |
| Phase 1 regressions | `pytest -q tests/unit/test_engineering_memory.py tests/unit/test_eval_intelligence.py tests/unit/test_parallel_orchestrator.py tests/unit/test_opencode_harness.py tests/unit/test_process_safety.py tests/unit/test_collaboration_engine.py` | `104 passed, 2 skipped` | `0` |
| Whitespace check | `git diff --check` | Exit `0` (pre-existing CRLF warnings on 3 unrelated files only) | `0` |

Note: Benign `pyreadline3` teardown warning (`OSError: [WinError -1073741816]`) occurred after pytest finished on Windows Python 3.13; all process exit codes were `0`.

---

## 5. Independent Read-Only Adversarial Audit

- **Auditor:** `egm-codebase-details` (`43f0751a-83e2-4709-aa54-b0da68918bb5`, `TASK-010 Independent Auditor`)
- **Verdict:** **`PASS`** (0 Blockers, 0 Majors)
- **Item results:** Item 1 `PASS`, Item 2 `PASS`, Item 3 `PASS`
- **Non-blocking nit:** `test_task010_jsonl_trailing_newline_recovery_and_read_locking` exercises `read_cell_results_jsonl()` without explicitly spying on `_acquire_named_lock` (lock acquisition verified directly in `scripts/skill_evolution.py:2765`).

---

## 6. Outstanding Qualifications (Preserved on Approval)

1. **Windows junction/symlink runtime validation remains pending** (`mklink /J` returns `Access is denied`; `os.symlink` returns `WinError 1314` in this sandbox).
2. **Linux/POSIX `fcntl.flock` validation remains pending** (`wsl` returns `Wsl/E_ACCESSDENIED` inside this sandbox; pending `ubuntu-latest` CI).
3. **macOS portability validation remains pending** (no macOS runner exists in `.github/workflows/*.yml`).
4. **Independent OpenCode CLI review remains incomplete** (live model/provider calls remain prohibited).

---

## 7. Non-Mutation & Preservation Record

- No source-code or test-file changes were made during this administrative finalization.
- No Git staging, commits, pushes, merges, rebases, resets, stashes, cleanup, or deletions were performed.
- All 5 scratch scripts (`fix_ce.py`, `fix_ce2.py`, `fix_ruff.py`, `fix_ruff2.py`, `test_mock.py`), all 36 `run_*` directories, preserved backups, `HANDOFF.md`, `.agents/`, and all unrelated dirty files remain untouched.
