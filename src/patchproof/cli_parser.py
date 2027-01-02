"""Argument parser definition for PatchProof CLI."""

from __future__ import annotations

import argparse
import sys
from typing import NoReturn

from patchproof.sandbox.setup_runner import DEFAULT_RUNNER_TAG

_CLI_ERROR_EXIT_CODE = 5


class PatchProofArgumentParser(argparse.ArgumentParser):
    """Custom ArgumentParser exiting with ExitCode.CLI_ERROR on argument errors."""

    def error(self, message: str) -> NoReturn:
        sys.stderr.write(f"patchproof: error: {message}\n")
        sys.exit(_CLI_ERROR_EXIT_CODE)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = PatchProofArgumentParser(
        prog="patchproof",
        description="PatchProof: Deterministic Code Patch Verification Engine",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        help="Subcommand to execute",
    )

    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify a code patch against a test suite in an isolated sandbox",
    )
    verify_parser.add_argument(
        "patch",
        nargs="?",
        default=None,
        help="Path to patch file, or '-' for stdin. Optional if --git or --head is used",
    )
    verify_parser.add_argument(
        "--git",
        action="store_true",
        help="Extract and verify uncommitted working tree changes in target repository",
    )
    verify_parser.add_argument(
        "--head",
        action="store_true",
        help="Extract and verify changes from the latest HEAD commit in target repository",
    )
    verify_parser.add_argument(
        "--repo",
        default=".",
        help="Path to target repository on host (default: current directory)",
    )
    verify_parser.add_argument(
        "--image",
        default=None,
        help="Docker runner image (default: auto-detected from project)",
    )
    verify_parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-run container execution timeout in seconds (default: 15.0)",
    )
    verify_parser.add_argument(
        "--test-command",
        "-c",
        default=None,
        help="Custom test execution command (default: auto-detected from project)",
    )
    verify_parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON report",
    )
    verify_parser.add_argument(
        "--html",
        default=None,
        metavar="PATH",
        help="Write self-contained visual HTML evidence report to specified path",
    )
    verify_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Include full test execution details and individual test comparisons",
    )
    verify_parser.add_argument(
        "--ai-feedback",
        action="store_true",
        help="Display actionable AI self-healing diagnostic prompt on regression",
    )
    verify_parser.add_argument(
        "--slice",
        "--fast",
        dest="slice_tests",
        action="store_true",
        help="Predictively slice test suite to run only impacted tests",
    )
    verify_parser.add_argument(
        "--disambiguate-flakes",
        action="store_true",
        help="Re-run introduced regressions 3x in sandbox to filter out non-deterministic flakes",
    )
    verify_parser.add_argument(
        "--allow-test-edits",
        action="store_true",
        help="Allow test file modifications without triggering anti-cheat alerts",
    )
    verify_parser.add_argument(
        "--cert",
        default=None,
        metavar="PATH",
        help="Write cryptographic Proof-of-Patch certificate to specified path",
    )
    verify_parser.add_argument(
        "--secret-key",
        default=None,
        help="Custom secret key for HMAC certificate signing",
    )
    verify_parser.add_argument(
        "--private-key",
        default=None,
        help="Path to Ed25519 private key PEM file for asymmetric certificate signing",
    )
    verify_parser.add_argument(
        "--signer-identity",
        default=None,
        help="Signer identity string (e.g. CI workflow or actor)",
    )
    verify_parser.add_argument(
        "--in-toto",
        default=None,
        metavar="PATH",
        help="Write signed in-toto v1.0 DSSE attestation envelope to specified path",
    )
    verify_parser.add_argument(
        "--markdown",
        "--summary-file",
        default=None,
        metavar="PATH",
        help="Write GitHub-Flavored Markdown summary proof card to specified path",
    )
    verify_parser.add_argument(
        "--badge",
        default=None,
        metavar="PATH",
        help="Write standalone SVG verification badge to specified path",
    )
    verify_parser.add_argument(
        "--no-auto-deps",
        action="store_true",
        help="Disable automatic cached dependency image resolution for Python repositories",
    )
    verify_parser.add_argument(
        "--memory-limit-mb",
        type=int,
        default=1024,
        metavar="MB",
        help="Container memory limit in MB (128-4096, default: 1024)",
    )
    verify_parser.add_argument(
        "--sbfl-algorithm",
        choices=["ochiai", "tarantula", "dstar", "zoltar", "barinel", "ensemble"],
        default="ensemble",
        help="Spectrum-based fault localization algorithm (default: ensemble)",
    )
    verify_parser.add_argument(
        "--coverage-tolerance",
        type=float,
        default=None,
        metavar="PCT",
        help="Maximum allowed coverage drop in percentage points (e.g. 2.0)",
    )
    verify_parser.add_argument(
        "--parallel",
        action="store_true",
        help="Run baseline and patched test containers concurrently to reduce verification latency",
    )
    verify_parser.add_argument(
        "--python-hash-seed",
        type=int,
        default=None,
        metavar="SEED",
        help=(
            "Optional exact integer PYTHONHASHSEED (0-4294967295) applied identically "
            "to baseline and patched Docker executions"
        ),
    )

    setup_runner_parser = subparsers.add_parser(
        "setup-runner",
        help="Build standard PatchProof test runner container image locally",
    )
    setup_runner_parser.add_argument(
        "--from-repo",
        default=None,
        metavar="PATH",
        help="Inspect repository dependencies (requirements, pyproject) and build runner",
    )
    setup_runner_parser.add_argument(
        "--tag",
        default=DEFAULT_RUNNER_TAG,
        help=f"Tag for runner image (default: {DEFAULT_RUNNER_TAG})",
    )
    setup_runner_parser.add_argument(
        "--dockerfile",
        default=None,
        help="Path to runner Dockerfile (default: auto-detected)",
    )
    setup_runner_parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Do not use cache when building image",
    )
    setup_runner_parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress non-error build progress output",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Inspect host environment prerequisites and report actionable diagnostics",
    )
    doctor_parser.add_argument(
        "--image",
        default=DEFAULT_RUNNER_TAG,
        help=f"Runner image to inspect (default: {DEFAULT_RUNNER_TAG})",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Output diagnostics in structured JSON format",
    )
    doctor_parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Timeout in seconds for individual diagnostic checks (default: 5.0)",
    )
    doctor_parser.add_argument(
        "--fix",
        action="store_true",
        help="Automatically attempt remediation for repairable environment issues",
    )
    doctor_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview diagnostics without running automatic remediation",
    )

    install_hooks_parser = subparsers.add_parser(
        "install-hooks",
        help="Install Git pre-commit verification hook in target repository",
    )
    install_hooks_parser.add_argument(
        "--repo",
        default=".",
        help="Path to target Git repository (default: current directory)",
    )

    init_agent_parser = subparsers.add_parser(
        "init-agent",
        help="Initialize configuration and rules for AI coding agents",
    )
    init_agent_parser.add_argument(
        "agent",
        choices=[
            "all",
            "auto",
            "aider",
            "cursor",
            "claude",
            "antigravity",
            "opencode",
            "codex",
            "gemini",
            "windsurf",
        ],
        default="all",
        nargs="?",
        help="Target AI agent configuration to generate (default: all)",
    )
    init_agent_parser.add_argument(
        "--repo",
        default=".",
        help="Path to target repository (default: current directory)",
    )
    init_agent_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing configuration files if they exist",
    )
    init_agent_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview agent initialization without writing files",
    )

    subparsers.add_parser(
        "mcp",
        help="Start built-in Model Context Protocol (MCP) server over standard I/O",
    )

    keygen_parser = subparsers.add_parser(
        "keygen",
        help="Generate Ed25519 cryptographic keypair for Proof-of-Patch attestation",
    )
    keygen_parser.add_argument(
        "--out-dir",
        default=".",
        help="Directory to save generated keypair (default: current directory)",
    )
    keygen_parser.add_argument(
        "--name",
        default="patchproof_key",
        help="Base name for key files (default: patchproof_key)",
    )

    verify_cert_parser = subparsers.add_parser(
        "verify-cert",
        help="Validate cryptographic signature and integrity of a Proof-of-Patch certificate",
    )
    verify_cert_parser.add_argument(
        "certificate",
        help="Path to Proof-of-Patch certificate JSON file",
    )
    verify_cert_parser.add_argument(
        "--secret-key",
        default=None,
        help="Custom HMAC secret key used for validation",
    )
    verify_cert_parser.add_argument(
        "--public-key",
        default=None,
        help="Path to Ed25519 public key file (.pub / PEM)",
    )
    verify_cert_parser.add_argument(
        "--trust-store",
        default=None,
        help="Path to local TrustStore JSON file for Ed25519 verification",
    )

    explain_parser = subparsers.add_parser(
        "explain",
        help="Explain a Proof-of-Patch certificate in plain English",
    )
    explain_parser.add_argument(
        "certificate",
        help="Path to Proof-of-Patch certificate JSON file",
    )
    explain_parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured certificate summary as JSON",
    )

    verify_attest_parser = subparsers.add_parser(
        "verify-attestation",
        help="Validate cryptographic signature of an in-toto DSSE attestation envelope",
    )
    verify_attest_parser.add_argument(
        "attestation",
        help="Path to in-toto DSSE attestation JSON envelope",
    )
    verify_attest_parser.add_argument(
        "--public-key",
        default=None,
        help="Path to Ed25519 public key file (.pub / PEM)",
    )
    verify_attest_parser.add_argument(
        "--trust-store",
        default=None,
        help="Path to local TrustStore JSON file for Ed25519 verification",
    )

    trust_parser = subparsers.add_parser(
        "trust",
        help="Manage trusted Ed25519 public keys for offline certificate/attestation verification",
    )
    trust_sub = trust_parser.add_subparsers(
        dest="trust_action",
        metavar="ACTION",
        required=True,
    )

    trust_add = trust_sub.add_parser("add", help="Add a trusted Ed25519 public key")
    trust_add.add_argument("public_key", help="Path to Ed25519 public key PEM file")
    trust_add.add_argument(
        "--identity", required=True, help="Signer identity associated with this key"
    )
    trust_add.add_argument("--key-id", default=None, help="Optional custom key identifier")
    trust_add.add_argument("--store", default=None, help="Path to TrustStore JSON file")

    trust_list = trust_sub.add_parser("list", help="List trusted keys in the store")
    trust_list.add_argument("--all", action="store_true", help="Include revoked keys")
    trust_list.add_argument("--json", action="store_true", help="Output as JSON")
    trust_list.add_argument("--store", default=None, help="Path to TrustStore JSON file")

    trust_revoke = trust_sub.add_parser("revoke", help="Revoke a trusted key by key_id")
    trust_revoke.add_argument("key_id", help="Key ID to revoke")
    trust_revoke.add_argument("--store", default=None, help="Path to TrustStore JSON file")

    trust_remove = trust_sub.add_parser("remove", help="Remove a key by key_id")
    trust_remove.add_argument("key_id", help="Key ID to remove")
    trust_remove.add_argument("--store", default=None, help="Path to TrustStore JSON file")

    eval_bench_parser = subparsers.add_parser(
        "eval-benchmark",
        help="Audit a batch of SWE-bench predictions for test tampering and agent shortcuts",
    )
    eval_bench_parser.add_argument(
        "predictions",
        help="Path to SWE-bench predictions JSON file",
    )
    eval_bench_parser.add_argument(
        "--out-csv",
        default="swe_bench_audit.csv",
        help="Path to output CSV compliance register (default: swe_bench_audit.csv)",
    )
    eval_bench_parser.add_argument(
        "--repo",
        default=".",
        help="Path to baseline repository root (default: current dir)",
    )

    mutate_parser = subparsers.add_parser(
        "mutate",
        help="Generate and inspect AST mutants for differential mutation testing",
    )
    mutate_parser.add_argument(
        "file",
        help="Path to Python file to generate mutants for",
    )
    mutate_parser.add_argument(
        "--max-mutants",
        type=int,
        default=15,
        help="Maximum mutants to generate (default: 15)",
    )
    mutate_parser.add_argument(
        "--json",
        action="store_true",
        help="Output mutants as JSON",
    )

    heal_parser = subparsers.add_parser(
        "heal",
        help="Autonomous self-healing loop: verify and repair patch regressions",
    )
    heal_parser.add_argument(
        "patch",
        nargs="?",
        default=None,
        help="Path to patch file, or '-' for stdin. Optional if --git is used",
    )
    heal_parser.add_argument(
        "--git",
        action="store_true",
        help="Extract and heal uncommitted working tree changes",
    )
    heal_parser.add_argument(
        "--max-iterations",
        type=int,
        default=3,
        help="Maximum self-healing convergence iterations (default: 3)",
    )
    heal_parser.add_argument(
        "--repo",
        default=".",
        help="Path to target repository on host (default: current directory)",
    )
    heal_parser.add_argument(
        "--image",
        default=None,
        help="Custom Docker runner image (required for non-Python projects in v0.3.0)",
    )
    heal_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and preview self-healing plan without running containers",
    )

    factory_parser = subparsers.add_parser(
        "factory",
        help="AI Software Factory: assess blast radius and run autonomous hybrid loop",
    )
    factory_sub = factory_parser.add_subparsers(
        dest="factory_action",
        metavar="ACTION",
        required=True,
    )

    eval_parser = factory_sub.add_parser(
        "evaluate",
        help="Assess blast radius and assign Lineage A or Lineage B",
    )
    eval_parser.add_argument(
        "patch", nargs="?", default=None, help="Path to patch file, or '-' for stdin"
    )
    eval_parser.add_argument(
        "--git",
        action="store_true",
        help="Evaluate uncommitted changes in git working tree",
    )
    eval_parser.add_argument(
        "--head", action="store_true", help="Evaluate git HEAD commit diff"
    )
    eval_parser.add_argument(
        "--json", action="store_true", help="Output blast radius report as JSON"
    )
    eval_parser.add_argument("--repo", default=".", help="Repository root path")

    run_parser = factory_sub.add_parser(
        "run",
        help="Execute autonomous hybrid loop on a trigger signal",
    )
    run_parser.add_argument(
        "--trigger", required=True, help="Trigger signal identifier or description"
    )
    run_parser.add_argument("--patch", default=None, help="Path to candidate patch file")
    run_parser.add_argument("--repo", default=".", help="Repository root path")
    run_parser.add_argument(
        "--max-retries", type=int, default=3, help="Max retry loops (default: 3)"
    )
    run_parser.add_argument(
        "--json", action="store_true", help="Output final result as JSON"
    )

    check_parser = subparsers.add_parser(
        "check",
        help="Run unified trust gate (secrets, diff-scoped ruff/mypy, anti-cheat, Docker sandbox)",
    )
    check_parser.add_argument(
        "patch",
        nargs="?",
        default=None,
        help="Path to patch file, or '-' for stdin",
    )
    check_parser.add_argument(
        "--staged",
        action="store_true",
        help="Check only staged changes (`git diff --cached`)",
    )
    check_parser.add_argument(
        "--git",
        action="store_true",
        help="Check uncommitted working tree changes",
    )
    check_parser.add_argument(
        "--head",
        action="store_true",
        help="Check latest HEAD commit diff",
    )
    check_parser.add_argument("--repo", default=".", help="Repository root path")
    check_parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Per-run sandbox timeout in seconds (default: 120.0)",
    )
    check_parser.add_argument(
        "--no-slice",
        action="store_true",
        help="Disable predictive AST test slicing",
    )
    check_parser.add_argument(
        "--no-lint",
        action="store_true",
        help="Skip diff-scoped ruff check",
    )
    check_parser.add_argument(
        "--no-mypy",
        action="store_true",
        help="Skip diff-scoped mypy check",
    )
    check_parser.add_argument(
        "--no-secrets",
        action="store_true",
        help="Skip added-line secret scan",
    )
    check_parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail if optional static tools (ruff/mypy) are unavailable",
    )
    check_parser.add_argument(
        "--allow-test-edits",
        action="store_true",
        help="Allow test edits without triggering anti-cheat alerts",
    )
    check_parser.add_argument(
        "--skip-sandbox",
        action="store_true",
        help="Run static gates only without launching Docker sandbox",
    )
    check_parser.add_argument(
        "--cert",
        default=None,
        help="Write Proof-of-Patch certificate JSON to path when sandbox runs",
    )
    check_parser.add_argument(
        "--python-hash-seed",
        type=int,
        default=None,
        metavar="SEED",
        help=(
            "Optional exact integer PYTHONHASHSEED (0-4294967295) applied identically "
            "to baseline and patched Docker executions"
        ),
    )
    check_parser.add_argument(
        "--json",
        action="store_true",
        help="Output unified check report as JSON",
    )

    return parser
