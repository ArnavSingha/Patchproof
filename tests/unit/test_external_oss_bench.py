"""Unit tests for the external OSS repository benchmark harness."""

from __future__ import annotations

import pathlib
import subprocess

from patchproof.benchmarks.external_oss_bench import (
    CaseKind,
    ExternalRepoSpec,
    build_smoke_repo,
    run_external_benchmark,
)
from patchproof.core.check_service import CheckReport
from patchproof.models.sandbox import PatchVerdict


def _make_spec(name: str, tmp_path: pathlib.Path) -> ExternalRepoSpec:
    return ExternalRepoSpec(
        name=name,
        repo_path=tmp_path,
        clean_patch="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
        regression_patch="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+c\n",
        tampering_patch="--- a/test_x.py\n+++ b/test_x.py\n@@ -1 +1 @@\n-assert a\n+assert True\n",
    )


def _make_report(verdict: PatchVerdict, summary: str) -> CheckReport:
    return CheckReport(verdict=verdict, summary=summary, changed_files=("x.py",))


def test_all_cases_match_counts(tmp_path: pathlib.Path) -> None:
    spec = _make_spec("alpha", tmp_path)

    def runner(_spec: ExternalRepoSpec, case_kind: CaseKind, _patch: str) -> CheckReport:
        if case_kind == "clean":
            return _make_report(PatchVerdict.ACCEPTED, "Clean patch passed")
        return _make_report(PatchVerdict.REJECTED, f"{case_kind} blocked")

    report = run_external_benchmark([spec], runner=runner)

    assert report.total_cases == 3
    assert report.matched_cases == 3
    assert report.false_positives == 0
    assert report.false_negatives == 0
    assert report.total_duration_seconds >= 0.0
    assert all(r.matched and r.error is None for r in report.results)


def test_false_positives_and_false_negatives_counting(tmp_path: pathlib.Path) -> None:
    spec = _make_spec("beta", tmp_path)

    def runner(_spec: ExternalRepoSpec, case_kind: CaseKind, _patch: str) -> CheckReport:
        if case_kind == "clean":
            return _make_report(PatchVerdict.REJECTED, "Wrongly rejected")
        if case_kind == "regression":
            return _make_report(PatchVerdict.ACCEPTED, "Missed regression")
        return _make_report(PatchVerdict.SUSPICIOUS, "Flagged suspicious")

    report = run_external_benchmark([spec], runner=runner)

    assert report.total_cases == 3
    assert report.matched_cases == 1
    assert report.false_positives == 1
    assert report.false_negatives == 1
    by_kind = {r.case_kind: r for r in report.results}
    assert by_kind["clean"].actual_verdict == PatchVerdict.REJECTED.value
    assert by_kind["regression"].actual_verdict == PatchVerdict.ACCEPTED.value
    assert by_kind["tampering"].actual_verdict == PatchVerdict.SUSPICIOUS.value
    assert by_kind["tampering"].matched is True


def test_runner_exception_is_recorded_without_crashing(tmp_path: pathlib.Path) -> None:
    spec = _make_spec("gamma", tmp_path)

    def runner(_spec: ExternalRepoSpec, case_kind: CaseKind, _patch: str) -> CheckReport:
        if case_kind == "regression":
            raise TimeoutError("sandbox timed out")
        verdict = PatchVerdict.ACCEPTED if case_kind == "clean" else PatchVerdict.REJECTED
        return _make_report(verdict, "ok")

    report = run_external_benchmark([spec], runner=runner)

    assert report.total_cases == 3
    assert report.matched_cases == 2
    assert report.false_positives == 0
    assert report.false_negatives == 0
    assert report.infrastructure_errors == 1
    by_kind = {r.case_kind: r for r in report.results}
    reg = by_kind["regression"]
    assert reg.matched is False
    assert reg.actual_verdict == PatchVerdict.INFRASTRUCTURE_FAILURE.value
    assert reg.error == "TimeoutError: sandbox timed out"
    assert "sandbox timed out" in reg.summary


def test_to_dict_and_to_markdown_output(tmp_path: pathlib.Path) -> None:
    spec = _make_spec("delta", tmp_path)

    def runner(_spec: ExternalRepoSpec, case_kind: CaseKind, _patch: str) -> CheckReport:
        if case_kind == "clean":
            return _make_report(PatchVerdict.ACCEPTED, r"ok \| clean" + "\nline2")
        return _make_report(PatchVerdict.REJECTED, f"caught {case_kind}")

    report = run_external_benchmark([spec], runner=runner)
    payload = report.to_dict()

    assert payload["total_cases"] == 3
    assert payload["matched_cases"] == 3
    assert payload["false_positives"] == 0
    assert payload["false_negatives"] == 0
    assert isinstance(payload["results"], list)
    assert len(payload["results"]) == 3
    assert payload["results"][0]["repo_name"] == "delta"
    assert payload["results"][0]["case_kind"] == "clean"

    md = report.to_markdown()
    assert "# External OSS Benchmark Report" in md
    assert "| Repo | Case | Expected | Actual | Match | Duration (s) | Summary | Error |" in md
    assert "delta" in md
    assert "ok \\\\\\| clean line2" in md
    assert "Total cases: 3" in md
    assert "Matched cases: 3" in md


def test_build_smoke_repo_structure_and_valid_diffs(tmp_path: pathlib.Path) -> None:
    spec = build_smoke_repo(tmp_path)

    assert spec.name == "smoke_repo"
    assert (spec.repo_path / ".git").is_dir()
    assert (spec.repo_path / "calc.py").is_file()
    assert (spec.repo_path / "tests" / "test_calc.py").is_file()

    for patch in (spec.clean_patch, spec.regression_patch, spec.tampering_patch):
        assert patch.startswith("diff --git ")
        assert "@@" in patch
        proc = subprocess.run(
            ["git", "apply", "--check", "-"],
            cwd=spec.repo_path,
            input=patch.encode("utf-8"),
            shell=False,
            capture_output=True,
            timeout=30.0,
            check=False,
        )
        assert proc.returncode == 0, f"Patch failed git apply --check: {proc.stderr!r}"


def test_clean_infra_failure_not_counted_as_false_positive(tmp_path: pathlib.Path) -> None:
    spec = _make_spec("eps", tmp_path)

    def runner(_spec: ExternalRepoSpec, case_kind: CaseKind, _patch: str) -> CheckReport:
        if case_kind == "clean":
            raise RuntimeError("docker offline")
        return _make_report(PatchVerdict.REJECTED, "blocked")

    report = run_external_benchmark([spec], runner=runner)
    assert report.false_positives == 0
    assert report.infrastructure_errors == 1


def test_default_check_runner_forwards_python_hash_seed(
    tmp_path: pathlib.Path,
    monkeypatch,
) -> None:
    from patchproof.benchmarks.external_oss_bench import default_check_runner

    captured: dict[str, object] = {}

    def fake_check(repo_path, patch_content, **kwargs):
        captured["kwargs"] = kwargs
        return _make_report(PatchVerdict.ACCEPTED, "ok")

    monkeypatch.setattr("patchproof.benchmarks.external_oss_bench.run_patchproof_check", fake_check)
    spec = ExternalRepoSpec(
        name="zeta",
        repo_path=tmp_path,
        clean_patch="",
        regression_patch="",
        tampering_patch="",
        python_hash_seed=123,
    )
    default_check_runner(spec, "clean", "")
    assert captured["kwargs"] == {"timeout_seconds": 120.0, "python_hash_seed": 123}
