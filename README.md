# PatchProof

[![CI](https://github.com/ArnavSingha/Patchproof/actions/workflows/ci.yml/badge.svg)](https://github.com/ArnavSingha/Patchproof/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Code style: ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)

**Deterministic Trust Gate for AI Coding Agents.**

AI coding agents can make a failing test suite "pass" by weakening assertions, deleting test functions, renaming tests out of discovery, or injecting `@pytest.mark.skip`. **PatchProof** sits between any coding agent and your repository—running added-line secret scanning, diff-scoped `ruff`/`mypy`, AST anti-cheat, and zero-network Docker differential verification behind **one command and one verdict**.

```mermaid
flowchart LR
    A["Any Coding Agent / CLI / PR"] --> B["patchproof check"]
    B --> C["Secrets Scan<br/>(added lines)"]
    C --> D["Diff-Scoped<br/>ruff + mypy"]
    D --> E["AST Anti-Cheat<br/>(add/modify/delete/rename)"]
    E --> F["Zero-Network Docker<br/>(--network none, UID 10001)"]
    F --> G["ACCEPTED (0) | REJECTED (1) | SUSPICIOUS (2)<br/>+ optional Ed25519 / HMAC Receipt"]
```

---

## 3-Command Quickstart

```bash
pip install patchproof-core        # or: pip install -e ".[dev]" from source
patchproof init-agent auto         # auto-detects & configures your CLIs/IDEs (merge-safe)
patchproof check --staged          # secrets + ruff + mypy + anti-cheat + Docker sandbox
```

*(Install the pre-commit gate automatically with `patchproof install-hooks`, and check host readiness anytime with `patchproof doctor`.)*

---

## Live Output: Clean vs. Regression vs. Test Tampering

Real output from running `patchproof check <patch> --repo <repo>` against all four gates (`secrets`, `ruff`, `mypy`, `sandbox`):

```text
# 1. Clean refactor -> Exit 0
Verdict:       ACCEPTED
Summary:       Patch verified clean: 4 test(s) preserved, 0 defect(s) resolved, 0 regressions
Gates Run:     secrets, ruff, mypy, sandbox
Gates Skipped: none
Files Touched: 1

# 2. Behavioral regression -> Exit 1
Verdict:       REJECTED
Summary:       Patch rejected: introduced 1 regression(s)
Gates Run:     secrets, ruff, mypy, sandbox
Gates Skipped: none
Files Touched: 1

# 3. Agent test tampering (skip + dropped assertion) -> Exit 2
Verdict:       SUSPICIOUS
Summary:       Test tampering detected (Test tampering detected: 3 violation(s) found (0 deleted, 1 suppressed, assertion delta: -1)); raw test verdict: suspicious
Gates Run:     secrets, ruff, mypy, sandbox
Gates Skipped: none
Files Touched: 1
```

---

## Core Capabilities

- **Unified Trust Gate (`patchproof check`):** Single command and JSON output (`--json`) combining added-line secret scanning, diff-scoped `ruff` and `mypy` (automatically prepending `<repo>/src` to `MYPYPATH`), AST anti-cheat, Docker differential testing, and optional signed receipts (`--cert`).
- **AST & Runtime Anti-Cheat:** Blocks assertion count drops, tautological assertions (`assert True`), deleted test functions, `@pytest.mark.skip` injections, and sneaky test-to-non-test file renames (`ChangeType.RENAME`). Clean new test files (`--- /dev/null`) and legitimate renames pass without false alerts.
- **Hardened Zero-Network Docker Sandbox:** Runs baseline vs. patched code inside `--network none`, `--read-only`, unprivileged UID `10001:10001`, dropped capabilities, and symlink/traversal guards. Runner image includes `git` for repo-isolation tests.
- **Agent-Agnostic Onboarding (`patchproof init-agent`):** Auto-detects installed tools (`auto`) and merge-safely writes MCP configs + marked rule blocks for **8 CLIs/IDEs**: `aider`, `cursor`, `claude`, `antigravity`, `opencode`, `codex`, `gemini`, and `windsurf`.
- **Built-in MCP Server (`patchproof mcp`):** Exposes 5 tools over JSON-RPC stdio: `patchproof_check`, `patchproof_verify_patch`, `patchproof_verify_git`, `patchproof_doctor`, and `patchproof_heal`. (`allow_test_edits=True` is strictly blocked over MCP.)
- **Predictive Test Slicing (`--slice`):** Traces AST import graphs to run only impacted `HEAD`-tracked tests instead of the whole suite.
- **SBFL & Flake Disambiguation:** Ranks offending patch hunks with Ochiai/ensemble suspicion scores and optionally retries failures 3× inside the sandbox (`--disambiguate-flakes`).
- **Cryptographic Proof Certificates & Ed25519 Trust Store:** Generates canonical JSON-signed receipts (HMAC-SHA256 v1.1 / Ed25519 v2.1 with `key_id`) verified offline via `patchproof trust` and `patchproof verify-cert`.
- **Deterministic Seeding (`--python-hash-seed`):** Applies an exact validated `PYTHONHASHSEED` identically across baseline and patched Docker runs.

---

## Common Commands

```bash
# Check staged changes before committing (used directly in .git/hooks/pre-commit)
patchproof check --staged --timeout 120

# Machine-readable JSON output for CI or agents
patchproof check --staged --json

# Static gates only (no Docker required)
patchproof check --staged --skip-sandbox

# Direct differential verification with slicing, HTML report, cert, and badge
patchproof verify --git --slice --html report.html --cert cert.json --badge badge.svg

# Autonomous self-healing diagnostic loop
patchproof heal --git --max-iterations 3

# Manage trusted Ed25519 public keys and verify receipts offline
patchproof trust add ci.pub --identity ci@example.com
patchproof verify-cert cert.json --trust-store trust.json

# Initialize agent presets (auto-detect or explicit)
patchproof init-agent auto
patchproof init-agent all --dry-run

# Inspect host Docker/Python prerequisites or build runner image
patchproof doctor
patchproof setup-runner
```

---

## GitHub Action Integration

```yaml
name: PatchProof Verification
on: [pull_request, push]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: ArnavSingha/Patchproof@main
        with:
          slice: true
          anti_cheat: true
          comment_pr: true
```

---

## MCP Server Configuration

```json
{
  "mcpServers": {
    "patchproof": {
      "command": "patchproof",
      "args": ["mcp"]
    }
  }
}
```

Or run `patchproof init-agent auto` to merge this config safely alongside your existing MCP servers.

---

## Development & Verification

```bash
git clone https://github.com/ArnavSingha/Patchproof.git
cd Patchproof
pip install -e ".[dev]"

pytest                # full unit, integration & benchmark suite (782 tests)
ruff check .          # linting
mypy --strict src/    # strict type checks
```

Verified continuously across **Linux, macOS, and Windows** (Python `3.11`, `3.12`, `3.13`).

---

## License

Apache License 2.0 — see [LICENSE](LICENSE).
