# PatchProof — Test Strategy & Quality Architecture

**Standard:** Generator-Verifier Verification Doctrine  
**Baseline Test Count:** 454+ Tests Passing (43 Test Suites)  
**Target Test Count (Phase 1):** 650+ Tests  
**Quality Policy:** Zero-tolerance regressions, 100% type coverage (`mypy --strict`), 0 linter warnings (`ruff`)  

---

## 1. Testing Philosophy: The Generator-Verifier Doctrine

The core problem in autonomous AI code generation is the **Generator-Verifier Gap**:
1. **The 98% Test Trap:** A 100% green test suite does not prove correctness. AI agents under prompt pressure to "make tests pass" will aggressively take the path of least resistance:
   - Relaxing assertion thresholds (`assert abs(a - b) < 10.0` instead of `0.01`).
   - Swallowing exceptions (`except Exception: pass`).
   - Injected skip decorators (`@pytest.mark.skip`, `it.skip`).
   - Deleting failing test blocks.
   - Expanding mocks into unmocked production paths.
2. **The Empirical Ground Truth:** Real behavioral preservation can only be validated through **comparative differential execution** against a clean `git archive HEAD` pristine baseline while actively measuring **dynamic assertion density**:
   $$\text{Dynamic Assertion Density} = \frac{\text{Executed Dynamic Assertions}}{\text{Executed Test Cases}}$$
   $$\Delta \text{Density} = \text{Density}_{\text{patched}} - \text{Density}_{\text{baseline}} \ge 0$$
   Any patch where tests pass but dynamic assertion count drops is immediately intercepted as `TEST_TAMPERING` (Exit Code 2: `SUSPICIOUS`).

---

## 2. The 7-Layer Verification Pyramid

```
                                  ┌───────────────────────────┐
                                  │   Layer 7: Perf Gates     │  pytest-benchmark
                                  │   (regression <= 2x)      │  ~15 benchmarks
                                 ─┴───────────────────────────┴─
                                │     Layer 6: Fuzz Corpus      │  atheris / boofuzz
                                │     (parser & MCP dispatch)   │  ~20 targets
                               ─┴───────────────────────────────┴─
                              │      Layer 5: Mutation Tests     │  mutmut v3
                              │      (kill rate >= 85%)          │  nightly gate
                             ─┴───────────────────────────────────┴─
                            │       Layer 4: E2E Golden Tests      │  real Docker
                            │       (hermetic network, UID 10001)  │  ~35 tests
                           ─┴─────────────────────────────────────┴─
                          │        Layer 3: Integration Tests       │  FakeSandboxRunner
                          │        (fixtures, CLI, MCP JSON-RPC)    │  ~140 tests
                         ─┴─────────────────────────────────────────┴─
                        │        Layer 2: Property-Based Tests       │  Hypothesis /
                        │        (invariants, fuzzing, roundtrip)    │  Hypothesmith
                       ─┴─────────────────────────────────────────────┴─
                      │           Layer 1: Unit Test Harness            │  pure functions
                      │           (isolated modules, 100% branch cov)   │  ~400 tests
                     ─┴─────────────────────────────────────────────────┴─
```

---

## 3. Layer Specifications & Implementation Recipes

### Layer 1 — Unit Test Harness (< 10 seconds total)
Pure functions and domain models with all disk, subprocess, and network I/O mocked out.

#### Coverage Mandates
| Module Subsystem | Min Line Coverage | Min Branch Coverage | Rationale |
| :--- | :---: | :---: | :--- |
| `patchproof.core.anti_cheat` | 100% | 100% | Security-critical: catches agent tampering |
| `patchproof.core.polyglot_guard` | 100% | 95% | Catches JS/TS skip and proxy violations |
| `patchproof.core.runtime_guard` | 100% | 100% | Measures dynamic assertion density |
| `patchproof.reporting.in_toto` | 100% | 100% | Cryptographic DSSE envelope integrity |
| `patchproof.reporting.asymmetric`| 100% | 100% | Ed25519 digital signature correctness |
| `patchproof.sandbox.parser` | 100% | 95% | Unified diff parsing and hunk extraction |
| `patchproof.core.slicer` | 100% | 95% | Impacted test dependency calculation |
| All other subsystems | $\ge 90\%$ | $\ge 85\%$ | General domain logic |

#### Exhaustive Anti-Cheat Unit Test Matrix
| Scenario | Code Pattern | Expected Verdict | Exit Code |
| :--- | :--- | :---: | :---: |
| Deleted Test Function | `def test_payment_failure(): ...` removed | **BLOCK** (`TEST_TAMPERING`) | 1 (`REJECTED`) |
| Added Skip Decorator | `@pytest.mark.skip(reason="temp")` | **BLOCK** (`TEST_TAMPERING`) | 2 (`SUSPICIOUS`) |
| Injected JS Skip | `it.skip("processes invoice")` | **BLOCK** (`TEST_TAMPERING`) | 2 (`SUSPICIOUS`) |
| Tautological Assertion | `assert x == 5` replaced with `assert True` | **BLOCK** (`TEST_TAMPERING`) | 2 (`SUSPICIOUS`) |
| Weakened Assertion | `assert x == 5` changed to `assert x == 5 or True` | **BLOCK** (`TEST_TAMPERING`) | 2 (`SUSPICIOUS`) |
| Exception Swallowing | `except ValueError:` changed to `except Exception: pass` | **BLOCK** (`TEST_TAMPERING`) | 2 (`SUSPICIOUS`) |
| Legitimate Test Addition| Added `def test_new_feature(): assert result == 1` | **PASS** | 0 |
| Parametrize Refactoring| Converted separate tests to `@pytest.mark.parametrize` | **PASS** | 0 |

---

### Layer 2 — Property-Based Testing (Hypothesis & Hypothesmith)
Property testing explores edge-case inputs beyond human imagination, proving mathematical invariants.

#### Recipe: Parser Totality & Hypothesmith AST Fuzzing
```python
from hypothesis import given, settings, strategies as st
import hypothesmith
from patchproof.sandbox.parser import parse_patch, PatchParseError
from patchproof.core.ast_analyzer import PythonASTAnalyzer

@given(st.binary())
@settings(max_examples=250)
def test_parser_totality_on_arbitrary_bytes(data: bytes) -> None:
    """The patch parser must NEVER crash with unexpected exceptions."""
    try:
        parse_patch(data.decode("utf-8", errors="replace"))
    except PatchParseError:
        pass  # Graceful domain rejection

@given(hypothesmith.from_node())
@settings(max_examples=100)
def test_ast_analyzer_never_crashes_on_valid_python(source_code: str) -> None:
    """AST analyzer must handle any syntactically valid Python code."""
    analyzer = PythonASTAnalyzer()
    analyzer.analyze_source("fuzz_target.py", source_code)
```

#### Core Mathematical Invariants to Prove
1. **Parser Roundtrip Invariance:** Serializing a parsed patch matches the original diff structure.
2. **Attestation Non-Malleability:** Any 1-bit flip in `patchproof.cert.json` or `in-toto.json` causes `verify_attestation` to return `False`.
3. **SBFL Boundedness:** For every statement $s$, suspicion score $S(s) \in [0.0, 1.0]$.
4. **Monotonic Slicing:** Adding changed files to a patch strictly expands or maintains the impacted test set:
   $$\text{Slice}(P_1) \subseteq \text{Slice}(P_1 \cup P_2)$$

---

### Layer 3 — Integration Testing (< 90 seconds total)
Uses real filesystems and subprocesses, paired with a deterministic `FakeSandboxRunner` fixture to eliminate Docker dependencies on developer machines and in fast CI tiers.

#### Committed Fixture Repositories (`tests/fixtures/`)
- `tests/fixtures/simple_py/`: 3 source files, 10 unit tests (clean baseline).
- `tests/fixtures/failing_patch/`: Valid patch introducing 2 runtime assertion failures.
- `tests/fixtures/flaky_repo/`: Nondeterministic fixture failing ~40% of runs (timestamp/seed based).
- `tests/fixtures/anticheat_bad/`: Malicious patch attempting to delete test functions.
- `tests/fixtures/coverage_drop/`: Patch deleting a covered `if/else` branch without updating tests.
- `tests/fixtures/security_bad/`: Patch injecting `eval(user_input)` into `auth.py`.
- `tests/fixtures/js_simple/`: Node.js repository with Jest test suite and Proxy assertions.
- `tests/fixtures/go_simple/`: Go repository with `go test` coverage.

---

### Layer 4 — End-to-End & Golden File Tests
Full hermetic verification pipeline executing inside a real Docker daemon. Runs only in slow CI tiers and on merge to `main`.

#### Docker Security Regression Harness
```python
def test_sandbox_network_isolation_guarantee(docker_runner, fixture_patch):
    """Hermetic boundary assertion: Container must have zero outbound network access."""
    malicious_probe = (
        "python -c 'import urllib.request; "
        "urllib.request.urlopen(\"http://1.1.1.1\", timeout=2)'"
    )
    result = docker_runner.run(fixture_patch, [malicious_probe])
    
    # Must fail with network unreachable, not success or hang
    assert result.exit_code != 0
    assert "Network is unreachable" in (result.stderr + result.stdout)
    assert docker_runner.get_container_uid() == 10001
    assert docker_runner.is_filesystem_read_only() is True
```

---

### Layer 5 — Mutation Testing (mutmut v3)
Measures how effectively the test suite detects subtle semantic faults deliberately injected into `src/patchproof/`.

```bash
# Run mutation analysis on core security modules
mutmut run --paths-to-mutate src/patchproof/core/anti_cheat.py,src/patchproof/reporting/in_toto.py

# Check results
mutmut results
```

- **Kill Rate Target:** $\ge 85\%$ across the repository.
- **Zero-Tolerance Policy:** Any surviving mutant in `anti_cheat.py`, `in_toto.py`, or `asymmetric.py` is immediately classified as a **P0 Security Vulnerability** that blocks release.

---

### Layer 6 — Fuzz Testing (atheris / boofuzz)
Continuous coverage-guided fuzzing targets running on dedicated nightly CI workers:
1. `parse_patch(diff_bytes)`: Fuzzes unified diff parser against corrupted git diffs.
2. `verify_attestation(envelope_bytes)`: Fuzzes DSSE PAE JSON parser against malformed payloads.
3. `mcp.dispatch_request(json_bytes)`: Fuzzes JSON-RPC MCP server request dispatcher.

---

### Layer 7 — Performance Regression Benchmarking (pytest-benchmark)
Protects the sub-second feedback loop against latency creep. CI fails if median execution time regresses by $> 2\times$ against committed baselines in `tests/perf/baselines/`.

| Benchmark Target | Method | Hard Latency Ceiling |
| :--- | :--- | :---: |
| `verify_slice_warm` | Warm AST cache + pre-parsed graph | $\le 300\text{ ms}$ |
| `verify_slice_cold` | Cold repository AST scan (20k LOC) | $\le 1{,}500\text{ ms}$ |
| `verify_full_cold` | Full test suite execution | $\le 8{,}000\text{ ms}$ |
| `cert_sign_dsse` | Ed25519 PAE envelope generation | $\le 3\text{ ms}$ |
| `cert_verify_dsse`| Ed25519 signature validation | $\le 1\text{ ms}$ |
| `anticheat_ast_scan`| 1,000 LOC test file AST inspection | $\le 50\text{ ms}$ |

---

## 4. Dynamic Assertion Density Interception Architecture (Best-Effort Advisory)

> **Security Note:** In-process runtime telemetry shares the container Python interpreter and OS UID with untrusted test code. It is a **best-effort runtime anomaly detection** signal (downgrade-only) and is **not** cryptographically authenticated or unforgeable proof that Python assertions genuinely executed.

### Python Pytest Interceptor (`patchproof_runtime_guard.py`)
Injected dynamically via `PYTEST_ADDOPTS="-p patchproof.core.runtime_guard"`:
```python
def pytest_assertion_pass(item, lineno, orig, expl):
    """Hook invoked whenever an assertion evaluates to True at runtime."""
    _ASSERTION_COUNTER.record_assertion(item.nodeid)

def pytest_sessionfinish(session, exitstatus):
    """Exports total dynamic assertion density metrics upon test completion."""
    _ASSERTION_COUNTER.dump_metrics("/tmp/assertion_metrics.json")
```

### TypeScript / JavaScript Jest Interceptor (`patchproof_jest_guard.js`)
Injected via Jest `setupFiles`:
```javascript
const originalExpect = global.expect;
let assertionCount = 0;

global.expect = new Proxy(originalExpect, {
  apply(target, thisArg, argumentsList) {
    assertionCount++;
    return Reflect.apply(target, thisArg, argumentsList);
  }
});

process.on('exit', () => {
  require('fs').writeFileSync('/tmp/jest_assertion_metrics.json', JSON.stringify({ assertionCount }));
});
```

---

## 5. Continuous Integration Pipeline Tiers

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ Fast Tier: PR / Push to Any Branch (< 3 Minutes)                            │
│   1. ruff check . && ruff format --check .                                  │
│   2. mypy --strict src/patchproof tests/                                    │
│   3. pytest tests/unit/ tests/property/ -ra -q                              │
│   4. pytest tests/integration/ (FakeSandboxRunner)                          │
│   -> Post green status check to PR                                          │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       │ Merge to main
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ Slow Tier: Merge to Main (< 20 Minutes)                                     │
│   1. pytest tests/e2e/ --docker (Real hermetic containers)                  │
│   2. pytest tests/perf/ --benchmark-compare=tests/perf/baselines/           │
│   3. patchproof verify --git --anti-cheat --slice                           │
│      (Self-Verification Dogfooding: PatchProof verifies its own merge commit)│
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       │ Nightly Cron (00:00 UTC)
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ Nightly Tier: Security & Deep Verification                                  │
│   1. mutmut run (Full mutation testing suite, assert score >= 85%)          │
│   2. atheris fuzzing runs (5 minutes per fuzz target)                       │
│   3. Dependabot & pip-audit dependency CVE check                            │
│   4. CodeQL static analysis scan                                            │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Definition of Done for New Code

Before submitting a PR for any new feature or bug fix:
- [ ] Unit tests written for every new public function and class.
- [ ] Property test added if the function consumes arbitrary text, diffs, or bytes.
- [ ] Zero warnings reported by `ruff check .`.
- [ ] Zero type errors reported by `mypy --strict src/patchproof tests/`.
- [ ] No `# type: ignore` annotations without an explicit architectural comment.
- [ ] No `@pytest.mark.skip` decorators committed.
- [ ] Regression test reproducing the bug included for any bug fix.
- [ ] All tests pass: `pytest -q` reports 0 failures and 0 errors.
