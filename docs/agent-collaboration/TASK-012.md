# TASK-012 — Deterministic Verification Environment (`--python-hash-seed`)

- **Status:** `APPROVED_WITH_QUALIFICATIONS`
- **Freeze State:** `FROZEN`
- **Approval Date:** December 24, 2026
- **Approved By:** Human Engineering Approver
- **Prior Status:** `IMPLEMENTATION_IN_PROGRESS`

---

## 1. Task & Authorization Boundaries

- **`TASK-010`:** `APPROVED_WITH_QUALIFICATIONS` & `FROZEN`
- **`TASK-011A`:** `PENDING_REMOTE_CI`
- **`TASK-012`:** **`APPROVED_WITH_QUALIFICATIONS` & `FROZEN`**
- **`Track B`:** `UNAUTHORIZED`
- **`Phase 2B`:** `DEFERRED` / `NOT AUTHORIZED`
- **`Phase 2C`:** `DEFERRED` / `NOT AUTHORIZED`

No further source-code or test-file changes are authorized under `TASK-012`.

---

## 2. Final Approved Six-File Allowlist & SHA-256 Checksums

| File | Bytes | Lines | SHA-256 |
|---|---:|---:|---|
| `src/patchproof/cli_parser.py` | `17578` | `517` | `29561171ca17ff3d023a5890e076760403f44a1f1878bc507e28e352ecf84056` |
| `src/patchproof/cli/commands_verify.py` | `20757` | `502` | `236681cc7387fdb0bd7e5a1eb6bed9df67442764b5230f12ed928eb995d0c97e` |
| `src/patchproof/core/verification_service.py` | `7500` | `191` | `7d61b247e751fb40e4ca79b756a3003a67ef0fc1e370faf33661fdc5e7235999` |
| `src/patchproof/models/sandbox.py` | `17378` | `450` | `027d03cbd65b0ec39f47eee176a4e0924471b5ed2a7fd1bd4de1aebff3b30fe4` |
| `tests/unit/sandbox/test_comparative.py` | `35921` | `919` | `39f5cdad7a8f57b8dbb1edeff871922d58208f98ab0aa145ad37a5a8b78e198a` |
| `tests/unit/cli/test_verify_hash_seed.py` | `4855` | `159` | `1dc1a70bdcf93e0e5bd5adae2a6504778c50aca7c7585b46215b089465713d83` |

### Preserved Unchanged Baselines

| File | Milestone | SHA-256 |
|---|---|---|
| `scripts/skill_evolution.py` | `TASK-010` (`FROZEN`) | `b1e7b880c08c4d110047c8731eeb398c8376016997b7446b818fc76f22441208` |
| `tests/unit/test_skill_evolution.py` | `TASK-010` (`FROZEN`) | `1e8a408546502ef3f210c4b06cbb9dce9fc2da7650902bda24d913bc5e51ba45` |
| `tests/unit/test_process_safety.py` | `TASK-011A` (staged) | `57bae26ad222ab07c8ed277bf53ea3d6dd831418c6fa6e2da6aeb52a7006498e` |

---

## 3. Final Verification Evidence (`task-1544`)

| Gate | Result | Exit Code |
|---|---|---:|
| Ruff (`ruff check --no-cache`) | `All checks passed!` | `0` |
| Mypy strict (`mypy --strict`) | `Success: no issues found in 6 source files` | `0` |
| Unit & regression suite | **`227 passed, 3 skipped, 0 failed`** | `0` |
| Real Docker seed `0` | Baseline/patched counts **`[3, 3]`** (`IDENTICAL=True`) | `0` |
| Real Docker seed `12345` | Baseline/patched counts **`[4, 4]`** (`IDENTICAL=True`) | `0` |

Note: Non-JSON mode emits `patchproof: deterministic PYTHONHASHSEED=<seed>` to stderr whenever a seed is explicitly supplied (`commands_verify.py:475-478`).

---

## 4. Independent Adversarial Audit

- **Auditor:** `egm-codebase-details` (`664391ec-a519-4275-be2d-ed9776f09475`, `TASK-012 Final Hardening Auditor`)
- **Prior full audit:** `egm-codebase-details` (`e7ef04cd-645c-464b-882a-a0eb0c35f50b`, `PASS`)
- **Final Verdict:** **`PASS`** (**0 blockers, 0 majors**)

---

## 5. Outstanding Qualification (Preserved on Approval)

1. **Non-blocking audit nit:** In `src/patchproof/models/sandbox.py`, perform ASCII decimal validation (`val.isascii() and val.isdigit()`) before `lstrip("0")` to avoid unnecessary string allocation on invalid non-digit input.

---

## 6. Non-Mutation Confirmation

- No source-code or test-file changes were made during this administrative finalization.
- No Git staging, commits, pushes, merges, cleanup, or deletions were performed.
- All backups, scratch scripts, `run_*` directories, `HANDOFF.md`, `.agents/`, and existing dirty repository state remain preserved.
