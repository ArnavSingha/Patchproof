# PatchProof — Features Specification
**Version:** 1.0  
**Date:** 2026-11-29  
**Status:** Canonical Engineering Reference  

---

## Index
1. [Multi-Algorithm SBFL Ensemble](#1-multi-algorithm-sbfl-ensemble)
2. [Call-Graph Slicing](#2-call-graph-slicing)
3. [Type-Drift Detection](#3-type-drift-detection)
4. [Security Static Analysis Gate](#4-security-static-analysis-gate)
5. [Coverage Regression Gate](#5-coverage-regression-gate)
6. [Policy Engine](#6-policy-engine)
7. [Analytics Dashboard](#7-analytics-dashboard)
8. [LLM-Powered Heal Hints](#8-llm-powered-heal-hints)
9. [Flakiness Analytics & Quarantine](#9-flakiness-analytics--quarantine)
10. [JS/TypeScript Language Support](#10-jstypescript-language-support)
11. [Go Language Support](#11-go-language-support)
12. [VS Code Extension](#12-vs-code-extension)
13. [GitHub App](#13-github-app)
14. [Policy-Driven CI Gating](#14-policy-driven-ci-gating)
15. [Cert Sharing & Diff](#15-cert-sharing--diff)
16. [Enterprise Auth & RBAC](#16-enterprise-auth--rbac)
17. [Cloud-Hosted Verification (SaaS)](#17-cloud-hosted-verification-saas)
18. [Monorepo / Multi-Service Support](#18-monorepo--multi-service-support)

---

## 1. Multi-Algorithm SBFL Ensemble

### Motivation
Ochiai is the most widely studied Spectrum-Based Fault Localization (SBFL) formula but is not universally the most accurate. Empirical research (GZoltar, FL-Bench) proves that an ensemble of Ochiai, D*, Tarantula, Zoltar, and Barinel outperforms any single algorithm on average across real-world defect datasets. Providing user choice with a smart ensemble default closes the gap between PatchProof's fault localization and academic state-of-the-art.

### Algorithms
| Algorithm | Formula (Suspiciousness of statement $s$) |
| :--- | :--- |
| **Ochiai** | $\frac{\text{failed}(s)}{\sqrt{\text{total\_failed} \times (\text{failed}(s) + \text{passed}(s))}}$ |
| **Tarantula** | $\frac{\text{failed}(s) / \text{total\_failed}}{(\text{failed}(s) / \text{total\_failed}) + (\text{passed}(s) / \text{total\_passed})}$ |
| **D\* ($\delta=2$)** | $\frac{\text{failed}(s)^2}{\text{passed}(s) + (\text{total\_failed} - \text{failed}(s))}$ |
| **Zoltar** | $\frac{\text{failed}(s)}{\text{total\_failed} + \text{total\_passed} \times \frac{\text{failed}(s)}{\text{failed}(s) + \text{passed}(s)}}$ |
| **Barinel** | Probabilistic ranking requiring per-test execution coverage matrix |
| **Ensemble** | Normalise each score to $[0, 1]$ then compute weighted average across active algorithms |

### CLI Contract
```bash
patchproof verify changes.patch \
  --sbfl-algorithm ochiai|tarantula|dstar|zoltar|barinel|ensemble
# default: ensemble (from Phase 2)
```

### Cert Schema Change
```json
{
  "sbfl": {
    "algorithm": "ensemble",
    "components": ["ochiai", "tarantula", "dstar", "zoltar"],
    "hunks": [
      {
        "file": "src/foo.py",
        "lines": [42, 43],
        "suspicion": {
          "ochiai": 0.87,
          "tarantula": 0.72,
          "dstar": 0.91,
          "zoltar": 0.68,
          "ensemble": 0.80
        }
      }
    ]
  }
}
```

### Acceptance Criteria
- All 5 algorithms produce scores $\in [0, 1]$ on 20 published FL benchmark fixtures (Defects4J / QuixBugs style).
- Ensemble reduces false-positive localization rate by $\ge 10\%$ vs. Ochiai-only on the benchmark suite.
- `--sbfl-algorithm invalid` returns a clear error message with the full list of valid choices and exits with code 2.
- Cert schema passes JSON Schema validation with the new `sbfl` block.
- Existing certs (without `sbfl.components`) remain accepted and validated by `verify-cert` without errors.

---

## 2. Call-Graph Slicing

### Motivation
The legacy `--slice` mode traces static `import` statements to identify impacted tests. This misses dependencies when functions within the same module call one another (`function_a` calls `function_b` without an explicit import) or dynamic method dispatch occurs. Call-graph slicing catches these "hidden" execution dependencies.

### Design
1. After parsing the patch diff, extract all modified, added, or deleted function and method names.
2. Build or load a whole-repository call graph using `pycg` or a custom `ast.NodeVisitor`.
3. For each changed function, traverse transitive callers backward up to depth $N$ (default: 5).
4. Any test files containing functions that call (directly or transitively) any changed function are added to the impacted test set.
5. Persistent disk cache stored at `~/.patchproof/cache/callgraph/<repo_hash>.pkl`.

### CLI Contract
```bash
patchproof verify changes.patch --slice --call-depth 5
# 0 = import-only (legacy mode); default: 5
```

### Performance Budget & Acceptance Criteria
- Call-graph construction must complete in $\le 100\text{ ms}$ on a 50k-LOC repository (cached after first run).
- Cache key: SHA256 hash of all `.py` file contents in the repository.
- Cache is strictly invalidated whenever any `.py` file content hash changes.
- Integration test: A patch to `helper.py::add()` slices in `test_math.py` even though `test_math.py` does not import `helper` directly.
- `--call-depth 0` produces the exact same sliced test set as the legacy import-only slicer.
- No false negatives: $\text{Impacted Tests}_{\text{call-graph}} \supseteq \text{Impacted Tests}_{\text{import-only}}$.

---

## 3. Type-Drift Detection

### Motivation
Type errors introduced by an AI patch are often caught later (at runtime) than necessary. Running `mypy` programmatically as part of `patchproof verify` catches typing errors before the Docker sandbox even starts, saving container startup time and providing instantaneous, pinpoint diagnostics.

### Design
After staging the patch in the ephemeral workspace, invoke Mypy's programmatic API:
```python
from mypy import api
result, error_text, return_code = api.run(["--strict", staged_path])
```
Parse the output into structured `TypeDriftFinding` objects: `file`, `line`, `code`, `message`. Surface them in the certificate and HTML report. If severity is error and `--type-drift block` is active, skip sandbox execution and issue a failed cert immediately.

### CLI Contract
```bash
patchproof verify changes.patch --type-drift none|warn|block
# default: warn
```

### Cert Schema Change
```json
{
  "type_drift": {
    "mode": "warn",
    "findings": [
      {
        "file": "src/foo.py",
        "line": 42,
        "code": "arg-type",
        "message": "Argument 1 to 'bar' has incompatible type 'str'; expected 'int'"
      }
    ]
  }
}
```

### Acceptance Criteria
- A patch changing a function signature causing caller type mismatches generates a `type_drift.findings` entry.
- `--type-drift block` returns exit code 2 and generates no passing cert file when `mypy` finds errors.
- `--type-drift none` skips `mypy` execution entirely (zero overhead).
- `mypy` is invoked only on files touched by the patch, not the full repository.

---

## 4. Security Static Analysis Gate

### Motivation
Autonomous coding agents can inadvertently (or through prompt injection) introduce `eval()`, hardcoded credentials, SQL injection, or unvalidated command executions. PatchProof acts as the final gate before changes enter repositories.

### Design
- Run `bandit` and `semgrep` (vendored OSS rule sets — zero network access in sandbox) on the diff of the patch.
- Restrict scanning strictly to lines added or modified by the patch to eliminate blocking on pre-existing legacy issues.
- Severity mapping:
  - `bandit HIGH` or `semgrep HIGH` on changed lines $\rightarrow$ **BLOCK** by default.
  - `bandit MEDIUM` or `semgrep MEDIUM` $\rightarrow$ **WARN** by default.
  - `bandit LOW` $\rightarrow$ **INFO** (never blocks).

### CLI Contract
```bash
patchproof verify changes.patch \
  --security-scan none|warn|block \
  --security-rules default|all|path/to/custom.yml
# default: block
```

### Cert Schema Change
```json
{
  "security": {
    "mode": "block",
    "passed": false,
    "findings": [
      {
        "tool": "bandit",
        "file": "src/auth.py",
        "line": 88,
        "rule_id": "B307",
        "severity": "HIGH",
        "message": "Use of insecure eval()",
        "remediation_url": "https://bandit.readthedocs.io/en/latest/plugins/b307_eval.html"
      }
    ]
  }
}
```

### Acceptance Criteria
- A patch adding `eval(input())` causes certificate issuance to fail with `security.passed: false` and exit code 2.
- Only lines added/changed by the patch are evaluated (zero false positives from legacy codebase code).
- `--security-scan none` skips security scanning with zero overhead.
- Semgrep and Bandit rules are vendored locally: zero network calls made during scan.
- HTML report and PR comment card display findings with file, line, rule ID, and remediation link.

---

## 5. Coverage Regression Gate

### Motivation
An AI patch can pass tests while silently deleting branches that were previously covered or introducing untested conditional paths, shrinking the repository's safety net.

### Design
1. Before applying patch: measure branch coverage on affected modules using `coverage.py`. Store as `pre_patch_coverage`.
2. Apply patch and execute test suite.
3. Re-measure branch coverage: `post_patch_coverage`.
4. If $\text{pre} - \text{post} > \text{tolerance}$, block certificate issuance.
5. Coverage is measured strictly on touched modules to minimize runtime overhead.

### CLI Contract
```bash
patchproof verify changes.patch \
  --coverage-tolerance 2.0 \
  --coverage-gate none|warn|block
# tolerance in percentage points (default: 2.0); gate default: block
```

### Cert Schema Change
```json
{
  "coverage": {
    "gate": "block",
    "tolerance_pct": 2.0,
    "passed": true,
    "modules": [
      {
        "file": "src/foo.py",
        "pre_branch_pct": 88.5,
        "post_branch_pct": 91.2,
        "delta_pct": 2.7
      }
    ],
    "total_delta_pct": 1.4
  }
}
```

### Acceptance Criteria
- A patch deleting a covered `if` branch causes `coverage.passed: false` and blocks cert issuance.
- A patch adding new covered branches increases `delta_pct` and passes.
- `--coverage-tolerance 0.0` blocks on any coverage drop (strict mode).
- Coverage gate results are included in GitHub PR comment cards and the HTML report.

---

## 6. Policy Engine

### Motivation
Different teams and release tracks enforce different quality standards. A startup might prefer `warn` on type drift, whereas a regulated enterprise requires `block`. The policy engine encodes team standards into version-controlled YAML instead of scattered command-line flags.

### Policy File Format (`.patchproof/policy.yml`)
```yaml
version: "1"
rules:
  - id: no-new-high-security-findings
    description: Block any HIGH-severity security issue introduced by the patch
    check: "security.findings[?severity=='HIGH'] | length(@) == `0`"
    action: block

  - id: coverage-must-not-drop
    description: Branch coverage must not drop more than 2%
    check: "coverage.total_delta_pct >= `-2.0`"
    action: block

  - id: type-drift-is-warning
    description: Warn if type errors are detected by mypy
    check: "type_drift.findings | length(@) == `0`"
    action: warn

  - id: sbfl-score-alert
    description: Warn if any hunk has an ensemble suspicion score above 0.8
    check: "sbfl.hunks[?suspicion.ensemble > `0.8`] | length(@) == `0`"
    action: warn

  - id: require-cert-on-main
    description: Block merges to main or release branches without a valid cert
    check: "cert.issued == `true`"
    branches: ["main", "release/*"]
    action: block
```
The `check` field is a declarative [JMESPath](https://jmespath.org/) expression evaluated directly against the generated certificate JSON.

### CLI Contract
```bash
patchproof policy validate                     # lint policy file against JSON Schema
patchproof policy explain                      # human-readable summary of active rules
patchproof verify --policy .patchproof/policy.yml changes.patch
patchproof verify --no-policy changes.patch    # bypass policy (recorded in audit log)
```

### Acceptance Criteria
- Policy file is validated against JSON Schema before evaluation.
- JMESPath syntax errors are reported with line number and offending expression.
- `patchproof policy explain` renders each rule as an unambiguous plain-English sentence.
- Policy bypass (`--no-policy`) is recorded in the certificate's `audit_log` field.
- All 6 built-in rules (security, coverage, type-drift, sbfl, healing, cert-required) evaluate correctly.

---

## 7. Analytics Dashboard

### Motivation
Engineering leaders and AI teams need empirical visibility: How often do AI agent patches pass? Which agent produces the fewest regressions? Which files are frequent fault localization hotspots? A local dashboard provides these insights with zero external telemetry.

### Architecture
- **Command:** `patchproof serve [--port 8787] [--public]`
- **Backend:** FastAPI service (`src/patchproof/server/`).
- **Frontend:** React + Recharts single-page application (pre-bundled as static assets, embedded in Python package).
- **Storage:** Local SQLite database at `~/.patchproof/analytics.db` with WAL mode.
- Verification and healing runs write a summary record automatically (opt-out with `--no-analytics`).

### Dashboard Views
| View | Content & Visualizations |
| :--- | :--- |
| **Overview** | Pass/fail rates (7d, 30d, 90d), total cert counts, mean healing iterations |
| **Timeline** | Interactive calendar heatmap of verify runs; click to drill into run details |
| **Agents** | Comparative bar chart: pass rate per agent (Claude Code, Cursor, Aider, Devin) |
| **Files** | Table of repository files sorted by average SBFL suspicion score over time |
| **Flakiness** | Table of tests sorted by empirical flake rate; one-click quarantine button |
| **Certs** | Searchable, sortable cert inventory with direct download of JSON and HTML reports |
| **Policy** | Active policy rules, historical violation rate per rule, and compliance trends |

### CLI Contract
```bash
patchproof serve                                       # start dashboard on http://localhost:8787
patchproof serve --port 9000                           # custom port
patchproof serve --public                              # bind 0.0.0.0 for team server deployment
patchproof analytics export --range 2026-Q4 --format json # export raw data to JSON
patchproof analytics export --range 2026-Q4 --format csv  # export raw data to CSV
patchproof analytics reset --confirm                   # wipe local database
```

### Acceptance Criteria
- Dashboard loads in $< 500\text{ ms}$ with 10,000 certificate rows in SQLite.
- All views render and operate completely offline (zero external CDN or internet calls).
- CSV/JSON export produces valid, schema-compliant files importable into Excel/Sheets.
- `--no-analytics` flag leaves zero rows recorded in `analytics.db`.

---

## 8. LLM-Powered Heal Hints

### Motivation
Deterministic healing loops without diagnostic context often re-run identical failing inputs. Injecting structured SBFL diagnostics, type drift, and test failure traces into LLM context dramatically reduces the iterations required to achieve a passing certificate.

### Design
Following a failed verification, PatchProof constructs a structured `HealPrompt`:
```python
HealPrompt(
    failing_tests=["test_auth.py::test_login_bad_password"],
    sbfl_hunks=[{"file": "src/auth.py", "lines": [42, 43], "suspicion": 0.87}],
    type_drift=["auth.py:42: Argument 1 has incompatible type 'str'; expected 'int'"],
    security_findings=[],
    coverage_delta=-3.1,
    original_patch=diff_text,
)
```
Dispatches the prompt to configured LLM provider adapters (Claude via `anthropic`, OpenAI via `openai`, or local Ollama via OpenAI-compatible API). Streams the suggested unified diff to stdout. If `--auto-apply` is set, applies the fix and re-executes verification.

### CLI Contract
```bash
patchproof heal --git                                      # fully automatic heal loop
patchproof heal --git --no-llm                             # deterministic loop only
patchproof heal --git --llm-provider claude|openai|ollama
patchproof heal --git --llm-model claude-sonnet-4-6
patchproof heal --git --auto-apply                         # accept suggestions without prompt
patchproof heal --git --max-iterations 5                   # bounded iterations (default: 2)
```

### Provider Adapter Protocol
```python
class LLMProvider(Protocol):
    def complete(self, prompt: HealPrompt) -> Iterator[str]: ...

class ClaudeProvider(LLMProvider): ...   # uses anthropic SDK
class OpenAIProvider(LLMProvider): ...   # uses openai SDK
class OllamaProvider(LLMProvider): ...   # uses requests -> localhost:11434
```

### Cert Schema Change
```json
{
  "healing": {
    "iterations": 2,
    "llm_provider": "claude",
    "llm_model": "claude-sonnet-4-6",
    "outcome": "success"
  }
}
```

### Acceptance Criteria
- Heal loop with Claude reduces median repair iterations by $\ge 40\%$ on benchmark repair fixtures.
- `--no-llm` reproduces exact behavior of deterministic healing loop.
- Provider errors (quota, rate limits, network) are handled gracefully with actionable messages.
- `healing.llm_provider` is recorded in certificate for cryptographic auditability.
- Zero patch content is transmitted to external endpoints if `--no-llm` is set.

---

## 9. Flakiness Analytics & Quarantine

### Motivation
Intermittent, non-deterministic test failures pollute verification signals: an AI patch that is completely correct can fail because an unrelated flaky test fires. Tracking flake rates and auto-quarantining offenders keeps verification gates deterministic.

### Design
Each verify run records per-test execution outcomes to `analytics.db`. After $N$ runs, compute:
$$\text{Flake Rate} = \frac{\text{Intermittent Failures}}{\text{Total Test Invocations}}$$
- **Quarantine Threshold:** Default 5.0% flake rate over $\ge 50$ runs.
- Quarantined tests execute in the container, but failures do not block certificate issuance.
- Quarantined failures are explicitly surfaced in `cert.json` under `flakiness.quarantined_failures`.

### CLI Contract
```bash
patchproof flakes --top 20                # list flakiest tests in repo
patchproof flakes --quarantine            # auto-quarantine tests exceeding threshold
patchproof flakes --threshold 3.0         # custom threshold (percentage)
patchproof flakes --dequarantine test_foo # remove a test from quarantine
patchproof flakes --export flakes.json    # export quarantine registry
```

### Cert Schema Change
```json
{
  "flakiness": {
    "disambiguated": true,
    "retries": 3,
    "quarantined_failures": [
      {
        "test_id": "tests/test_time.py::test_race_condition",
        "flake_rate_pct": 12.5,
        "runs_observed": 80
      }
    ]
  }
}
```

### Acceptance Criteria
- Flakiness register persists reliably across runs in `analytics.db`.
- Tests failing 100% of the time are **never** quarantined (classified as genuine regressions).
- `patchproof flakes --top 20` correctly ranks tests by flake rate and displays total observations.
- Quarantined test failures are visible in cert annotations but do not flip `cert.passed` to false.

---

## 10. JS/TypeScript Language Support

### Motivation
JavaScript and TypeScript represent the largest ecosystem of AI-assisted web development. Providing native, first-class support allows PatchProof to guard web applications and Node.js microservices.

### Language Adapter Interface
```python
class LanguageAdapter(Protocol):
    def get_runner(self) -> SandboxRunner: ...
    def get_ast_walker(self) -> ASTWalker: ...
    def get_anti_cheat_guard(self) -> AntiCheatGuard: ...

class SandboxRunner(Protocol):
    def run(self, patch: Patch, test_command: List[str]) -> RunResult: ...

class ASTWalker(Protocol):
    def get_import_graph(self, files: List[str]) -> ImportGraph: ...
    def get_call_graph(self, files: List[str]) -> CallGraph: ...

class AntiCheatGuard(Protocol):
    def scan(self, ast_delta: ASTDelta) -> List[AntiCheatFinding]: ...
```

### Subsystem Specifications
1. **NodeSandboxRunner:**
   - Base image: `node:22-alpine`.
   - Test runner detection: auto-detects `jest`, `vitest`, or `mocha` from `package.json` (override via `--test-runner`).
   - Coverage collection: parses LCOV output via `--coverage`.
   - Output parsing: Jest JSON reporter (`--json --outputFile=/tmp/jest_results.json`).
2. **BabelASTWalker & TSMorphASTWalker:**
   - JavaScript: `@babel/parser` via bundled Node helper binary (`patchproof-ast-helper`).
   - TypeScript: `ts-morph` for type-aware import and call-graph slicing.
   - Helper binary distributed as a platform wheel.
3. **AntiCheatGuard for JS/TS:**
   - Deletion of `describe()`, `it()`, or `test()` blocks $\rightarrow$ **BLOCK**.
   - Added skip markers (`it.skip`, `test.skip`, `describe.skip`, `xit`, `xdescribe`, `test.todo`) $\rightarrow$ **BLOCK**.
   - Reduction of `expect()` assertion counts in test files $\rightarrow$ **BLOCK**.

### CLI Contract
```bash
patchproof verify changes.patch --lang py|js|ts|go|auto
# default: auto (infers from file extensions in patch)
patchproof verify changes.patch --lang js --test-runner jest|vitest|mocha
```

### Acceptance Criteria
- `js_simple` fixture (5 Jest tests) executes verify with zero false positives.
- Anti-cheat guard intercepts deleted `it()` blocks in `.test.ts` files with exit code 3.
- LCOV coverage from Jest is mapped into `coverage.modules` in the certificate.
- `--lang auto` correctly recognizes `.js`, `.ts`, `.jsx`, `.tsx` extensions in diffs.

---

## 11. Go Language Support

### Architecture
Implements the standardized `LanguageAdapter` interface for Go ecosystems.

### Subsystem Specifications
1. **GoSandboxRunner:**
   - Base image: `golang:1.23-alpine`.
   - Test execution: `go test ./... -json -cover -coverprofile=/tmp/coverage.out`.
   - Output parser: consumes streaming `go test -json` events into standard test results.
   - Coverage: parses `coverprofile` into module branch/statement coverage.
2. **GoASTWalker:**
   - Lightweight compiled Go helper binary using `go/ast` and `golang.org/x/tools/go/callgraph`.
   - Invocation: `patchproof-go-ast <file1> <file2> ...`
   - Returns structured JSON: `{"imports": {...}, "calls": {...}}`.
3. **AntiCheatGuard for Go:**
   - Deleted `func Test*(t *testing.T)` functions $\rightarrow$ **BLOCK**.
   - Injected `t.Skip()` or `t.Skipf()` calls $\rightarrow$ **BLOCK**.
   - Deleted `t.Error()`, `t.Fatal()`, or `assert.*` statements $\rightarrow$ **BLOCK**.

### Acceptance Criteria
- `go_simple` fixture (5 Go tests) executes verification cleanly.
- Go anti-cheat guard intercepts deleted `TestFoo` function with exit code 3.
- `go test -coverprofile` coverage is cleanly parsed into `coverage.modules` in the certificate.

---

## 12. VS Code Extension (`patchproof-vscode`)

### Motivation
Integrating PatchProof into the developer's primary workspace reduces verification friction to zero: verification happens continuously on save without context-switching to a terminal.

### Extension Capabilities
| Feature | Trigger Event | Output & UX Presentation |
| :--- | :--- | :--- |
| **Gutter Annotations** | On save (if `verifyOnSave: true`) | Red/green margin indicators per changed line based on suspicion |
| **Proof Panel** | `Cmd+Shift+P` $\rightarrow$ "PatchProof: Show Proof" | Interactive certificate viewer side panel |
| **Suspicion Heatmap** | Rendered inside Proof Panel | File-level color gradient indicating SBFL suspicion hotspots |
| **One-Click Heal** | Button in Proof Panel | Streams live `patchproof heal` output to VS Code Output panel |
| **Status Bar Item** | Continuous | Displays status of last cert (`PatchProof: Certified 2m ago`) |
| **Problems Panel** | After verification run | Surfaces Type-Drift and Security findings directly as VS Code Problems |

### Extension Settings (`settings.json`)
```json
{
  "patchproof.verifyOnSave": true,
  "patchproof.algorithm": "ensemble",
  "patchproof.showGutterAnnotations": true,
  "patchproof.cliPath": "patchproof",
  "patchproof.policyFile": ".patchproof/policy.yml"
}
```

### Acceptance Criteria
- Extension activates in $< 500\text{ ms}$ on workspaces with 50,000 files.
- Gutter annotations accurately reflect line-level SBFL suspicion scores.
- Healing process logs stream in real time to the Output panel without buffering.
- Multi-platform compatibility across Windows, macOS, and Linux.
- Published to VS Code Marketplace under a verified publisher identity.

---

## 13. GitHub App

### Motivation
While GitHub Actions require manual workflow configuration by repository maintainers, a native GitHub App installs in one click and establishes PatchProof as a mandatory, required Check Run across all PRs.

### Architecture & Lifecycle
```
GitHub Webhook: pull_request.opened / synchronize
  │
  ▼
Worker Queue: clones ephemeral workspace, executes patchproof verify
  │
  ▼
GitHub Check Run API: posts check status (Neutral / Success / Failure)
  │
  ▼
GitHub Pull Request Comment: posts or updates Proof Card Markdown table
```

### Check Run Result Format
```markdown
### 🛡️ PatchProof Verification — PASSED
All 47 impacted tests passed | Cryptographic Cert Issued
- **Test Slicing:** 12/47 tests impacted (Warm slice: 210 ms)
- **Security Scan:** 0 high/medium findings
- **Branch Coverage:** +1.2% delta
- **Top Suspect Hunk:** `src/auth.py:42` (Ensemble score: 0.87)

[View Full Certificate →](https://cert.patchproof.dev/v/abc123) | [Download HTML Report →](https://...)
```

### Acceptance Criteria
- GitHub App installs on a public repository in $< 2\text{ minutes}$.
- Check Run is posted within 60 seconds of PR update for a 500-line patch.
- Check Run blocks merge if cert issuance fails (serves as required status check).
- PR comments are updated idempotently on subsequent pushes rather than duplicated.

---

## 14. Policy-Driven CI Gating

### Design
GitHub Actions, GitHub Apps, and GitLab CI natively honor `.patchproof/policy.yml` in the repository root:
- Rules configured with `action: block` cause the CI build and Check Run to fail immediately.
- Rules configured with `action: warn` produce PR annotations without blocking merges.

### Branch Protection Integration (`require-cert-on-main`)
```yaml
- id: require-cert-on-main
  description: Block merges to main without a valid cert
  check: "cert.issued == `true`"
  branches: ["main", "release/*"]
  action: block
```
When active, GitHub branch protection rules reject pull requests lacking a valid, verified certificate generated from the latest commit SHA.

---

## 15. Cert Sharing & Diff

### Cert Sharing
```bash
patchproof share --cert patchproof.cert.json
# Outputs short-lived URL: https://cert.patchproof.dev/v/abc123#key=9f8a2b...
```
- **Zero-Knowledge Architecture:** The certificate payload is encrypted with an ephemeral symmetric key embedded in the URL fragment (`#key=...`). The hosted server never has access to plaintext code or certs.
- Signature verification (Ed25519/HMAC) executes entirely in client-side WebAssembly/JavaScript.
- Self-hosted option available via `patchproof serve --public`.

### Cert Diff
```bash
patchproof diff-certs cert_before.json cert_after.json
```
Produces a deterministic comparative breakdown:
```text
Coverage Delta:    +1.2%  -> +3.4% (improved)
SBFL Top Suspect:  auth.py:42 (0.87) -> auth.py:38 (0.52) (decreased)
Test Status:       12 failed -> 0 failed
Healing Turns:     3 turns -> 1 turn
Cert Status:       REJECTED -> ISSUED
```

### Acceptance Criteria
- Shared cert URLs render in standard browsers with zero external backend dependencies.
- `diff-certs` produces deterministic output for identical input pairs.
- `diff-certs --output json` emits structured, machine-readable JSON diffs.

---

## 16. Enterprise Auth & RBAC

### Authentication Modes
| Auth Mode | CLI Flag / Setting | Intended Deployment |
| :--- | :--- | :--- |
| `none` | Default | Local developer machines |
| `api-key` | `--api-keys-file keys.json` | Small automated CI teams |
| `oidc` | `--oidc-issuer https://accounts.google.com` | Enterprise Single Sign-On (Okta, Azure AD, Google) |

### Role-Based Access Control (RBAC)
| Role | Permissions |
| :--- | :--- |
| **Viewer** | View certificates, inspect dashboard, export historical metrics |
| **Verifier** | Trigger verify runs, execute healing loops, share certs |
| **Admin** | Full permissions: manage policy, rotate HMAC keys, purge database, manage users |

### Audit Logging & Key Rotation
- All API and verification actions are written to an append-only SQLite WAL table (`audit_log`):
  `timestamp`, `user_id`, `action`, `resource`, `result`, `ip_address`.
- Export audit logs: `patchproof audit export --range 2026-Q4 --format jsonl > audit.jsonl`.
- Zero-downtime key rotation:
  ```bash
  patchproof keys rotate --grace-period 24h
  ```
  The prior key remains valid for verification for 24 hours while the new key signs all subsequent certificates.

### Acceptance Criteria
- OIDC authorization flow succeeds with Okta and Google Workspace providers.
- Accounts with `viewer` role attempting verification receive HTTP 403 Forbidden.
- Every mutating command generates an audit log entry with zero lost events.
- Key rotation completes without disrupting active in-flight verification runs.

---

## 17. Cloud-Hosted Verification (SaaS)

### Architecture
Provides a hosted, zero-Docker verification cluster for organizations that cannot run local Docker daemons:
```bash
patchproof verify --remote changes.patch
```
1. Compresses diff and file tree SHA hashes into a signed request payload.
2. Dispatches payload to `https://api.patchproof.dev/v1/verify`.
3. Executes verification inside dedicated Kata microVM containers on Kubernetes (GKE).
4. Streams results via Server-Sent Events (SSE) and returns certificate.
5. Dual Attestation: Certificate signed by both the client's key and PatchProof's HSM-backed Sigstore key.

### Helm Chart (Self-Hosted Enterprise)
```bash
helm repo add patchproof https://charts.patchproof.dev
helm install patchproof patchproof/patchproof-server \
  --set hmac.secretName=patchproof-hmac \
  --set auth.mode=oidc \
  --set auth.oidcIssuer=https://accounts.google.com
```

### SLA & Pricing Matrix
| Tier | Pricing | Verifications / Month | SLA & Guarantees |
| :--- | :--- | :---: | :--- |
| **Free** | $0 | 100 | Best-effort execution |
| **Pro** | $29 / month | 2,000 | 99.9% uptime, latency $< 30\text{ s}$ |
| **Team** | $99 / month | 10,000 | 99.95% uptime, latency $< 20\text{ s}$ |
| **Enterprise** | Custom | Unlimited | 99.99% uptime, latency $< 10\text{ s}$, dedicated HSM |

### Acceptance Criteria
- `--remote` executes end-to-end for a Python patch with zero local Docker installation.
- Server rejects diff payloads exceeding 10 MB with structured HTTP 413 error.
- Certificates issued remotely feature valid dual-attestation signatures.
- Helm chart deploys cleanly on a 3-node GKE or EKS cluster without manual scripting.

---

## 18. Monorepo / Multi-Service Support

### Architecture
```bash
patchproof verify --workspace . --parallelism 4
```
1. Recursively discovers all services by traversing `pyproject.toml`, `package.json`, and `go.mod`.
2. Slices affected services based on touched files in the unified diff.
3. Spawns isolated verification sandboxes in parallel up to `--parallelism N` (default: $\min(\text{affected}, \text{cpus} / 2)$).
4. Emits a unified aggregate certificate covering all affected services.

### Aggregate Certificate Schema
```json
{
  "workspace": true,
  "services": [
    {
      "name": "api",
      "path": "services/api",
      "passed": true,
      "cert": { "issued": true, "in_toto_digest": "..." }
    },
    {
      "name": "worker",
      "path": "services/worker",
      "passed": false,
      "cert": { "issued": false, "reason": "FAILED_TESTS" }
    }
  ],
  "passed": false
}
```

### Acceptance Criteria
- In a monorepo with 5 services where a patch touches 2, exactly 2 sandboxes are spun up.
- Aggregate cert correctly reflects overall status: if any service fails, `passed` is `false`.
- `--parallelism 1` produces identical verification results to parallel execution.
- HTML report renders expandable per-service verification breakdowns.
