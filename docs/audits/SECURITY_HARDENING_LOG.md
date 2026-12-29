# PatchProof Security Hardening Log

Running engineering record of completed security audits, hardening milestones, OpenCode harness collaborations, verification results, and remaining limitations.

**Last Updated:** 2026-12-21  
**Branch:** `main` (uncommitted working tree — nothing committed or pushed)

---

## Current Verification Baseline

| Gate | Command | Result |
| --- | --- | --- |
| **Pytest** | `pytest -q` | Exit `0` — **761 passed**, **0 failed**, **7 skipped**, **768 total** (includes 2 benchmarks) |
| **Ruff** | `ruff check .` | Exit `0` — `All checks passed!` |
| **Mypy** | `mypy --strict src/patchproof tests/` | Exit `0` — `Success: no issues found in 119 source files` |
| **Whitespace** | `git diff --check` | Exit `0` |

### Pre-Existing Skipped Tests (7)
- **4 Docker-gated tests** (skipped: `"Docker daemon not available or not Linux mode"`):
  1. `tests/integration/test_e2e.py:266` (`test_live_docker_patch_verification_and_cleanup`)
  2. `tests/unit/sandbox/test_comparative.py:498` (`test_live_docker_comparative_evaluation`)
  3. `tests/unit/sandbox/test_runner.py:790` (`test_live_docker_container_execution`)
  4. `tests/unit/sandbox/test_runner.py:809` (`test_live_docker_container_execution_with_git_dir`)
- **3 Windows symlink privilege tests** (skipped: `"Symlink creation requires elevated privileges on Windows"`):
  5. `tests/unit/sandbox/test_comparative.py:396` (`test_staging_copy_detects_symlink_traversal` — mocked variant passes)
  6. `tests/unit/sandbox/test_comparative.py:454` (`test_patch_applier_rejects_targeting_symlink`)
  7. `tests/unit/sandbox/test_comparative.py:475` (`test_comparative_runner_rejects_malicious_symlink_repo`)

---

## Completed Milestones

### 1. Priority A — Container, Git, and MCP Input Hardening
- **`ContainerConfig.image` & `verify_command_security()`** (`src/patchproof/models/sandbox.py`, `src/patchproof/sandbox/docker_cli.py`)
  - Image regex validator (`^[A-Za-z0-9][A-Za-z0-9._/:@-]*$`) and non-zero numeric `UID[:GID]` check in `SecurityPolicy._validate_user`.
  - Rejects forbidden flags (`--privileged`, `--cap-add`, `-v`, `--volume`, `--device`, `--env-file`, host namespaces), `unconfined` security-opts, and missing trailing `entrypoint_command`.
- **`git archive` Revision Argument Injection** (`src/patchproof/core/git_provider.py`)
  - Rejects empty, leading `-`, or whitespace/control chars in `ref`, and adds `--` separator in `export_git_tree()`.
- **MCP Tool & JSON-RPC Validation** (`src/patchproof/mcp.py`)
  - Added `_validate_mcp_git_ref`, `_validate_mcp_coverage_tolerance` (rejecting `NaN`/`inf`/`<0`), hardened `handle_heal_tool` (`allow_test_edits=False`, repo/timeout/iteration bounds `1..10`), and guarded `MCPServer.process_request` against non-dict payloads (`-32600` / `-32602`).

### 2. Priority B — Anti-Cheat, Staging Isolation, and Verdict Integrity
- **B1:** Added `_resolve_safe_subpath()` in `src/patchproof/core/anti_cheat.py`.
- **B2:** Failed closed with `INFRASTRUCTURE_FAILURE` (`SETUP_ERROR`) in `src/patchproof/sandbox/comparative.py` when `export_git_tree()` fails in a git repo.
- **B3:** Preserved `PatchVerdict.REJECTED` when `anti_cheat_report.tampering_detected` occurs on an already-`REJECTED` result.
- **B4:** Removed hardcoded `DEFAULT_HMAC_SECRET` and rejected unknown `cert.algorithm` values in `src/patchproof/reporting/certificate.py` (ephemeral fallback removed in Milestone 5).
- **B5:** Injected `patchproof_runtime_guard.py` after `apply_patch()` and persisted nonced assertion counts on `ComparativeExecutionResult`.

### 3. Classifier Integrity & Precedence Hardening
- Explicit transition rules for all `TestOutcome` pairs (`PASS`, `FAIL`, `ERROR`, `SKIPPED`, `XFAIL`, `XPASS`, `None`).
- Strict verdict precedence (`REJECTED` > `SUSPICIOUS` > `INCONCLUSIVE` > `ACCEPTED`).
- `_validate_report_consistency()` checks `total_collected == len(test_cases)`, non-blank unique test identifiers, and `passed_count`/`failed_count` consistency.
- Added adversarial regression tests and Hypothesis property tests in `tests/unit/sandbox/test_classifier.py`.

### 4. Runtime Guard Hardening & Telemetry Trust Policy Finalization
- Blocked patch paths targeting `patchproof_runtime_guard.py`, `patchproof_runtime_guard/*`, `sitecustomize.py`, `usercustomize.py`, and `*.pth`.
- Independent per-run nonces (`baseline_guard_nonce` / `patched_guard_nonce`), duplicate/replayed stdout marker rejection (`stdout.count(prefix) > 1`), inconsistent `assertions_by_test` rejection, and `collected_count` regression checks.
- Preserved `python -m pytest` entrypoints and propagated `SandboxSecurityError` / `DockerUnavailableError` in `_single_runner()`.
- Reproduced single-forged-marker same-process limitation and finalized the **No-Positive-Trust Invariant** via 3-stage reconciliation in `RegressionClassifier.classify()`.
- Updated `docs/TEST_STRATEGY.md`, `runtime_guard.py`, and `explain_certificate()` to describe runtime telemetry as best-effort advisory diagnostics.

### 5. Proof-of-Patch Certificate Hardening (Antigravity + OpenCode Collaboration)
- Executed via OpenCode (`opencode/nemotron-3.5-lightning-free`) sessions `PatchProof-Cert-Step1` and `PatchProof-Cert-Step2`, with independent Antigravity diff audit fixing 4 defects (`0` vs `None` in JSON canonicalization, custom `key_id` matching in `TrustStore`, missing `import os` in `commands_verify.py`, Ruff formatting).
- Removed ephemeral `secrets.token_hex(32)` fallback; `generate_certificate()` now requires explicit credentials (`private_key_pem`, `secret_key`, or `PATCHPROOF_HMAC_SECRET`).
- Added `key_id: str | None = None` to `ProofCertificate` (auto-derived SPKI SHA-256 `[:16]` for Ed25519) and matched custom `key_id` or SPKI fingerprint prefix in `TrustStore.verify_certificate()`.
- Canonical JSON serialization for versions `"1.1"` / `"2.1"` preserving raw `0` vs `null` and unambiguous Unicode/pipe handling; legacy pipe-delimited verification kept for `"1.0"` / `"2.0"`.
- Updated `mcp.py` (`certificate_status = "signed" | "unsigned_no_credentials" | "error"`) and `commands_verify.py` (explicit missing-credential errors and unsigned `--in-toto` warning).
- Added cross-process Ed25519 sign/verify test, `0` vs `None` + pipe-char test, and MCP unsigned-status test.

### 6. Reusable Contract-First OpenCode Harness
- Added `scripts/opencode_harness.py` (Rattle-inspired spec-first loop): `shell=False`, `stdin=DEVNULL`, `timeout=240s`, visible `--title`, opt-in `--auto`, SHA-256 pre/post file-allowlist guard (stops immediately on out-of-scope edits without retrying), free-model fallback chain (`nemotron-3.5-lightning-free` -> `deepseek-v4.1-flash-free` -> `big-pickle` -> `mimo-v2.6-flash-free`), and automated `ruff` + `mypy --strict` + targeted `pytest` + `git diff --check` gate with up to 2 auto-retries inside `--allow`.

### 7. Formal Invariant Checking — Phases 1 & 2
- Published RFC: `docs/designs/formal_invariant_checking.md`.
- **Phase 1 (`classifier.py`, `test_classifier.py`):** Extracted pure `_evaluate_verdict(...)` helper; moved `patched_exec_exit != patched_report_exit` ahead of `pre_existing_failures` (returning `INCONCLUSIVE`, removing dead branch); added exhaustive 49-pair `(baseline, patched)` `@pytest.mark.parametrize` oracle, precedence truth-table tests, and end-to-end exit-mismatch test.
- **Phase 2 (`certificate.py`, `test_certificate.py`):** Restricted `verify_certificate()` version dispatch strictly to `("1.0", "2.0", "1.1", "2.1")` (rejecting unknown versions); added unknown-version and canonical JSON injectivity tests.

### 8. Phase 3 — Boundary, Anti-Cheat, Post-Audit & Parser Cross-Check Hardening
- **`models/sandbox.py`:** `SecurityPolicy._validate_user()` now returns stripped `cleaned` value.
- **`docker_cli.py`:** Validated short `-u` / `-u=` / `-u<val>` flags, rejected writable `type=bind` `--mount` arguments, and anchored `/.git` tmpfs and `patchproof.managed=true` checks to actual `--mount` / `--label` flags.
- **`anti_cheat.py`:** Validated `rel_path` with `_resolve_safe_subpath()` before `git show`.
- **`mcp.py`:** `handle_verify_git_tool()` now rejects any `target` outside `("uncommitted", "head")`.
- **`comparative.py`:** Added `_apply_post_audit_policy()` (typed with `AntiCheatAuditReport`) across all 5 return paths so `anti_cheat_report` findings are never dropped; escalated `removed_tests_count > 0` to `REJECTED` when `allow_test_edits=False`.
- **`parser.py`:** Added `_extract_summary_total(stdout)` (final anchored pytest summary footer) and optional DTD/ENTITY-rejecting `_extract_junit_xml_total(junit_xml)` so `total_collected = max(len(test_cases), summary_total, junit_total)` catches parser undercounting and fails closed as `INCONCLUSIVE`. Updated 3 mocked stdout strings in `tests/unit/sandbox/test_concurrent_staging.py` caught by this check.

---

## Remaining Open Items
1. **Linux CI verification:** Run the 4 Docker-gated tests and 3 symlink tests in a Linux Docker CI runner (not executable locally on Windows without elevated symlink privilege and Linux Docker daemon).
2. **Cleanup before commit:** Remove stray untracked `pytest_output.txt` before staging files.
3. **Documented trust limitation:** Same-UID/same-process Python tests can still inspect `sys.modules["patchproof_runtime_guard"]` and forge a single valid marker; deterministic security guarantees rest on Docker isolation, AST/git checks, and test-outcome invariants.
