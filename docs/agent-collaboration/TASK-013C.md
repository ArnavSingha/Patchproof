# TASK-013C — Safe `TASK-012` Integration (`--python-hash-seed` Path A)

- **Status:** `APPROVED_AND_MERGED` *(post-merge CI run `51596459872` noted as in-progress at closeout check)*
- **Merge Date:** December 24, 2026
- **Repository:** `ArnavSingha/Patchproof`
- **PR:** https://github.com/ArnavSingha/Patchproof/pull/3 (`closed`, `merged: true`, `merged_by: ArnavSingha`)
- **Base `main` (pre-merge):** `8027c2d811bc61b08034544eaa7d55139d95f56e`
- **Feature Commit:** `af0c719f9f8bd0c17a536bf4aec99f573b228b73`
- **Merge Commit (`origin/main`):** `c336f89c9ad272aa5dd3ae5a4522e1f2fc43e0cc`

---

## 1. Summary

Minimal feature-only Path A port of frozen **`TASK-012`** (`--python-hash-seed` deterministic verification environment) merged into `main` without pulling the uncommitted `src/patchproof/cli/` package refactor, `.gitattributes`, or `--staged`.

- **Diff scope (`8027c2d..c336f89`):** Exactly **6** authorized files (`+315 / -22`).
- **PR description note:** PR #3 retained GitHub's default template text at merge time (the detailed description update form was not submitted before merge). All evidence is recorded here verbatim.

---

## 2. Merged Six-File Checksums (Verified on `origin/main` = `c336f89`)

| File | SHA-256 | Verified on `origin/main` |
|---|---|---|
| `src/patchproof/cli_parser.py` | `0fc150d375e72077ca3be5c9c1e0ffb917994b5dfe05c342e4bb8d14d2b67aac` | **`MATCH`** |
| `src/patchproof/cli.py` | `cdb3bf0e2f29bb8b8da3e4a25f258df64ad26be87e8883d73b2b9e6c3296d883` | **`MATCH`** |
| `src/patchproof/core/verification_service.py` | `7d61b247e751fb40e4ca79b756a3003a67ef0fc1e370faf33661fdc5e7235999` | **`MATCH`** *(byte-for-byte `TASK-012`)* |
| `src/patchproof/models/sandbox.py` | `ba9603edc046b090cc6170e088048cd7276d074ee42d9076e815247169269b88` | **`MATCH`** |
| `tests/unit/sandbox/test_comparative.py` | `2024a283a365c58d918498d87a1e825a84bb34d8dc7108d05f9e6a8ff724046b` | **`MATCH`** |
| `tests/unit/cli/test_verify_hash_seed.py` | `1dc1a70bdcf93e0e5bd5adae2a6504778c50aca7c7585b46215b089465713d83` | **`MATCH`** *(byte-for-byte `TASK-012`)* |

### Frozen `TASK-010` Integrity Checksums

| File | `origin/main` (`c336f89`) | Original OneDrive Repo |
|---|---|---|
| `scripts/skill_evolution.py` (`b1e7b880...`) | **`MATCH`** | **`MATCH`** |
| `tests/unit/test_skill_evolution.py` (`1e8a4085...`) | **`MATCH`** | **`MATCH`** |

---

## 3. Verification Evidence

- **Local (`task-1687`):** `187 passed, 3 skipped, 0 failed`; `ruff` exit `0`; `mypy --strict` exit `0` on `win32`, `linux`, and `darwin`; real Docker seed `0` → `[3, 3]`, seed `12345` → `[4, 4]`.
- **Enforcing pre-commit hook (`task-1694`, `--python-hash-seed 0`, zero `--no-verify`):** **`Verdict: ACCEPTED`** (`705` preserved, `667` passing preserved, `0` regressions, `0` tampering alerts, Baseline exit `0` `88.64s`, Patched exit `0` `87.88s`).
- **Independent read-only adversarial audit:** `egm-codebase-details` (`229fefa9-96b3-43ae-9ad1-1fa50d91a457`) — **`PASS`** (0 blockers, 0 majors, 1 non-blocking nit: non-JSON stderr notice not directly asserted in `tests/unit/cli/test_verify_hash_seed.py`).
- **Pre-merge PR #3 GitHub Actions (`af0c719`):** **`9 / 9` `success`**:
  - CI run: https://github.com/ArnavSingha/Patchproof/actions/runs/51595034528 (`ubuntu-latest`/`windows-latest`/`macos-latest` `3.13`, `test 3.11/3.12/3.13`, `lint-and-typecheck`, `docker-smoke`)
  - PatchProof PR Verification Gate: https://github.com/ArnavSingha/Patchproof/actions/runs/51595034530 (`PatchProof Sandbox Verification`)
- **Post-merge CI run (`c336f89`):** https://github.com/ArnavSingha/Patchproof/actions/runs/51596459872 (in progress at user's last check; URL preserved for final green confirmation).

---

## 4. Non-Mutation & Boundaries

- No source-code or test-file changes made during this closeout record.
- `TASK-010`, `TASK-011A`, and `TASK-012` remain **`FROZEN`**.
- `Track B`, `Phase 2B`, and `Phase 2C` remain **`UNAUTHORIZED` / `DEFERRED`**.
- Original OneDrive dirty working tree preserved intact.
