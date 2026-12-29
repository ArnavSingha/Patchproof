"""Unit tests for unified `patchproof check` trust-gate service and CLI handler."""

from __future__ import annotations

import json
import pathlib
from unittest.mock import MagicMock

import pytest

from patchproof.cli import ExitCode, main
from patchproof.core.check_service import (
    run_patchproof_check,
    scan_added_lines_for_secrets,
)
from patchproof.core.verification_service import VerificationOutcome
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ExecutionResult,
    PatchVerdict,
)


def _mock_outcome(verdict: PatchVerdict, summary: str = "ok") -> VerificationOutcome:
    return VerificationOutcome(
        result=ComparativeExecutionResult(
            baseline_result=ExecutionResult(exit_code=0, duration_seconds=0.5),
            patched_result=ExecutionResult(exit_code=0, duration_seconds=0.6),
            verdict=verdict,
            summary=summary,
            test_tampering_detected=(verdict == PatchVerdict.SUSPICIOUS),
        ),
        resolved_image="patchproof-runner-python:3.11",
        entrypoint_command=("pytest", "-v"),
        sliced_test_count=2,
        slice_duration_ms=12.5,
    )


def test_secret_scan_flags_added_lines_only() -> None:
    fake_tok = "ghp_" + "A" * 40
    patch = (
        "--- a/config.py\n"
        "+++ b/config.py\n"
        "@@ -1,2 +1,2 @@\n"
        f'-OLD = "{fake_tok}"\n'
        '+NEW = "safe_placeholder"\n'
    )
    assert scan_added_lines_for_secrets(patch) == ()

    bad_patch = (
        "--- a/config.py\n"
        "+++ b/config.py\n"
        "@@ -1,1 +1,2 @@\n"
        " X = 1\n"
        f'+TOKEN = "{fake_tok}"\n'
    )
    findings = scan_added_lines_for_secrets(bad_patch)
    assert len(findings) == 1
    assert findings[0].gate == "secrets"
    assert findings[0].path == "config.py"


def test_check_short_circuits_on_secret_hit(tmp_path: pathlib.Path) -> None:
    fake_key = "AKIA" + "1234567890ABCDEF"
    patch = (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1,2 @@\n"
        " A = 1\n"
        f'+AWS_KEY = "{fake_key}"\n'
    )
    svc = MagicMock()
    report = run_patchproof_check(
        tmp_path,
        patch,
        service=svc,
        run_lint=False,
        run_mypy=False,
    )
    assert report.verdict == PatchVerdict.REJECTED
    assert report.findings[0].gate == "secrets"
    svc.verify.assert_not_called()


def test_check_diff_scoped_ruff_ignores_untouched_legacy_file(tmp_path: pathlib.Path) -> None:
    # Untouched legacy file with unused import
    (tmp_path / "legacy.py").write_text("import os\n", encoding="utf-8")
    # Clean modified file
    (tmp_path / "clean.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    patch = (
        "--- a/clean.py\n"
        "+++ b/clean.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def ok() -> int:\n"
        "-    return 0\n"
        "+    return 1\n"
    )
    svc = MagicMock()
    svc.verify.return_value = _mock_outcome(PatchVerdict.ACCEPTED, "Clean")

    report = run_patchproof_check(
        tmp_path,
        patch,
        service=svc,
        run_mypy=False,
    )
    assert report.verdict == PatchVerdict.ACCEPTED
    assert "ruff" in report.gates_run
    assert "sandbox" in report.gates_run
    assert report.findings == ()

    # Now introduce a lint error in the changed file
    (tmp_path / "dirty.py").write_text("import sys\n", encoding="utf-8")
    dirty_patch = (
        "--- /dev/null\n"
        "+++ b/dirty.py\n"
        "@@ -0,0 +1 @@\n"
        "+import sys\n"
    )
    bad_report = run_patchproof_check(
        tmp_path,
        dirty_patch,
        service=svc,
        run_mypy=False,
    )
    assert bad_report.verdict == PatchVerdict.REJECTED
    assert any(f.gate == "ruff" and f.path == "dirty.py" for f in bad_report.findings)


def test_check_propagates_suspicious_verdict(tmp_path: pathlib.Path) -> None:
    (tmp_path / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    patch = (
        "--- a/mod.py\n"
        "+++ b/mod.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 0\n"
        "+VALUE = 1\n"
    )
    svc = MagicMock()
    svc.verify.return_value = _mock_outcome(PatchVerdict.SUSPICIOUS, "Tampering detected")

    report = run_patchproof_check(
        tmp_path,
        patch,
        service=svc,
        run_lint=False,
        run_mypy=False,
    )
    assert report.verdict == PatchVerdict.SUSPICIOUS
    assert report.verification is not None
    assert report.to_dict()["verification"]["test_tampering_detected"] is True


def test_cli_check_staged_json_and_clean_exit(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import patchproof.cli as cli_mod

    fake_tok = "ghp_" + "Z" * 40
    bad_patch = (
        "--- a/s.py\n"
        "+++ b/s.py\n"
        "@@ -0,0 +1 @@\n"
        f'+T = "{fake_tok}"\n'
    )
    monkeypatch.setattr(cli_mod, "get_staged_diff", lambda _repo: bad_patch)

    code = main(["check", "--staged", "--repo", str(tmp_path), "--no-lint", "--no-mypy", "--json"])
    assert code == ExitCode.REJECTED
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "rejected"
    assert payload["findings"][0]["gate"] == "secrets"
