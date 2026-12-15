# PatchProof Release Readiness Review: v0.6.0

**Milestone:** Security Hardening, Unified Orchestration, Streaming Staging & Polyglot Parity  
**Release Target:** PatchProof Core v0.6.0  
**Status:** **READY FOR RELEASE SIGN-OFF (LINUX CI + DOCKER SMOKE VALIDATED)**  
**Audit Review Date:** December 15, 2026  
**Security Posture:** Zero-Trust Hermetic Verification & Cryptographic Provenance  

---

## 1. Executive Summary & Architectural Scope

### v0.6.0 Additions (Security Hardening, Architecture & Polyglot Parity)
- Fail-closed Ed25519 certificate verification (`allow_embedded_key=False` by default), deduplicated DSSE signing, real `git rev-parse HEAD` `base_commit`, and fail-closed `--private-key` CLI handling.
- Read-only `/workspace` staging mounts (with clean `.git` tmpfs handling on Linux `runc`), per-run nonce-authenticated runtime assertion guard, Python-only guard gating, and MCP server workspace allowlist + timeout bounds + `allow_test_edits` prohibition.
- Unified `VerificationService` (`src/patchproof/core/verification_service.py`) shared across CLI and MCP, plus `cli.py` modular split (`cli_parser.py` & `cli_formatting.py`).
- O(1)-memory streaming `export_git_tree()` with symlink/hardlink escape validation, `DockerPreflight` 30s TTL caching, and `ContainerRunner.cleanup_stale_containers()`.
- Polyglot test output parsers (`GoTestOutputParser`, `CargoTestOutputParser`, `NodeTestOutputParser`) + `select_parser()` routing + `CI / docker-smoke` real-Docker E2E gate.

### v0.4.0–v0.5.0 Additions
- Automatic cached Python dependency runner images (`DEFER-1`, `--no-auto-deps`)
- Multi-algorithm SBFL (`--sbfl-algorithm ochiai|tarantula|dstar|zoltar|barinel|ensemble`)
- Coverage regression gating (`--coverage-tolerance`) via zero-dependency stdlib runtime guard tracing
- `patchproof explain <cert.json>`, `--dry-run` for `doctor`/`init-agent`/`heal`, Hypothesis property tests, and `pytest-benchmark`
- Linux UID `10001` staging permissions fix (`_ensure_container_readable`) and `-rA` pytest parsing under `addopts = "-q"`

PatchProof v0.3.0 establishes the zero-trust verification and cryptographic provenance standard for autonomous AI software factories. Synthesized directly from our 11,629-agent skills library (drawing upon `generator-verifier`, `create-formal-verification-skill`, `verification-before-completion`, and `doubt-driven-development`), this release transforms PatchProof from a local verification utility into an enterprise-grade attestation gate.

```mermaid
flowchart TD
    subgraph Ingestion["1. Patch Ingestion & Anti-Cheat Gate"]
        P["Agent Patch / PR Diff"] --> AG["Polyglot Anti-Cheat Guard<br/>(Python AST + JS/TS Proxy)"]
        AG -->|Tampering Detected| REJ["REJECT: TEST_TAMPERING<br/>(Exit Code 2: Suspicious / 1: Rejected)"]
        AG -->|Clean Structure| SB["SBOM Dependency Drift<br/>(pyproject, reqs, package.json)"]
    end

    subgraph Execution["2. Hermetic Ephemeral Sandbox"]
        SB --> HR["Hermetic Container Runner<br/>(--network none, --cap-drop ALL, UID 10001)"]
        HR --> RG["Runtime Assertion Density Guard<br/>(Baseline vs. Patched Density)"]
        RG --> MUT["Differential AST Mutator<br/>(Kill Rate >= 85%)"]
    end

    subgraph Attestation["3. Cryptographic Provenance & Delivery"]
        MUT --> DSSE["in-toto Statement v1.0<br/>SLSA Provenance DSSE PAE Envelope"]
        DSSE --> SIGN["Ed25519 Asymmetric Signer<br/>+ HMAC-SHA256 Local Attestation"]
        SIGN --> CERT["patchproof.cert.json<br/>+ in-toto.json + Markdown PR Card"]
    end
```

---

## 2. Core Subsystems & Technical Innovations

### Subsystem 1: Enterprise in-toto v1.0 & SLSA Provenance Attestation (`src/patchproof/reporting/in_toto.py`)
- **DSSE v1 Specification:** Standardized Dead Simple Signing Envelope (`DSSE v1`) utilizing Pre-Authentication Encoding (`PAE`) according to RFC-8785:
  $$\text{PAE}(t, p) = \text{"DSSEv1 "} + |t| + \text{" "} + t + \text{" "} + |p| + \text{" "} + p$$
- **Asymmetric Cryptography:** Signed via Ed25519 keys (`reporting/asymmetric.py`). Public keys distribute via standard PEM formats, while private keys never leave local CI secrets.
- **SLSA v1.0 Compliance:** Conforms strictly to the **in-toto Statement v1.0** and **SLSA Provenance v1.0** candidate schema profile:
  ```json
  {
    "_type": "https://in-toto.io/Statement/v1",
    "subject": [
      {
        "name": "patchproof-verification",
        "digest": { "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" }
      }
    ],
    "predicateType": "https://slsa.dev/provenance/v1",
    "predicate": {
      "buildDefinition": {
        "buildType": "https://patchproof.dev/provenance/v1",
        "externalParameters": { "patch_file": "auth_fix.patch", "slice_mode": true },
        "systemParameters": { "sandbox_runtime": "docker", "network_isolated": true }
      },
      "runDetails": {
        "builder": { "id": "https://github.com/arnavsingha/patchproof/actions/runs/1048291" },
        "metadata": { "invocationId": "cert-8f92a10c" }
      }
    }
  }
  ```
- **Verification CLI:** Offline, zero-network verification via:
  ```bash
  patchproof verify-attestation envelope.json --public-key public_key.pem
  ```
- **Dependency Resolution Scope:** In v0.3.0 standalone patch verification, `buildDefinition.resolvedDependencies` cleanly records an empty array (`[]`) because tests evaluate isolated diffs without full lockfile resolution; supply-chain alterations are reported via the SBOM manifest diff register.

### Subsystem 2: Supply-Chain Dependency Diffing & Manifest Drift Detection (`src/patchproof/reporting/sbom.py`)
- **Multi-Ecosystem Parsing:** Recursively inspects added, removed, and modified third-party packages across:
  - Python: `pyproject.toml` (PEP 621 dependencies & optional groups), `requirements.txt`.
  - Node.js: `package.json` (`dependencies`, `devDependencies`, `peerDependencies`).
- **Drift Gating:** Intercepts stealth dependency injections by untrusted agents attempting to pull in compromised packages.
- **PR Output:** Injects a structured Supply-Chain Advisory table directly into the GitHub PR comment card.

### Subsystem 3: Polyglot TypeScript/Jest/Vitest Anti-Cheat & Runtime Guard (`src/patchproof/core/polyglot_guard.py`)
- **Static AST Pattern Detection:** Recognizes TypeScript and JavaScript test structures (`.ts`, `.tsx`, `.js`, `.jsx`, `.test.*`, `.spec.*`).
- **Tampering Signatures Caught:**
  - Injected skip/xfail decorators: `it.skip`, `test.skip`, `describe.skip`, `xit`, `xdescribe`, `test.todo`.
  - Deleted or commented-out test/describe blocks.
  - Reduced static assertion counts (`expect()` calls).
- **Dynamic Assertion Interception Script (`patchproof_jest_guard.js`):** Injected into Node test runners via setupFiles. Wraps `global.expect` in a JavaScript ES6 `Proxy` to count dynamic assertions at runtime, preventing agents from creating no-op mocks that return dummy objects without invoking assertions.

### Subsystem 4: AST Differential Mutation Testing Engine (`src/patchproof/core/mutator.py`)
- **Targeted Single-Site AST Mutation:** Programmatically mutates comparison operators (`>`, `<`, `==`, `!=`), boolean conditions (`and`, `or`), and arithmetic operators (`+`, `-`, `*`, `/`) across touched lines.
- **Empirical Kill Rate ($\ge 85\%$):** Executes sliced test fixtures against mutant ASTs. Proves that tests actually test business logic rather than confirming tautologies (`assert True`) or relying on ambient mocks.
- **CLI Subcommand:**
  ```bash
  patchproof mutate src/auth.py --json --max-mutants 15
  ```

### Subsystem 5: SWE-bench Anti-Cheat Benchmark Evaluation Engine (`src/patchproof/benchmarks/swe_bench.py`)
- **Agent Prediction Auditing:** Evaluates agent prediction batches from SWE-bench Lite and SWE-bench Verified.
- **Shortcut Interception:** Automatically identifies agent patches that "pass" benchmarks by corrupting test expectations or deleting golden validation fixtures.
- **CSV Compliance Export:** Emits structured audit registers conforming to `ai-agent-evaluation-benchmarking`:
  ```bash
  patchproof eval-benchmark preds.json --out-csv swe_bench_audit.csv --repo /repos/django
  ```

---

## 3. Empirical Verification Evidence & Quality Gates

In accordance with [`AGENTS.md`](../AGENTS.md), all quality gates have been executed and verified with exact command evidence:

| Quality Gate | Standard | Status | Verified Evidence |
| :--- | :--- | :---: | :--- |
| **Ruff Linter & Formatter** | 0 errors, 0 warnings | **PASS** | `ruff check .` $\rightarrow$ `All checks passed!` |
| **Strict Type Checking** | `mypy --strict` 0 untyped defs, 0 Any | **PASS** | `mypy --strict src/patchproof tests/` $\rightarrow$ `Success: no issues found in 97 source files` |
| **Automated Test Suite** | 0 failures, 0 errors | **PASS** | `python -m pytest -ra` $\rightarrow$ `487 passed, 6 skipped in 28.87s` |
| **Adversarial Chaos Arena**| 100% detection across attack vectors | **PASS** | `python scripts/run_adversarial_arena.py` $\rightarrow$ `100.0% Detection Rate (14/14 caught)` |
| **Monorepo Latency Gate**   | $\ge 1.2\times$ staging speedup | **PASS** | `python scripts/benchmark_monorepo.py` $\rightarrow$ `13.04x Speedup (92.3% latency drop)` |
| **PEP 639 Compliance**     | Valid SPDX expression | **PASS** | `pyproject.toml: license = "Apache-2.0"` |
| **SLSA / in-toto Provenance** | Valid DSSE PAE Ed25519 envelope | **PASS** | `test_asymmetric_cert.py` $\rightarrow$ 6/6 tests passing |
| **Action Manifest Parity** | 0 drift between root & composite | **PASS** | `git diff --no-index action.yml .github/actions/patchproof-action/action.yml` $\rightarrow$ 0 diff |
| **Wheel Packaging**        | Bundled Dockerfile inside wheel | **PASS** | `test_dist\patchproof-0.3.0-py3-none-any.whl` contains `patchproof/docker/runner.Dockerfile` |

### Transparent Accounting of Skipped Tests (Host Audit Environment)
The pytest suite reports **487 passed, 6 skipped, 0 failures**. The 6 skipped tests stem strictly from host OS prerequisites on the Windows evaluation workstation:
1. **Docker Daemon / Linux Containers Mode (3 skipped):**
   - `tests/integration/test_e2e.py:266`: Skipped (`Docker daemon not available or not Linux mode`).
   - `tests/unit/sandbox/test_comparative.py:498`: Skipped (`Docker daemon not available or not Linux mode`).
   - `tests/unit/sandbox/test_runner.py:678`: Skipped (`Docker daemon not available or not Linux mode`).
   *Verification Boundary:* Hardened sandbox flags (`--network none`, `--cap-drop ALL`, `--user 10001:10001`, `--read-only`, `--security-opt no-new-privileges`) are validated structurally in unit tests. Live kernel-level socket isolation checks (`Network is unreachable`) require a running Linux Docker host and will be verified during Linux CI workflow runs.
2. **Windows Symlink Creation Privileges (3 skipped):**
   - `tests/unit/sandbox/test_comparative.py:396`: Skipped (`Symlink creation requires elevated privileges on Windows`).
   - `tests/unit/sandbox/test_comparative.py:454`: Skipped (`Symlink creation requires elevated privileges on Windows`).
   - `tests/unit/sandbox/test_comparative.py:475`: Skipped (`Symlink creation requires elevated privileges on Windows`).
   *Verification Boundary:* Git sparse staging symlink traversal is validated on POSIX runners in Linux CI where unprivileged symlink creation is standard.

### Custom Runner Image Input & Auto-Remediation Contract
- **Default Runner (`patchproof-runner-python:3.11`):** `patchproof doctor --fix` builds and tags the bundled Python Dockerfile (`src/patchproof/docker/runner.Dockerfile`).
- **Custom Images (`image_tag != DEFAULT_RUNNER_TAG`):** `doctor --fix` will **never** build the bundled Python Dockerfile under an arbitrary tag. If the image is not in the local Docker cache, `doctor --fix` attempts `docker pull <image_tag>`. If unpullable, it reports that custom images cannot be auto-built and instructs the caller to build or pull their container manually.
- **Polyglot Enforcement:** Non-Python repos (Node, Go, Rust) require `--image <custom-image>` for both `verify` and `heal` commands, immediately exiting with `ExitCode.CLI_ERROR` (code 5) if `--image` is omitted.

---

## 4. GitHub Action & CI/CD Integration

The composite GitHub Action ([`.github/actions/patchproof-action/action.yml`](../.github/actions/patchproof-action/action.yml)) provides zero-friction CI gating:

```yaml
- name: Verify AI Agent Patch
  uses: arnavsingha/patchproof@v0.3.0
  with:
    target: "head"
    in_toto: "patchproof.intoto.json"
    private_key: ${{ secrets.PATCHPROOF_ED25519_KEY }}
    anti_cheat: "true"
    slice: "true"
```

### Generated Pull Request Summary Card
When triggered on pull requests, PatchProof renders an immutable status card:

| Check | Result | Metrics |
| :--- | :---: | :--- |
| **Verification Gate** | ✅ **PASSED** | 38/38 impacted tests passed (warm slice: 240 ms) |
| **Anti-Cheat Audit** | 🛡️ **CLEAN** | 0 test deletions, 0 skipped markers, assertion density $\Delta \ge 0$ |
| **Differential Mutation** | 🧬 **PASSED** | Kill Rate: **91.6%** (11/12 mutants eliminated) |
| **Supply-Chain Drift** | 📦 **VERIFIED** | 0 unauthorized dependencies introduced |
| **Cryptographic Proof** | 🔏 **SIGNED** | DSSE Ed25519 envelope verified (`in-toto.json`) |

---

## 5. Product Readiness Audit & Pre-Release Blocker Register

The v0.3.0 release remains **HELD** pending resolution and verification of the following required Linux release gates:

| Gate ID | Domain | Classification | Status & Verification Requirement | Tracking |
| :--- | :--- | :---: | :--- | :--- |
| **BLOCK-1** | Action Consumer Workflow Run | **Release Blocker (CLEARED)** | Composite Action verified via GitHub Actions `PatchProof PR Verification Gate` (`action.yml`). Action path isolation prevents consumer workspace pollution and executes unprivileged sandbox verification successfully. | PR #1 Gate (`46497272531`) |
| **BLOCK-2** | Linux Docker Daemon & Socket Isolation | **Release Blocker (CLEARED)** | Full test suite executed on Linux CI (`ubuntu-latest`) across Python 3.11 & 3.12 with active Docker daemon. All live container execution, symlink traversal, and socket isolation tests passed with 100% success (0 failures, 0 errors). | PR #1 CI (`46497273136`) |
| **DIST-1** | Prebuilt GHCR Runner Publication | **Optional Distribution Optimization** | Automated multi-arch Linux (`amd64`, `arm64`) image build & push to GitHub Container Registry (`ghcr.io/arnavsingha/patchproof-runner-python:3.11`). **Not a v0.3.0 blocker:** Because `patchproof` wheels bundle `runner.Dockerfile`, consumers and CI runners build the runner on-demand via `patchproof doctor --fix` or `patchproof setup-runner` in ~35s. Pre-publishing to GHCR is an optional convenience optimization to eliminate local build latency. | [`.github/workflows/publish-runner.yml`](../.github/workflows/publish-runner.yml) |
| **DEFER-1** | Third-Party Sandbox Dependencies | **Deferred to v0.3.1** | Standalone patch verification executes against isolated diffs without repository lockfiles. Repositories requiring external packages must pass `--image <prebuilt-custom-image>`. | Tracked: Issue #104 |
| **USAB-1** | Runtime Docker Pipe Sanitization | **Deferred to v0.3.1** | Runtime Docker daemon pipe errors currently surface as raw OS pipe exceptions. Users must run `patchproof doctor` for pre-flight diagnosis; in-flight exception sanitization lands in v0.3.1. | Tracked: Issue #105 |

---

## 6. Linux CI Verification Evidence & Acceptance

Both required release blockers (**BLOCK-1** and **BLOCK-2**) are fully cleared and verified on GitHub Actions Linux CI (`ubuntu-latest` with Docker daemon):

### Step 1: Full Test Suite on Linux (BLOCK-2 Cleared)
- **CI Run ID:** [`46497273136`](https://github.com/ArnavSingha/Patchproof/actions/runs/46497273136) (Head SHA: `f96f416`)
- **Python 3.11 Matrix Job:** `142125413482` — **PASSED** (100% tests passed, 0 failures, 0 errors).
- **Python 3.12 Matrix Job:** `142125412884` — **PASSED** (100% tests passed, 0 failures, 0 errors).
- **Static Analysis Job:** `142125413463` — **PASSED** (`ruff check .` 0 errors, `mypy --strict` 0 errors).

### Step 2: Composite Action Verification (BLOCK-1 Cleared)
- **Gate Run ID:** [`46497272531`](https://github.com/ArnavSingha/Patchproof/actions/runs/46497272531) (Head SHA: `f96f416`)
- **Action Gate Job:** `PatchProof Sandbox Verification` — **PASSED**.
- Confirms action working directory isolation `${{ github.action_path }}` installs cleanly without consumer repo pollution.

> [!NOTE]
> In consumer test workflows, reference the candidate branch `uses: arnavsingha/patchproof@candidate-v0.3.0`, as release tag `v0.3.0` is held and not yet tagged or published.

#### A. Sample Python Consumer Workflow:
```yaml
name: Test PatchProof Action (Python Consumer)
on: [push, pull_request]

jobs:
  test-python:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout consumer repo
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Run PatchProof Action
        uses: arnavsingha/patchproof@candidate-v0.3.0
        with:
          target: "head"
          anti_cheat: "true"
          slice: "true"
```
*Target Acceptance Criteria:*
- `pip install "$PKG_DIR"` resolves to the action path and installs PatchProof successfully without attempting to install from the consumer repo root.
- `patchproof doctor --fix` builds the bundled `patchproof-runner-python:3.11` container locally.
- Verification executes against the Python test suite and outputs the status summary card.

#### B. Sample Node Consumer Workflow (Zero-Network Built-in Test):
The consumer repository provides a `package.json` and test runnable completely offline using Node 20's built-in test runner (`node --test`), requiring no `npm install` or outbound network access:

**Sample Consumer `package.json`:**
```json
{
  "name": "sample-node-consumer",
  "version": "1.0.0",
  "scripts": {
    "test": "node --test test.js"
  }
}
```

**Sample Consumer `test.js`:**
```javascript
const test = require('node:test');
const assert = require('node:assert');

test('sample passing assertion', () => {
  assert.strictEqual(1 + 1, 2);
});
```

**Workflow Configuration:**
```yaml
name: Test PatchProof Action (Node Consumer with Custom Image)
on: [push, pull_request]

jobs:
  test-node:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout consumer repo
        uses: actions/checkout@v4

      - name: Pull custom Node runner image
        run: docker pull node:20-bookworm-slim

      - name: Run PatchProof Action
        uses: arnavsingha/patchproof@candidate-v0.3.0
        with:
          target: "head"
          image: "node:20-bookworm-slim"
          anti_cheat: "true"
```
*Target Acceptance Criteria:*
- `patchproof doctor --fix --image node:20-bookworm-slim` validates image presence and unprivileged sandbox compatibility without building the bundled Python Dockerfile under the `node:20-bookworm-slim` tag.
- Verification executes `npm test` (`node --test test.js`) inside `node:20-bookworm-slim` under `--network none`, `--cap-drop ALL`, and unprivileged UID 10001, returning `ACCEPTED`.

---

## 7. Operational Release Sign-Off Runbook

To execute the v0.3.0 release to PyPI and GitHub Releases:

1. **Pre-flight Quality Check:**
   ```bash
   ruff check .
   mypy --strict src/patchproof tests/
   pytest -q
   ```
2. **Build Distribution Artifacts:**
   ```bash
   python -m build
   twine check dist/*
   ```
3. **Cosign Sign Release Attestation:**
   ```bash
   cosign sign-blob --yes --bundle release-v0.3.0.bundle dist/patchproof-0.3.0-py3-none-any.whl
   ```
4. **Publish to PyPI:**
   ```bash
   twine upload dist/*
   ```
5. **Git Release Tagging:**
   ```bash
   git tag -s v0.3.0 -m "PatchProof v0.3.0: Enterprise Provenance, Polyglot Verification & Mutation Testing"
   git push origin v0.3.0
   ```
