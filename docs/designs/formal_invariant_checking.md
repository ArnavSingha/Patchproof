# Formal Invariant Checking for PatchProof Decision Logic

* **Author:** PatchProof Engineering
* **Date:** 2026-12-20

## Overview

Instead of rewriting PatchProof in an experimental language like Rattle or maintaining a separate hand-translated Z3 model that can drift from Python, this concept verifies PatchProof's pure decision logic directly inside `pytest` with zero new dependencies.

The first target is `RegressionClassifier` (`src/patchproof/sandbox/classifier.py`). The second target is `ProofCertificate` canonicalization and version dispatch (`src/patchproof/reporting/certificate.py`). Docker CLI flags, AST parsing, cryptographic primitive soundness, and same-process runtime-guard forgery stay out of scope.

## Analysis

Three read-only Goldfish reviewers (`egm-design`, `egm-zoom-out`, `egm-inventive-catalyst`) inspected `classifier.py`, `test_classifier.py`, and `certificate.py` directly. They converged on three real code defects and two design contradictions:

### Confirmed Code Findings Raised During Review
1. **Exit-code masking hole (`classifier.py:241-245`):** `unexplained_failure` is gated by `and pre_existing_failures == 0`. When any pre-existing failure is present, a mismatched or abnormal patched exit code (for example `exec_exit=137` with `report_exit=1`) skips `REJECTED` and falls into `SUSPICIOUS` (`classifier.py:280`).
2. **Dead branch (`classifier.py:294-299`):** `elif patched_result.exit_code != patch_report.exit_code: det_verdict = PatchVerdict.INCONCLUSIVE` is unreachable. If `pre_existing_failures == 0`, line 256 already returned `REJECTED`; if `pre_existing_failures > 0`, line 280 already returned `SUSPICIOUS`.
3. **Unchecked version fallback (`certificate.py:287-306`):** `verify_certificate()` uses `else:` to route any unknown `cert.version` string (not only `"1.0"` and `"2.0"`) into the legacy pipe-delimited serializer, where `assertion_baseline_count or ''` collapses `0` and `None`.

### Core Contradictions and Proposed Resolutions
- **Zero new dependencies vs. mutation testing:** Python has no built-in mutation tester. Rather than adding a mutation-testing library or building a custom AST mutator, run a small in-process perturbation check (or one-off manual scratch break) proving the oracle fails when a verdict branch or precedence row is flipped.
- **Direct execution vs. inline side signals:** `classify()` calls `extract_runtime_profile`, `reconcile_runtime_profiles`, and `evaluate_coverage_regression` inline. Extracting Stage 1 + Stage 3 verdict precedence into a small pure decision function lets an exhaustive truth-table test cover every flag combination without mocks or huge synthetic `stdout` strings.
- **Exhaustive checking vs. mirror tautology:** Encoding the existing `if/elif` order as the test table would codify bugs like the dead branch at line 294. The 49-pair outcome matrix and precedence lattice must be written as an independent declarative policy table derived from PatchProof's acceptance rules.

### What Exhaustive Verification Still Misses
- Upstream parser errors (when both `total_collected` and `len(test_cases)` are undercounted equally).
- Outcome- and count-preserving test tampering (replacing `assert x == 42` with `assert True`).
- Renamed/split tests masking regressions as `REMOVED_TEST` + `NEW_TEST_PASSING` (`SUSPICIOUS`).
- Docker isolation escapes, AST bypasses, and same-process runtime-guard forgery.

## Goals vs. Non-Goals

* **Phase 1 — `RegressionClassifier` Decision Integrity (First Target):**
  - Move patched exit-code consistency checking (`exec_exit != report_exit`) above `pre_existing_failures`, returning `INCONCLUSIVE` to match baseline behavior (`classifier.py:68`) and removing the dead branch at `classifier.py:294`.
  - Extract a small pure verdict-precedence helper inside `classifier.py` (inputs: counts/booleans/flags; output: `(verdict, summary)`). Keep `classify()` as the thin wrapper that gathers signals and calls the helper.
  - Add an exhaustive 49-pair `(baseline, patched)` `@pytest.mark.parametrize` test for `_classify_transition()` and a parametrized precedence truth-table test over the extracted helper (covering `pre_existing_failures × exit_code_mismatch`, every `SandboxFailureReason`, and `REJECTED`/`INCONCLUSIVE` baselines in `test_paired_no_positive_trust_invariant_across_profiles`).
* **Phase 2 — `ProofCertificate` Canonicalization & Version Dispatch:**
  - Restrict `verify_certificate()` version dispatch strictly to `("1.0", "2.0", "1.1", "2.1")` (reject unknown versions instead of falling back to legacy pipe-delimited serialization).
  - Add injectivity tests over `_compute_canonical_json_payload()` (`0` vs `None`, Unicode, `|` delimiters, type mismatches).
* **Phase 3 — Mitigating the 4 Previously Missed Verification Gaps:**
  - **Upstream parser undercounts:** Cross-check parsed `test_cases` against a second structured source (such as `--junitxml` output or summary-line total counts) so equal undercounts of `total_collected` and `len(test_cases)` fail closed as `INCONCLUSIVE`.
  - **Outcome- and count-preserving test tampering (`assert x == 42` → `assert True`):** Compare normalized assertion AST shapes per test function in `anti_cheat.py` rather than assertion counts alone, while keeping `allow_test_edits=False` as the default.
  - **Renamed/split tests masking regressions:** Escalate `removed_tests > 0` to `REJECTED` when `allow_test_edits=False` (keeping `SUSPICIOUS` only when test edits are explicitly permitted).
  - **Docker escapes, AST bypasses, and runtime-guard forgery:** Close the known `docker_cli.py` gaps (`-u`, `--mount`, anchored checks, stripped `SecurityPolicy.user`) and `anti_cheat.py` path/syntax gaps; run the 4 skipped Docker tests in Linux CI. Keep in-process runtime telemetry explicitly labeled as best-effort diagnostic only — it cannot be made unforgeable against same-process Python code without an external privilege boundary.
* **Out-of-Scope Non-Goals:**
  - Installing Rattle, `z3-solver`, `crosshair-tool`, or a mutation-testing dependency.
  - Building a separate formal-verification DSL or framework outside `pytest`.
  - Introducing `ptrace` or privileged containers to instrument in-process Python assertions.

## Alternatives Weighed

- **Adopt `anthropics/rattle` directly:** Rejected. Research preview targeting x86-64 Linux binaries; PatchProof is Python 3.11+ on Windows with Docker sandboxes.
- **Hand-translated Z3 model of `RegressionClassifier`:** Rejected. Adds a second specification that can silently drift from the Python implementation, and the transition domain (49 pairs) is small enough for exhaustive execution.
- **CrossHair directly on `RegressionClassifier.classify()`:** Rejected for Target 1. Pydantic v2 Rust validators and inline regex/string helpers create symbolic-execution barriers; only consider CrossHair later for extracted pure-Python helpers with unbounded inputs.
- **Separate formal-check framework / custom AST mutator:** Rejected by YAGNI review. Standard `@pytest.mark.parametrize` inside `test_classifier.py` covers the finite space in milliseconds with zero new files or dependencies.

## Key Decisions & Staging for Next Steps

1. **Patched exit-code mismatch with `pre_existing_failures > 0`:** Check `exec_exit != report_exit` before `pre_existing_failures` and return `INCONCLUSIVE` (symmetric with baseline `classifier.py:68`). Abnormal crash/timeout/OOM conditions remain `REJECTED`.
2. **Pure verdict-precedence helper:** Extract Stage 1 + Stage 3 precedence into a small pure helper inside `classifier.py` so exhaustive truth-table tests run directly without mocks or synthetic `stdout`.
3. **Version-dispatch allowlisting:** Lock `verify_certificate()` strictly to `("1.0", "2.0", "1.1", "2.1")` in Phase 2.
4. **Phased gap closure:** Execute Phases 1, 2, and 3 as separate, small OpenCode-harness increments rather than one monolithic change. Keep same-process runtime telemetry explicitly scoped as best-effort diagnostic unless an out-of-process boundary is ever adopted.
