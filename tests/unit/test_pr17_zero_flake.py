"""Regression tests for PR 17 zero-flake check/guard and cert fail-fast fixes."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

from patchproof import cli as cli_mod
from patchproof.cli.commands_check import handle_check
from patchproof.cli_parser import build_parser
from patchproof.core.check_service import CheckReport, run_patchproof_check
from patchproof.core.runtime_guard import generate_runtime_guard_plugin
from patchproof.models.sandbox import PatchVerdict


def test_check_parser_accepts_python_hash_seed() -> None:
    parser = build_parser()
    args = parser.parse_args(["check", "--staged", "--python-hash-seed", "42"])
    assert args.python_hash_seed == 42


def test_run_patchproof_check_forwards_python_hash_seed(tmp_path: pathlib.Path) -> None:
    captured: list[int | None] = []

    class _FakeService:
        def verify(self, request):
            captured.append(request.python_hash_seed)
            raise RuntimeError("stop-after-capture")

    patch = (
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    try:
        run_patchproof_check(
            tmp_path,
            patch,
            service=_FakeService(),  # type: ignore[arg-type]
            run_lint=False,
            run_mypy=False,
            python_hash_seed=7,
        )
    except RuntimeError as err:
        assert str(err) == "stop-after-capture"

    assert captured == [7]


def test_handle_check_cert_fails_fast_before_running_gates(
    tmp_path: pathlib.Path,
    monkeypatch,
) -> None:
    patch_file = tmp_path / "p.diff"
    patch_file.write_text(
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n",
        encoding="utf-8",
    )
    called = False

    def _boom(*args, **kwargs):
        nonlocal called
        called = True
        return CheckReport(verdict=PatchVerdict.ACCEPTED, summary="ok", changed_files=("a.py",))

    monkeypatch.setattr("patchproof.cli.commands_check.run_patchproof_check", _boom)
    monkeypatch.delenv("PATCHPROOF_HMAC_SECRET", raising=False)

    parser = build_parser()
    args_skip = parser.parse_args(
        ["check", str(patch_file), "--repo", str(tmp_path), "--cert", "c.json", "--skip-sandbox"]
    )
    assert handle_check(args_skip, cli_mod) == int(cli_mod.ExitCode.CLI_ERROR)
    assert called is False

    args_nosecret = parser.parse_args(
        ["check", str(patch_file), "--repo", str(tmp_path), "--cert", "c.json"]
    )
    assert handle_check(args_nosecret, cli_mod) == int(cli_mod.ExitCode.CLI_ERROR)
    assert called is False


def test_runtime_guard_ignores_genexpr_frames_across_hash_seeds(tmp_path: pathlib.Path) -> None:
    guard_src = generate_runtime_guard_plugin(nonce="testnonce")
    guard_path = tmp_path / "patchproof_runtime_guard.py"
    guard_path.write_text(guard_src, encoding="utf-8")

    test_file = tmp_path / "test_sample.py"
    test_file.write_text(
        "def test_set_any():\n"
        "    mods = ('.', '..parent', 'os')\n"
        "    expected = {'.', '.sibling', '..parent'}\n"
        "    assert any(m in mods for m in expected)\n"
        "    assert 'os' in mods\n",
        encoding="utf-8",
    )

    counts: set[int] = set()
    for seed in range(1, 7):
        env = {
            **os.environ,
            "PYTHONHASHSEED": str(seed),
            "PYTHONPATH": str(tmp_path),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        res = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "patchproof_runtime_guard",
                str(test_file),
            ],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        for line in res.stdout.splitlines():
            if "testnonce" in line:
                payload = json.loads(line.split("=", 1)[1])
                counts.add(payload["executed_assertions"])
    assert counts == {2}


def test_run_patchproof_check_rejects_invalid_python_hash_seed_even_skip_sandbox(
    tmp_path: pathlib.Path,
) -> None:
    import pytest

    from patchproof.core.verification_service import VerificationConfigurationError

    patch = (
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    with pytest.raises(VerificationConfigurationError):
        run_patchproof_check(
            tmp_path,
            patch,
            run_lint=False,
            run_mypy=False,
            skip_sandbox=True,
            python_hash_seed=-1,
        )
