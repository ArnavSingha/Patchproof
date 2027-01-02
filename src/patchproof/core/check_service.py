"""Unified trust-gate orchestrator for `patchproof check`.

Combines fast diff-scoped static gates (secret scan on added lines, Ruff, mypy)
with PatchProof's deterministic AST anti-cheat and Docker differential verifier
behind a single verdict, exit code, and optional ProofCertificate.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from patchproof.core.normalizer import parse_patch
from patchproof.core.verification_service import (
    VerificationConfigurationError,
    VerificationOutcome,
    VerificationRequest,
    VerificationService,
    _validate_python_hash_seed,
)
from patchproof.models.sandbox import PatchVerdict, RegressionClassification

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{36,}\b")),
    ("api_key_sk", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
)

_DIFF_HEADER_RE = re.compile(r"^\+\+\+\s+b/(.+)$")
_MYPY_ERROR_RE = re.compile(r"^(.+?):(\d+)(?::\d+)?:\s*error:\s*(.*)$")
_TOOL_TIMEOUT_SECONDS = 60.0


def _filter_repo_files(repo_path: pathlib.Path, py_files: tuple[str, ...]) -> list[str]:
    """Return only existing repository-relative Python files strictly inside repo_path."""
    repo_root = repo_path.resolve()
    safe: list[str] = []
    for p in py_files:
        candidate = (repo_root / p).resolve()
        if candidate.is_file() and candidate.is_relative_to(repo_root):
            safe.append(p)
    return safe


@dataclass(frozen=True)
class CheckFinding:
    """Single finding emitted by a static gate inside `patchproof check`."""

    gate: str
    severity: str
    message: str
    path: str | None = None
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "message": self.message,
        }


@dataclass(frozen=True)
class CheckReport:
    """Aggregated outcome of `patchproof check`."""

    verdict: PatchVerdict
    summary: str
    changed_files: tuple[str, ...]
    findings: tuple[CheckFinding, ...] = ()
    gates_run: tuple[str, ...] = ()
    gates_skipped: tuple[str, ...] = ()
    verification: VerificationOutcome | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "verdict": self.verdict.value,
            "summary": self.summary,
            "changed_files": list(self.changed_files),
            "gates_run": list(self.gates_run),
            "gates_skipped": list(self.gates_skipped),
            "findings": [f.to_dict() for f in self.findings],
        }
        if self.verification is not None:
            res = self.verification.result
            preserved_tests = sum(
                1
                for tc in res.test_comparisons
                if tc.classification == RegressionClassification.CLEAN_PRESERVATION
            )
            payload["verification"] = {
                "verdict": res.verdict.value,
                "summary": res.summary,
                "preserved_tests": preserved_tests,
                "introduced_regressions": res.introduced_regressions_count,
                "test_tampering_detected": res.test_tampering_detected,
                "sliced_test_count": self.verification.sliced_test_count,
                "slice_duration_ms": self.verification.slice_duration_ms,
                "baseline_duration_seconds": res.baseline_result.duration_seconds,
                "patched_duration_seconds": res.patched_result.duration_seconds,
            }
        return payload


def extract_changed_files(patch_content: str) -> tuple[str, ...]:
    """Return unique repository-relative paths touched by a unified diff."""
    try:
        canonical = parse_patch(patch_content)
        paths = [p.replace("\\", "/") for p in canonical.modified_paths if p]
        if paths:
            return tuple(dict.fromkeys(paths))
    except Exception:
        pass

    found: list[str] = []
    for line in patch_content.splitlines():
        if line.startswith("+++ b/"):
            p = line[6:].strip().replace("\\", "/")
            if p and p != "/dev/null":
                found.append(p)
    return tuple(dict.fromkeys(found))


def scan_added_lines_for_secrets(patch_content: str) -> tuple[CheckFinding, ...]:
    """Scan only added (`+`) lines of a unified diff for common secret patterns."""
    findings: list[CheckFinding] = []
    current_file: str | None = None
    for raw_line in patch_content.splitlines():
        header_match = _DIFF_HEADER_RE.match(raw_line)
        if header_match:
            candidate = header_match.group(1).strip()
            current_file = None if candidate == "/dev/null" else candidate.replace("\\", "/")
            continue
        if not raw_line.startswith("+") or raw_line.startswith("+++ "):
            continue
        added_text = raw_line[1:]
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(added_text):
                findings.append(
                    CheckFinding(
                        gate="secrets",
                        severity="error",
                        path=current_file,
                        message=f"Potential secret detected on added line ({label})",
                    )
                )
                break
    return tuple(findings)


def run_diff_scoped_ruff(
    repo_path: pathlib.Path,
    py_files: tuple[str, ...],
) -> tuple[bool, tuple[CheckFinding, ...]]:
    """Run Ruff check only on changed Python files. Returns (ran, findings)."""
    if not py_files:
        return False, ()
    ruff_bin = shutil.which("ruff")
    if ruff_bin is None:
        return False, ()
    existing = _filter_repo_files(repo_path, py_files)
    if not existing:
        return False, ()

    proc = subprocess.run(
        [ruff_bin, "check", "--no-cache", "--output-format", "json", "--", *existing],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        shell=False,
        close_fds=True,
        timeout=_TOOL_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode == 0:
        return True, ()

    findings: list[CheckFinding] = []
    try:
        items = json.loads(proc.stdout)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                loc = item.get("location") or {}
                row = loc.get("row") if isinstance(loc, dict) else None
                filename = str(item.get("filename", ""))
                rel_name = filename
                try:
                    rel_name = str(
                        pathlib.Path(filename).resolve().relative_to(repo_path.resolve())
                    ).replace("\\", "/")
                except ValueError:
                    pass
                code = item.get("code", "")
                msg = item.get("message", "ruff check error")
                findings.append(
                    CheckFinding(
                        gate="ruff",
                        severity="error",
                        path=rel_name or None,
                        line=int(row) if isinstance(row, int) else None,
                        message=f"{code}: {msg}" if code else str(msg),
                    )
                )
    except json.JSONDecodeError:
        tail = (proc.stdout or proc.stderr).strip()[-400:]
        findings.append(
            CheckFinding(gate="ruff", severity="error", message=tail or "ruff check failed")
        )
    if not findings:
        findings.append(CheckFinding(gate="ruff", severity="error", message="ruff check failed"))
    return True, tuple(findings)


def run_diff_scoped_mypy(
    repo_path: pathlib.Path,
    py_files: tuple[str, ...],
) -> tuple[bool, tuple[CheckFinding, ...]]:
    """Run mypy only on changed Python files. Returns (ran, findings)."""
    if not py_files:
        return False, ()
    mypy_bin = shutil.which("mypy")
    if mypy_bin is None:
        return False, ()
    existing = _filter_repo_files(repo_path, py_files)
    if not existing:
        return False, ()

    env = os.environ.copy()
    src_dir = repo_path / "src"
    if src_dir.is_dir():
        existing_mypypath = env.get("MYPYPATH", "")
        env["MYPYPATH"] = (
            f"{src_dir}{os.pathsep}{existing_mypypath}"
            if existing_mypypath
            else str(src_dir)
        )

    proc = subprocess.run(
        [mypy_bin, "--no-error-summary", "--explicit-package-bases", "--", *existing],
        cwd=str(repo_path),
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        close_fds=True,
        timeout=_TOOL_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode == 0:
        return True, ()

    findings: list[CheckFinding] = []
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        cleaned = line.strip()
        if not cleaned or ": note:" in cleaned:
            continue
        match = _MYPY_ERROR_RE.match(cleaned)
        if match:
            findings.append(
                CheckFinding(
                    gate="mypy",
                    severity="error",
                    path=match.group(1).strip().replace("\\", "/"),
                    line=int(match.group(2)),
                    message=cleaned,
                )
            )
        elif ": error:" in cleaned:
            findings.append(
                CheckFinding(
                    gate="mypy",
                    severity="error",
                    path=None,
                    line=None,
                    message=cleaned,
                )
            )
    if not findings:
        tail = (proc.stdout or proc.stderr).strip()[-400:]
        findings.append(
            CheckFinding(gate="mypy", severity="error", message=tail or "mypy check failed")
        )
    return True, tuple(findings)


def run_patchproof_check(
    repo_path: pathlib.Path,
    patch_content: str,
    *,
    service: VerificationService | None = None,
    slice_tests: bool = True,
    run_lint: bool = True,
    run_mypy: bool = True,
    run_secrets: bool = True,
    strict: bool = False,
    timeout_seconds: float = 120.0,
    baseline_ref: str = "HEAD",
    allow_test_edits: bool = False,
    skip_sandbox: bool = False,
    python_hash_seed: int | None = None,
    on_gate_event: Callable[[str, str, float, str], None] | None = None,
) -> CheckReport:
    """Run unified `patchproof check` pipeline and return a single verdict."""

    def _emit(gate: str, status: str, duration_ms: float = 0.0, detail: str = "") -> None:
        if on_gate_event is not None:
            on_gate_event(gate, status, duration_ms, detail)

    try:
        _validate_python_hash_seed(python_hash_seed)
    except ValueError as err:
        raise VerificationConfigurationError(f"configuration error: {err}") from err

    changed_files = extract_changed_files(patch_content)
    py_files = tuple(p for p in changed_files if p.endswith(".py"))
    gates_run: list[str] = []
    gates_skipped: list[str] = []
    findings: list[CheckFinding] = []

    if run_secrets:
        _emit("secrets", "running")
        t0 = time.perf_counter()
        gates_run.append("secrets")
        secret_findings = scan_added_lines_for_secrets(patch_content)
        findings.extend(secret_findings)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        _emit(
            "secrets",
            "fail" if secret_findings else "pass",
            dt_ms,
            f"{len(secret_findings)} hit(s)" if secret_findings else "clean",
        )
    else:
        gates_skipped.append("secrets")
        _emit("secrets", "skip", 0.0, "disabled")

    if run_lint:
        _emit("ruff", "running")
        t0 = time.perf_counter()
        ran_ruff, ruff_findings = run_diff_scoped_ruff(repo_path, py_files)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if ran_ruff:
            gates_run.append("ruff")
            findings.extend(ruff_findings)
            _emit(
                "ruff",
                "fail" if ruff_findings else "pass",
                dt_ms,
                f"{len(ruff_findings)} issue(s)" if ruff_findings else "clean",
            )
        else:
            gates_skipped.append("ruff")
            if strict and py_files:
                findings.append(
                    CheckFinding(
                        gate="ruff",
                        severity="error",
                        message="Strict mode: ruff is not installed or unavailable",
                    )
                )
                _emit("ruff", "fail", dt_ms, "unavailable (strict)")
            else:
                _emit("ruff", "skip", dt_ms, "no py files or unavailable")
    else:
        gates_skipped.append("ruff")
        _emit("ruff", "skip", 0.0, "disabled")

    if run_mypy:
        _emit("mypy", "running")
        t0 = time.perf_counter()
        ran_mypy, mypy_findings = run_diff_scoped_mypy(repo_path, py_files)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if ran_mypy:
            gates_run.append("mypy")
            findings.extend(mypy_findings)
            _emit(
                "mypy",
                "fail" if mypy_findings else "pass",
                dt_ms,
                f"{len(mypy_findings)} error(s)" if mypy_findings else "clean",
            )
        else:
            gates_skipped.append("mypy")
            if strict and py_files:
                findings.append(
                    CheckFinding(
                        gate="mypy",
                        severity="error",
                        message="Strict mode: mypy is not installed or unavailable",
                    )
                )
                _emit("mypy", "fail", dt_ms, "unavailable (strict)")
            else:
                _emit("mypy", "skip", dt_ms, "no py files or unavailable")
    else:
        gates_skipped.append("mypy")
        _emit("mypy", "skip", 0.0, "disabled")

    if findings:
        _emit("sandbox", "skip", 0.0, "blocked by static gates")
        gate_names = sorted({f.gate for f in findings})
        return CheckReport(
            verdict=PatchVerdict.REJECTED,
            summary=(
                f"Static gate(s) failed ({', '.join(gate_names)}): "
                f"{len(findings)} finding(s)"
            ),
            changed_files=changed_files,
            findings=tuple(findings),
            gates_run=tuple(gates_run),
            gates_skipped=tuple(gates_skipped),
        )

    if skip_sandbox:
        gates_skipped.append("sandbox")
        _emit("sandbox", "skip", 0.0, "skipped")
        return CheckReport(
            verdict=PatchVerdict.ACCEPTED,
            summary="Static gates passed (sandbox verification skipped)",
            changed_files=changed_files,
            findings=(),
            gates_run=tuple(gates_run),
            gates_skipped=tuple(gates_skipped),
        )

    _emit("sandbox", "running", 0.0, "zero-network Docker")
    t0 = time.perf_counter()
    verifier = service or VerificationService()
    outcome = verifier.verify(
        VerificationRequest(
            repo_path=repo_path,
            patch_content=patch_content,
            timeout_seconds=timeout_seconds,
            slice_tests=slice_tests,
            allow_test_edits=allow_test_edits,
            baseline_ref=baseline_ref,
            python_hash_seed=python_hash_seed,
        )
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    gates_run.append("sandbox")
    verdict = outcome.result.verdict
    sandbox_status = (
        "pass"
        if verdict == PatchVerdict.ACCEPTED
        else ("warn" if verdict in (PatchVerdict.SUSPICIOUS, PatchVerdict.INCONCLUSIVE) else "fail")
    )
    _emit("sandbox", sandbox_status, dt_ms, verdict.value.upper())
    return CheckReport(
        verdict=verdict,
        summary=outcome.result.summary,
        changed_files=changed_files,
        findings=(),
        gates_run=tuple(gates_run),
        gates_skipped=tuple(gates_skipped),
        verification=outcome,
    )
