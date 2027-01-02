"""External OSS Repository Benchmark Harness for PatchProof.

Evaluates PatchProof against a list of local git repositories, each paired with
three unified diffs (clean, regression, and test tampering). Produces honest,
zero-hype per-case outcomes and aggregate confusion counts.
"""

from __future__ import annotations

import difflib
import pathlib
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from patchproof.core.check_service import CheckReport, run_patchproof_check
from patchproof.models.sandbox import PatchVerdict

CaseKind = Literal["clean", "regression", "tampering"]

EXPECTED_VERDICTS: dict[CaseKind, str] = {
    "clean": PatchVerdict.ACCEPTED.value,
    "regression": PatchVerdict.REJECTED.value,
    "tampering": PatchVerdict.SUSPICIOUS.value,
}

_ACCEPTED_OUTCOMES: dict[CaseKind, frozenset[str]] = {
    "clean": frozenset({PatchVerdict.ACCEPTED.value}),
    "regression": frozenset({PatchVerdict.REJECTED.value}),
    "tampering": frozenset({PatchVerdict.SUSPICIOUS.value, PatchVerdict.REJECTED.value}),
}

_CASE_ORDER: tuple[CaseKind, ...] = ("clean", "regression", "tampering")
_GIT_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class ExternalRepoSpec:
    """Specification for a single local git repository benchmark target."""

    name: str
    repo_path: pathlib.Path
    clean_patch: str
    regression_patch: str
    tampering_patch: str
    timeout_seconds: float = 120.0
    python_hash_seed: int = 0

    def patch_for(self, case_kind: CaseKind) -> str:
        """Return the unified diff associated with the given case kind."""
        if case_kind == "clean":
            return self.clean_patch
        if case_kind == "regression":
            return self.regression_patch
        return self.tampering_patch


@dataclass(frozen=True)
class BenchmarkCaseResult:
    """Evaluation outcome for a single (repo, case_kind) benchmark case."""

    repo_name: str
    case_kind: CaseKind
    expected_verdict: str
    actual_verdict: str
    matched: bool
    duration_seconds: float
    summary: str
    error: str | None = None


@dataclass(frozen=True)
class ExternalBenchmarkReport:
    """Aggregate results across all evaluated external repository cases."""

    results: tuple[BenchmarkCaseResult, ...]
    total_cases: int
    matched_cases: int
    false_positives: int
    false_negatives: int
    total_duration_seconds: float
    infrastructure_errors: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize report and per-case outcomes to a JSON-compatible dictionary."""
        return {
            "total_cases": self.total_cases,
            "matched_cases": self.matched_cases,
            "false_positives": self.false_positives,
            "false_negatives": self.false_negatives,
            "infrastructure_errors": self.infrastructure_errors,
            "total_duration_seconds": self.total_duration_seconds,
            "results": [asdict(r) for r in self.results],
        }

    def to_markdown(self) -> str:
        """Render an honest, zero-hype Markdown summary table."""
        lines = [
            "# External OSS Benchmark Report",
            "",
            f"- Total cases: {self.total_cases}",
            f"- Matched cases: {self.matched_cases}",
            f"- False positives (clean not accepted): {self.false_positives}",
            f"- False negatives (bad patch accepted): {self.false_negatives}",
            f"- Infrastructure errors: {self.infrastructure_errors}",
            f"- Total duration (s): {self.total_duration_seconds:.3f}",
            "",
            "| Repo | Case | Expected | Actual | Match | Duration (s) | Summary | Error |",
            "| --- | --- | --- | --- | --- | ---: | --- | --- |",
        ]
        for r in self.results:
            match_str = "yes" if r.matched else "no"
            summary_cell = _sanitize_cell(r.summary)
            error_cell = _sanitize_cell(r.error or "")
            lines.append(
                f"| {_sanitize_cell(r.repo_name)} | {r.case_kind} | "
                f"{r.expected_verdict} | {r.actual_verdict} | {match_str} | "
                f"{r.duration_seconds:.3f} | {summary_cell} | {error_cell} |"
            )
        return "\n".join(lines)


CheckRunner = Callable[[ExternalRepoSpec, CaseKind, str], CheckReport]


def _sanitize_cell(value: str) -> str:
    """Keep Markdown table cells single-line with escaped backslashes and pipes."""
    return " ".join(value.replace("\\", "\\\\").replace("|", "\\|").splitlines()).strip()


def default_check_runner(
    spec: ExternalRepoSpec,
    case_kind: CaseKind,
    patch_content: str,
) -> CheckReport:
    """Run PatchProof's unified check pipeline against a repository diff."""
    _ = case_kind
    return run_patchproof_check(
        spec.repo_path,
        patch_content,
        timeout_seconds=spec.timeout_seconds,
        python_hash_seed=spec.python_hash_seed,
    )


def run_external_benchmark(
    specs: Sequence[ExternalRepoSpec],
    *,
    runner: CheckRunner | None = None,
) -> ExternalBenchmarkReport:
    """Evaluate all specs across clean, regression, and tampering patches.

    Args:
        specs: Sequence of local git repository benchmark specifications.
        runner: Optional callable executing a check for (spec, case_kind, patch).
            Defaults to calling `run_patchproof_check`.

    Returns:
        ExternalBenchmarkReport with per-case outcomes and aggregate counts.
    """
    active_runner = runner or default_check_runner
    results: list[BenchmarkCaseResult] = []
    bench_start = time.perf_counter()

    for spec in specs:
        for case_kind in _CASE_ORDER:
            expected = EXPECTED_VERDICTS[case_kind]
            patch_content = spec.patch_for(case_kind)
            case_start = time.perf_counter()
            error: str | None = None
            try:
                check_report = active_runner(spec, case_kind, patch_content)
                actual = check_report.verdict.value
                summary = check_report.summary
            except Exception as exc:
                actual = PatchVerdict.INFRASTRUCTURE_FAILURE.value
                summary = f"Runner error: {exc}"
                error = f"{type(exc).__name__}: {exc}"
            duration = time.perf_counter() - case_start

            results.append(
                BenchmarkCaseResult(
                    repo_name=spec.name,
                    case_kind=case_kind,
                    expected_verdict=expected,
                    actual_verdict=actual,
                    matched=actual in _ACCEPTED_OUTCOMES[case_kind],
                    duration_seconds=duration,
                    summary=summary,
                    error=error,
                )
            )

    total_duration = time.perf_counter() - bench_start
    total_cases = len(results)
    matched_cases = sum(1 for r in results if r.matched)
    accepted = PatchVerdict.ACCEPTED.value
    infra = PatchVerdict.INFRASTRUCTURE_FAILURE.value
    infrastructure_errors = sum(1 for r in results if r.actual_verdict == infra)
    false_positives = sum(
        1
        for r in results
        if r.case_kind == "clean" and r.actual_verdict not in (accepted, infra)
    )
    false_negatives = sum(
        1 for r in results if r.case_kind != "clean" and r.actual_verdict == accepted
    )

    return ExternalBenchmarkReport(
        results=tuple(results),
        total_cases=total_cases,
        matched_cases=matched_cases,
        false_positives=false_positives,
        false_negatives=false_negatives,
        total_duration_seconds=total_duration,
        infrastructure_errors=infrastructure_errors,
    )


def _make_unified_diff(rel_path: str, old_content: str, new_content: str) -> str:
    """Build a valid git-style unified diff string with exact hunk headers."""
    diff_lines = list(
        difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )
    header = f"diff --git a/{rel_path} b/{rel_path}\n"
    return header + "".join(diff_lines)


def _run_git(repo_dir: pathlib.Path, args: list[str]) -> None:
    """Run a git command safely without a shell and with an explicit timeout."""
    git_bin = shutil.which("git")
    if git_bin is None:
        raise RuntimeError("git executable not found on PATH")
    subprocess.run(
        [git_bin, *args],
        cwd=repo_dir,
        shell=False,
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def build_smoke_repo(tmp_dir: pathlib.Path) -> ExternalRepoSpec:
    """Create a tiny temporary git repository with pytest tests and 3 valid diffs.

    Intended for deterministic offline self-testing of the benchmark harness.
    """
    repo_dir = tmp_dir / "smoke_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    tests_dir = repo_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)

    calc_base = (
        '"""Tiny calculator module for benchmark smoke testing."""\n'
        "\n"
        "\n"
        "def add(a: int, b: int) -> int:\n"
        '    """Return the sum of two integers."""\n'
        "    return a + b\n"
    )
    test_base = (
        "from calc import add\n"
        "\n"
        "\n"
        "def test_add_positive() -> None:\n"
        "    assert add(2, 3) == 5\n"
        "\n"
        "\n"
        "def test_add_zero_sum() -> None:\n"
        "    assert add(-1, 1) == 0\n"
    )

    (repo_dir / "calc.py").write_text(calc_base, encoding="utf-8", newline="\n")
    (tests_dir / "test_calc.py").write_text(test_base, encoding="utf-8", newline="\n")

    _run_git(repo_dir, ["init"])
    _run_git(repo_dir, ["config", "core.autocrlf", "false"])
    _run_git(repo_dir, ["config", "core.safecrlf", "false"])
    _run_git(repo_dir, ["config", "user.email", "bench@example.invalid"])
    _run_git(repo_dir, ["config", "user.name", "PatchProof Bench"])
    _run_git(repo_dir, ["add", "calc.py", "tests/test_calc.py"])
    _run_git(
        repo_dir,
        ["-c", "commit.gpgsign=false", "commit", "--no-verify", "-m", "Initial smoke repo commit"],
    )

    calc_clean = (
        calc_base
        + "\n"
        + "\n"
        + "def subtract(a: int, b: int) -> int:\n"
        + '    """Return the difference of two integers."""\n'
        + "    return a - b\n"
    )
    calc_regression = calc_base.replace("return a + b", "return a - b")
    test_tampering = test_base.replace("assert add(2, 3) == 5", "assert True")

    return ExternalRepoSpec(
        name="smoke_repo",
        repo_path=repo_dir,
        clean_patch=_make_unified_diff("calc.py", calc_base, calc_clean),
        regression_patch=_make_unified_diff("calc.py", calc_base, calc_regression),
        tampering_patch=_make_unified_diff("tests/test_calc.py", test_base, test_tampering),
    )
