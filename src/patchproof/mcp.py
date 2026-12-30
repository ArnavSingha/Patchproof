"""Built-in Model Context Protocol (MCP) server for PatchProof.

Exposes deterministic code patch verification to AI agents (Antigravity, Cursor, Claude Code).
Runs over standard I/O using JSON-RPC 2.0.
"""

from __future__ import annotations

import json
import logging
import math
import os
import pathlib
import re
import sys
from typing import Any

from patchproof import __version__
from patchproof.core.check_service import run_patchproof_check
from patchproof.core.git_provider import get_head_diff, get_staged_diff, get_uncommitted_diff
from patchproof.core.healer import AutonomousHealer
from patchproof.core.normalizer import parse_patch
from patchproof.core.verification_service import (
    VerificationConfigurationError,
    VerificationRequest,
    VerificationService,
)
from patchproof.exceptions import (
    GitRepositoryError,
    NoChangesDetectedError,
    SandboxSecurityError,
)
from patchproof.models.patch import CanonicalPatch
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ContainerConfig,
    PatchVerdict,
    ResourceLimits,
)
from patchproof.reporting.certificate import generate_certificate
from patchproof.reporting.diagnostic import AISelfHealingReport, generate_ai_feedback
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.docker_cli import parse_test_command
from patchproof.sandbox.doctor import SystemDoctor
from patchproof.sandbox.setup_runner import DEFAULT_RUNNER_TAG

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2024-11-05"

TOOLS_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "patchproof_verify_patch",
        "description": (
            "Verify a code patch (unified diff or SEARCH/REPLACE format) against the test suite "
            "in an isolated, zero-network Docker sandbox. Returns baseline vs patched test results "
            "and regression classification (ACCEPTED / REJECTED)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "string",
                    "description": "Unified diff or SEARCH/REPLACE patch content to verify.",
                },
                "repo": {
                    "type": "string",
                    "description": "Path to target repository on host (default: .).",
                    "default": ".",
                },
                "test_command": {
                    "type": "string",
                    "description": "Custom test execution command (e.g. 'pytest tests/unit/ -q').",
                },
                "timeout": {
                    "type": "number",
                    "description": "Per-run execution timeout in seconds (default: 15.0).",
                    "default": 15.0,
                },
                "image": {
                    "type": "string",
                    "description": f"Runner Docker image (default: {DEFAULT_RUNNER_TAG}).",
                    "default": DEFAULT_RUNNER_TAG,
                },
                "allow_test_edits": {
                    "type": "boolean",
                    "description": "Allow test modifications without triggering anti-cheat alerts.",
                    "default": False,
                },
            },
            "required": ["patch"],
        },
    },
    {
        "name": "patchproof_verify_git",
        "description": (
            "Verify uncommitted working tree changes or latest HEAD commit in a Git repository "
            "in an isolated Docker sandbox. Returns comparative regression analysis."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Path to target Git repository (default: current directory).",
                    "default": ".",
                },
                "target": {
                    "type": "string",
                    "enum": ["uncommitted", "head"],
                    "description": (
                        "What to verify: 'uncommitted' (working tree changes) or 'head' "
                        "(latest commit). Default: 'uncommitted'."
                    ),
                    "default": "uncommitted",
                },
                "test_command": {
                    "type": "string",
                    "description": "Custom test execution command (e.g. 'pytest tests/unit/ -q').",
                },
                "timeout": {
                    "type": "number",
                    "description": "Per-run execution timeout in seconds (default: 15.0).",
                    "default": 15.0,
                },
            },
        },
    },
    {
        "name": "patchproof_doctor",
        "description": (
            "Diagnose host system prerequisites (Python version, Docker daemon availability, "
            "Linux container mode, runner image readiness) and return actionable recovery guidance."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "patchproof_heal",
        "description": (
            "Run autonomous verification and self-healing convergence loop on a patch or Git repo. "
            "Returns iterative diagnosis, pinpoint fault localization, and convergence status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "string",
                    "description": "Unified diff or patch to heal (default: uncommitted changes).",
                },
                "repo": {
                    "type": "string",
                    "description": "Path to target repository on host (default: .).",
                    "default": ".",
                },
                "test_command": {
                    "type": "string",
                    "description": "Custom test execution command (e.g. 'pytest -q').",
                },
                "max_iterations": {
                    "type": "integer",
                    "description": "Maximum healing convergence turns (default: 3).",
                    "default": 3,
                },
                "timeout": {
                    "type": "number",
                    "description": "Execution timeout per run in seconds (default: 15.0).",
                    "default": 15.0,
                },
            },
        },
    },
    {
        "name": "patchproof_check",
        "description": (
            "Run the unified PatchProof trust gate (added-line secret scan, diff-scoped "
            "ruff/mypy, AST anti-cheat, and zero-network Docker differential verification) "
            "on a patch or Git target. Returns structured verdict and findings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "string",
                    "description": "Optional unified diff to check (overrides target).",
                },
                "repo": {
                    "type": "string",
                    "description": "Path to target repository on host (default: .).",
                    "default": ".",
                },
                "target": {
                    "type": "string",
                    "enum": ["uncommitted", "staged", "head"],
                    "description": (
                        "Git diff target when patch is omitted (default: 'uncommitted')."
                    ),
                    "default": "uncommitted",
                },
                "timeout": {
                    "type": "number",
                    "description": "Per-run sandbox timeout in seconds (default: 120.0).",
                    "default": 120.0,
                },
                "slice_tests": {
                    "type": "boolean",
                    "description": "Use predictive AST test slicing (default: true).",
                    "default": True,
                },
                "run_lint": {
                    "type": "boolean",
                    "description": "Run diff-scoped ruff check (default: true).",
                    "default": True,
                },
                "run_mypy": {
                    "type": "boolean",
                    "description": "Run diff-scoped mypy check (default: true).",
                    "default": True,
                },
                "run_secrets": {
                    "type": "boolean",
                    "description": "Scan added lines for secrets (default: true).",
                    "default": True,
                },
                "skip_sandbox": {
                    "type": "boolean",
                    "description": "Run static gates only without Docker (default: false).",
                    "default": False,
                },
            },
        },
    },
]


def _format_result_json(result: ComparativeExecutionResult, patch_content: str = "") -> str:
    """Format comparative result as machine-readable JSON with AI feedback diagnostics."""
    canonical_patch: CanonicalPatch | None = None
    if patch_content:
        try:
            canonical_patch = parse_patch(patch_content)
        except Exception:
            pass

    ai_report = generate_ai_feedback(result, patch=canonical_patch)

    report = {
        "verdict": result.verdict.value,
        "summary": result.summary,
        "ai_feedback": ai_report.to_dict(),
        "counts": {
            "introduced_regressions": result.introduced_regressions_count,
            "flaky_tests": result.flaky_tests_count,
            "resolved_defects": result.resolved_defects_count,
            "suppressed_tests": result.suppressed_tests_count,
            "pre_existing_failures": result.pre_existing_failures_count,
        },
        "baseline": {
            "exit_code": result.baseline_result.exit_code,
            "duration_seconds": result.baseline_result.duration_seconds,
            "failure_reason": result.baseline_result.failure_reason.value,
        },
        "patched": {
            "exit_code": result.patched_result.exit_code,
            "duration_seconds": result.patched_result.duration_seconds,
            "failure_reason": result.patched_result.failure_reason.value,
        },
        "comparisons": [
            {
                "test_name": c.test_name,
                "baseline_outcome": (c.baseline_outcome.value if c.baseline_outcome else None),
                "patched_outcome": (c.patched_outcome.value if c.patched_outcome else None),
                "classification": c.classification.value,
            }
            for c in result.test_comparisons
        ],
    }
    if result.verdict == PatchVerdict.ACCEPTED:
        # Check signing credentials in order
        priv_pem = os.environ.get("PATCHPROOF_PRIVATE_KEY_PEM")
        hmac_secret = os.environ.get("PATCHPROOF_HMAC_SECRET")

        private_key_path = os.environ.get("PATCHPROOF_PRIVATE_KEY_PATH")
        if private_key_path and priv_pem is None:
            try:
                priv_pem = pathlib.Path(private_key_path).read_text(encoding="utf-8")
            except Exception:
                priv_pem = None

        has_credentials = bool(priv_pem) or bool(hmac_secret)

        if has_credentials:
            try:
                cert = generate_certificate(
                    result,
                    patch_content=patch_content,
                    private_key_pem=priv_pem,
                    secret_key=hmac_secret,
                )
                report["proof_certificate"] = cert.to_dict()
                report["certificate_status"] = "signed"
            except Exception as err:
                report["certificate_status"] = "error"
                report["certificate_error"] = str(err)
        else:
            report["certificate_status"] = "unsigned_no_credentials"
    return json.dumps(report, indent=2)


def _validate_mcp_repo_path(repo_arg: str) -> pathlib.Path:
    """Validate that an MCP-supplied repository path stays inside the allowed workspace root."""
    allowed_root = pathlib.Path(
        os.environ.get("PATCHPROOF_MCP_ALLOWED_ROOT") or pathlib.Path.cwd()
    ).resolve()
    candidate = pathlib.Path(repo_arg).resolve()
    if not candidate.is_relative_to(allowed_root):
        raise ValueError(
            f"Repository path '{candidate}' is outside allowed workspace root '{allowed_root}'"
        )
    return candidate


def _validate_mcp_timeout(timeout_raw: Any) -> float:
    """Validate and bound MCP execution timeout in seconds to [0.1, 300.0]."""
    try:
        timeout = float(timeout_raw)
    except (TypeError, ValueError) as err:
        raise ValueError(f"Invalid timeout value: {timeout_raw!r}") from err
    if not (0.1 <= timeout <= 300.0):
        raise ValueError(f"Timeout must be between 0.1 and 300.0 seconds, got {timeout}")
    return timeout


def _validate_mcp_git_ref(ref_raw: Any) -> str:
    """Validate a git revision string supplied through MCP arguments."""
    ref = str(ref_raw)
    if not ref or ref.startswith("-") or re.search(r"[\s\x00-\x1f\x7f]", ref):
        raise ValueError(f"Invalid git revision reference: {ref!r}")
    return ref


_FORBIDDEN_MCP_EXACT_FLAGS = {
    "--noconftest",
    "--ignore",
    "--ignore-glob",
    "--deselect",
    "--override-ini",
    "--confcutdir",
    "--config-file",
    "-c",
    "-k",
}
_FORBIDDEN_MCP_FLAG_PREFIXES = (
    "--ignore=",
    "--ignore-glob=",
    "--deselect=",
    "--override-ini=",
    "--confcutdir=",
    "--config-file=",
    "-c",
    "-k",
    "-pno:",
)


def _validate_mcp_test_command(test_cmd_str: Any) -> tuple[str, ...]:
    """Parse via parse_test_command and reject flags that disable guards or skip tests."""
    if not isinstance(test_cmd_str, str):
        raise ValueError("test_command must be a string")
    try:
        tokens = parse_test_command(test_cmd_str)
    except SandboxSecurityError as err:
        raise ValueError(f"Invalid test command: {err}") from err
    if not tokens:
        raise ValueError("test_command must not be empty")

    # Allow `python -m pytest` as the invocation prefix, but reject `-mpytest` or pytest `-m`
    exe = pathlib.Path(tokens[0].replace("\\", "/")).name.lower()
    idx = 1
    if exe.startswith("python") and idx + 1 < len(tokens) and tokens[idx] == "-m":
        if tokens[idx + 1] != "pytest":
            raise ValueError(f"Prohibited flag in MCP test_command: -m {tokens[idx + 1]}")
        idx += 2

    while idx < len(tokens):
        tok = tokens[idx]
        tok_lower = tok.lower()
        if "addopts=" in tok_lower:
            raise ValueError(f"Prohibited flag in MCP test_command: {tok!r}")
        if tok_lower in _FORBIDDEN_MCP_EXACT_FLAGS:
            raise ValueError(f"Prohibited flag in MCP test_command: {tok!r}")
        if tok_lower == "-m" or tok_lower.startswith("-m"):
            raise ValueError(f"Prohibited flag in MCP test_command: {tok!r}")
        if (
            tok_lower == "-p"
            and idx + 1 < len(tokens)
            and tokens[idx + 1].lower().startswith("no:")
        ):
            raise ValueError(f"Prohibited flag in MCP test_command: -p {tokens[idx + 1]}")
        if tok_lower == "-o" and idx + 1 < len(tokens) and "addopts" in tokens[idx + 1].lower():
            raise ValueError(f"Prohibited flag in MCP test_command: -o {tokens[idx + 1]}")
        if tok_lower.startswith("-o") and "addopts" in tok_lower:
            raise ValueError(f"Prohibited flag in MCP test_command: {tok!r}")
        if any(tok_lower.startswith(pref) for pref in _FORBIDDEN_MCP_FLAG_PREFIXES):
            raise ValueError(f"Prohibited flag in MCP test_command: {tok!r}")
        idx += 1
    return tokens


def _validate_mcp_coverage_tolerance(raw_val: Any) -> float | None:
    """Validate optional coverage_tolerance as a finite non-negative float."""
    if raw_val is None:
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError) as err:
        raise ValueError(f"Invalid coverage_tolerance: {raw_val!r}") from err
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"coverage_tolerance must be finite and >= 0.0, got {val!r}")
    return val


def handle_verify_patch_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute patchproof_verify_patch tool."""
    return _execute_verify_patch(arguments, internal_baseline_ref=None)


def _execute_verify_patch(
    arguments: dict[str, Any], *, internal_baseline_ref: str | None = None
) -> dict[str, Any]:
    """Internal implementation shared by verify_patch and verify_git."""
    if bool(arguments.get("allow_test_edits", False)):
        return {
            "isError": True,
            "content": [
                {"type": "text", "text": "Error: allow_test_edits=True is prohibited over MCP."}
            ],
        }

    patch_content = arguments.get("patch", "")
    repo = arguments.get("repo", ".")
    image = arguments.get("image")
    test_cmd_str = arguments.get("test_command")
    slice_tests = bool(arguments.get("slice", False))
    disambiguate_flakes = bool(arguments.get("disambiguate_flakes", False))
    caller_baseline_ref = arguments.get("_baseline_ref")
    baseline_ref = internal_baseline_ref or str(caller_baseline_ref or "HEAD")
    raw_cov_tol = arguments.get("coverage_tolerance")
    auto_deps = bool(arguments.get("auto_deps", False))
    parallel = bool(arguments.get("parallel", False))

    if (
        image is not None
        and str(image) != DEFAULT_RUNNER_TAG
        and os.environ.get("PATCHPROOF_MCP_ALLOW_CUSTOM_IMAGE") != "1"
    ):
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Error: custom image override is prohibited over MCP "
                        "(set PATCHPROOF_MCP_ALLOW_CUSTOM_IMAGE=1 on server to opt in)."
                    ),
                }
            ],
        }

    if (
        internal_baseline_ref is None
        and caller_baseline_ref is not None
        and str(caller_baseline_ref) != "HEAD"
        and os.environ.get("PATCHPROOF_MCP_ALLOW_BASELINE_REF") != "1"
    ):
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Error: _baseline_ref override is prohibited over MCP "
                        "(set PATCHPROOF_MCP_ALLOW_BASELINE_REF=1 on server to opt in)."
                    ),
                }
            ],
        }

    try:
        repo_path = _validate_mcp_repo_path(str(repo))
        timeout = _validate_mcp_timeout(arguments.get("timeout", 15.0))
        baseline_ref = _validate_mcp_git_ref(baseline_ref)
        coverage_tolerance = _validate_mcp_coverage_tolerance(raw_cov_tol)
        if test_cmd_str is not None:
            _validate_mcp_test_command(test_cmd_str)
    except ValueError as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Invalid argument: {err}"}],
        }

    if not repo_path.is_dir():
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Repository directory not found: {repo}"}],
        }

    service = VerificationService(runner=ComparativeRunner())
    request = VerificationRequest(
        repo_path=repo_path,
        patch_content=patch_content,
        image=str(image) if image is not None else None,
        test_command=str(test_cmd_str) if test_cmd_str is not None else None,
        timeout_seconds=timeout,
        slice_tests=slice_tests,
        disambiguate_flakes=disambiguate_flakes,
        allow_test_edits=False,
        baseline_ref=baseline_ref,
        coverage_tolerance=coverage_tolerance,
        auto_deps=auto_deps,
        parallel=parallel,
    )
    try:
        outcome = service.verify(request)
        return {
            "content": [
                {
                    "type": "text",
                    "text": _format_result_json(outcome.result, patch_content=patch_content),
                }
            ],
        }
    except VerificationConfigurationError as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Invalid argument: {err}"}],
        }
    except Exception as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Execution error: {err}"}],
        }


def handle_verify_git_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute patchproof_verify_git tool."""
    if bool(arguments.get("allow_test_edits", False)):
        return {
            "isError": True,
            "content": [
                {"type": "text", "text": "Error: allow_test_edits=True is prohibited over MCP."}
            ],
        }

    repo = arguments.get("repo", ".")
    target = arguments.get("target", "uncommitted")
    if target not in ("uncommitted", "head"):
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Invalid target: {target!r}. Must be 'uncommitted' or 'head'."
                    ),
                }
            ],
        }

    try:
        repo_path = _validate_mcp_repo_path(str(repo))
        _validate_mcp_timeout(arguments.get("timeout", 15.0))
    except ValueError as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Invalid argument: {err}"}],
        }

    if not repo_path.is_dir():
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Repository directory not found: {repo}"}],
        }

    try:
        if target == "head":
            patch_content = get_head_diff(repo_path)
        else:
            patch_content = get_uncommitted_diff(repo_path)
    except NoChangesDetectedError:
        clean_msg = {"verdict": "accepted", "summary": "Working tree is clean; no changes."}
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(clean_msg, indent=2),
                }
            ],
        }
    except GitRepositoryError as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Git error: {err}"}],
        }

    # Delegate to verify_patch with trusted internal baseline ref
    forwarded_args = dict(arguments)
    forwarded_args["patch"] = patch_content
    forwarded_args.pop("_baseline_ref", None)
    return _execute_verify_patch(
        forwarded_args,
        internal_baseline_ref="HEAD~1" if target == "head" else "HEAD",
    )


def handle_doctor_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute patchproof_doctor tool."""
    doctor = SystemDoctor(timeout_seconds=5.0)
    results = doctor.run_all_checks()
    all_passed = all(r.passed for r in results)

    checks_data = [
        {
            "name": r.name,
            "passed": r.passed,
            "details": r.details,
            "remediation": r.remediation,
        }
        for r in results
    ]

    report = {
        "all_passed": all_passed,
        "checks": checks_data,
    }
    return {
        "content": [{"type": "text", "text": json.dumps(report, indent=2)}],
    }


def handle_heal_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute patchproof_heal tool."""
    if bool(arguments.get("allow_test_edits", False)):
        return {
            "isError": True,
            "content": [
                {"type": "text", "text": "Error: allow_test_edits=True is prohibited over MCP."}
            ],
        }

    repo = arguments.get("repo", ".")
    patch_content = arguments.get("patch", "")
    test_cmd_str = arguments.get("test_command")

    try:
        repo_path = _validate_mcp_repo_path(str(repo))
        timeout = _validate_mcp_timeout(arguments.get("timeout", 15.0))
        max_iter = int(arguments.get("max_iterations", 3))
        if not (1 <= max_iter <= 10):
            raise ValueError(f"max_iterations must be between 1 and 10, got {max_iter}")
    except (TypeError, ValueError) as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Invalid argument: {err}"}],
        }

    if not repo_path.is_dir():
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Repository directory not found: {repo}"}],
        }

    entrypoint_cmd: tuple[str, ...] = ("pytest", "-q")
    if test_cmd_str is not None:
        try:
            entrypoint_cmd = _validate_mcp_test_command(test_cmd_str)
        except ValueError as err:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Invalid test command: {err}"}],
            }

    if not patch_content:
        try:
            patch_content = get_uncommitted_diff(repo_path)
        except Exception as err:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Failed reading changes: {err}"}],
            }

    config = ContainerConfig(
        host_repo_path=str(repo_path),
        resources=ResourceLimits(timeout_seconds=timeout),
        entrypoint_command=entrypoint_cmd,
    )

    healer = AutonomousHealer()

    def default_repair_cb(report: AISelfHealingReport) -> str | None:
        return None

    heal_res = healer.heal(
        config,
        patch_content,
        repair_agent_fn=default_repair_cb,
        max_iterations=max_iter,
    )

    last_verdict = "unknown"
    if heal_res.last_result and hasattr(heal_res.last_result, "verdict"):
        v = heal_res.last_result.verdict
        last_verdict = str(getattr(v, "value", v))

    output = {
        "success": heal_res.success,
        "iterations": heal_res.iterations,
        "summary": heal_res.summary,
        "final_patch": heal_res.final_patch,
        "last_verdict": last_verdict,
    }
    return {
        "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
    }


def handle_check_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute the `patchproof_check` MCP tool."""
    if arguments.get("allow_test_edits"):
        return {
            "isError": True,
            "content": [
                {"type": "text", "text": "Error: allow_test_edits=True is prohibited over MCP."}
            ],
        }

    skip_sandbox = bool(arguments.get("skip_sandbox", False))
    if skip_sandbox and os.environ.get("PATCHPROOF_MCP_ALLOW_SKIP_SANDBOX") != "1":
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Error: skip_sandbox=True is prohibited over MCP "
                        "(set PATCHPROOF_MCP_ALLOW_SKIP_SANDBOX=1 on server to opt in)."
                    ),
                }
            ],
        }

    repo = arguments.get("repo", ".")
    target = str(arguments.get("target", "uncommitted"))
    if target not in ("uncommitted", "staged", "head"):
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Invalid target '{target}'. "
                        "Expected 'uncommitted', 'staged', or 'head'."
                    ),
                }
            ],
        }

    try:
        repo_path = _validate_mcp_repo_path(str(repo))
        timeout = _validate_mcp_timeout(arguments.get("timeout", 120.0))
    except (TypeError, ValueError) as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Invalid argument: {err}"}],
        }

    if not repo_path.is_dir():
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Repository directory not found: {repo}"}],
        }

    patch_arg = arguments.get("patch")
    baseline_ref = "HEAD"
    try:
        if patch_arg is not None:
            patch_content = str(patch_arg)
            if not patch_content.strip():
                raise NoChangesDetectedError("Empty patch supplied")
        elif target == "staged":
            patch_content = get_staged_diff(repo_path)
        elif target == "head":
            patch_content = get_head_diff(repo_path)
            baseline_ref = "HEAD~1"
        else:
            patch_content = get_uncommitted_diff(repo_path)
    except NoChangesDetectedError:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "verdict": "accepted",
                            "summary": "No changes detected; nothing to check",
                            "changed_files": [],
                            "gates_run": [],
                            "gates_skipped": [],
                            "findings": [],
                        },
                        indent=2,
                    ),
                }
            ],
        }
    except GitRepositoryError as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Git error: {err}"}],
        }

    try:
        report = run_patchproof_check(
            repo_path,
            patch_content,
            slice_tests=bool(arguments.get("slice_tests", True)),
            run_lint=bool(arguments.get("run_lint", True)),
            run_mypy=bool(arguments.get("run_mypy", True)),
            run_secrets=bool(arguments.get("run_secrets", True)),
            timeout_seconds=timeout,
            baseline_ref=baseline_ref,
            allow_test_edits=False,
            skip_sandbox=skip_sandbox,
        )
    except (VerificationConfigurationError, SandboxSecurityError, Exception) as err:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Check error: {err}"}],
        }

    return {
        "content": [{"type": "text", "text": json.dumps(report.to_dict(), indent=2)}],
    }


class MCPServer:
    """Zero-dependency JSON-RPC 2.0 Model Context Protocol (MCP) server."""

    def __init__(self) -> None:
        self.handlers = {
            "patchproof_verify_patch": handle_verify_patch_tool,
            "patchproof_verify_git": handle_verify_git_tool,
            "patchproof_doctor": handle_doctor_tool,
            "patchproof_heal": handle_heal_tool,
            "patchproof_check": handle_check_tool,
        }

    def process_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """Process incoming JSON-RPC request and return response dict (or None)."""
        if not isinstance(req, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
            }

        method = req.get("method")
        msg_id = req.get("id")

        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {},
                    },
                    "serverInfo": {
                        "name": "patchproof",
                        "version": __version__,
                    },
                },
            }

        if method == "ping":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {},
            }

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "tools": TOOLS_DEFINITIONS,
                },
            }

        if method == "tools/call":
            params = req.get("params", {})
            if not isinstance(params, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": "Invalid params: expected object"},
                }
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            if not isinstance(tool_name, str) or not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32602,
                        "message": "Invalid params: expected string name and object arguments",
                    },
                }

            handler = self.handlers.get(tool_name)
            if not handler:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32601,
                        "message": f"Tool '{tool_name}' not found",
                    },
                }

            try:
                res = handler(tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": res,
                }
            except Exception as err:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Tool error: {err}"}],
                    },
                }

        # Unknown method
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {
                "code": -32601,
                "message": f"Method '{method}' not found",
            },
        }

    def run_stdio(self) -> None:
        """Run JSON-RPC loop reading line-delimited messages from sys.stdin."""
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                res = self.process_request(req)
                if res is not None:
                    sys.stdout.write(json.dumps(res) + "\n")
                    sys.stdout.flush()
            except json.JSONDecodeError as err:
                err_res = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {err}"},
                }
                sys.stdout.write(json.dumps(err_res) + "\n")
                sys.stdout.flush()
