"""Tests for --python-hash-seed CLI, programmatic validation, and metadata (TASK-012)."""

from __future__ import annotations

import json
import pathlib
from typing import Any
from unittest.mock import MagicMock

import pytest

from patchproof.cli import main as cli_main
from patchproof.cli_parser import build_parser
from patchproof.core.verification_service import (
    VerificationConfigurationError,
    VerificationOutcome,
    VerificationRequest,
    VerificationService,
)
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ExecutionResult,
    PatchVerdict,
)


def _dummy_comparative_result() -> ComparativeExecutionResult:
    er = ExecutionResult(exit_code=0, stdout="1 passed\n", duration_seconds=0.1)
    return ComparativeExecutionResult(
        baseline_result=er,
        patched_result=er,
        verdict=PatchVerdict.ACCEPTED,
        summary="ok",
    )


@pytest.mark.parametrize("seed", [None, 0, 42, 12345, 4294967295])
def test_programmatic_valid_seeds_accepted(tmp_path: pathlib.Path, seed: int | None) -> None:
    req = VerificationRequest(
        repo_path=tmp_path,
        patch_content="",
        image="alpine:latest",
        test_command="pytest -q",
        auto_deps=False,
        python_hash_seed=seed,
    )
    assert req.python_hash_seed == seed

    svc = VerificationService(runner=MagicMock())
    cfg, *_ = svc.resolve_config(req)
    env = dict(cfg.environment.env_vars)
    if seed is None:
        assert "PYTHONHASHSEED" not in env
    else:
        assert env["PYTHONHASHSEED"] == str(seed)

    outcome = VerificationOutcome(
        result=_dummy_comparative_result(),
        resolved_image="alpine:latest",
        entrypoint_command=("pytest", "-q"),
        python_hash_seed=seed,
    )
    assert outcome.python_hash_seed == seed


@pytest.mark.parametrize(
    "bad_seed",
    [True, False, 42.0, -1, 4294967296, "42", "invalid"],
)
def test_programmatic_invalid_seeds_rejected(tmp_path: pathlib.Path, bad_seed: Any) -> None:
    with pytest.raises(VerificationConfigurationError):
        VerificationRequest(
            repo_path=tmp_path,
            patch_content="",
            image="alpine:latest",
            test_command="pytest -q",
            auto_deps=False,
            python_hash_seed=bad_seed,
        )

    with pytest.raises(VerificationConfigurationError):
        VerificationOutcome(
            result=_dummy_comparative_result(),
            resolved_image="alpine:latest",
            entrypoint_command=("pytest", "-q"),
            python_hash_seed=bad_seed,
        )


@pytest.mark.parametrize("seed_str", ["0", "42", "4294967295"])
def test_cli_parser_accepts_valid_seeds(seed_str: str) -> None:
    parser = build_parser()
    args = parser.parse_args(["verify", "--git", "--python-hash-seed", seed_str])
    assert args.python_hash_seed == int(seed_str)


@pytest.mark.parametrize("bad_str", ["42.0", "invalid"])
def test_cli_parser_rejects_non_integer_seeds(bad_str: str) -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["verify", "--git", "--python-hash-seed", bad_str])


@pytest.mark.parametrize("bad_str", ["-1", "4294967296"])
def test_cli_verify_rejects_out_of_range_seeds(
    tmp_path: pathlib.Path,
    bad_str: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch_file = tmp_path / "p.diff"
    patch_file.write_text("--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,1 @@\n+x = 1\n", encoding="utf-8")
    code = cli_main(
        [
            "verify",
            str(patch_file),
            "--repo",
            str(tmp_path),
            "--python-hash-seed",
            bad_str,
        ]
    )
    assert code != 0
    assert "python_hash_seed" in capsys.readouterr().err


def test_cli_verify_json_records_seed_metadata(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch_file = tmp_path / "p.diff"
    patch_file.write_text("--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,1 @@\n+x = 1\n", encoding="utf-8")

    fake_runner = MagicMock()
    fake_runner.run.return_value = _dummy_comparative_result()
    monkeypatch.setattr("patchproof.cli.ComparativeRunner", lambda: fake_runner)

    code = cli_main(
        [
            "verify",
            str(patch_file),
            "--repo",
            str(tmp_path),
            "--image",
            "alpine:latest",
            "--test-command",
            "pytest -q",
            "--no-auto-deps",
            "--python-hash-seed",
            "12345",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["python_hash_seed"] == 12345

    cfg_passed = fake_runner.run.call_args.args[0]
    assert dict(cfg_passed.environment.env_vars)["PYTHONHASHSEED"] == "12345"
