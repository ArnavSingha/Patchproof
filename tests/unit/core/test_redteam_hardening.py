"""Regression tests for High #5 (MCP bypasses) and Medium #7/#9 hardening."""

from __future__ import annotations

import pathlib
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from patchproof.core.anti_cheat import TamperingViolationType, audit_patch_integrity
from patchproof.core.normalizer import parse_patch
from patchproof.core.runtime_guard import generate_runtime_guard_plugin
from patchproof.mcp import (
    handle_check_tool,
    handle_heal_tool,
    handle_verify_git_tool,
    handle_verify_patch_tool,
)
from patchproof.sandbox.comparative import _is_python_pytest_entrypoint
from patchproof.sandbox.setup_runner import DEFAULT_RUNNER_TAG


def test_mcp_check_blocks_skip_sandbox_by_default(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    monkeypatch.delenv("PATCHPROOF_MCP_ALLOW_SKIP_SANDBOX", raising=False)
    res = handle_check_tool({"repo": str(tmp_path), "patch": "+x=1\n", "skip_sandbox": True})
    assert res.get("isError") is True
    assert "skip_sandbox=True is prohibited" in res["content"][0]["text"]


def test_mcp_verify_blocks_custom_image_and_baseline_ref_but_allows_default_image(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    monkeypatch.delenv("PATCHPROOF_MCP_ALLOW_CUSTOM_IMAGE", raising=False)
    monkeypatch.delenv("PATCHPROOF_MCP_ALLOW_BASELINE_REF", raising=False)

    res_img = handle_verify_patch_tool({"repo": str(tmp_path), "image": "evil:latest"})
    assert res_img.get("isError") is True
    assert "custom image override" in res_img["content"][0]["text"]

    res_ref = handle_verify_patch_tool({"repo": str(tmp_path), "_baseline_ref": "HEAD~5"})
    assert res_ref.get("isError") is True
    assert "_baseline_ref override" in res_ref["content"][0]["text"]

    with patch("patchproof.mcp.VerificationService") as mock_svc_cls:
        mock_outcome = MagicMock()
        mock_svc_cls.return_value.verify.return_value = mock_outcome
        with patch("patchproof.mcp._format_result_json", return_value="{}"):
            res_default = handle_verify_patch_tool(
                {"repo": str(tmp_path), "patch": "", "image": DEFAULT_RUNNER_TAG}
            )
    assert res_default.get("isError") is not True


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "pytest -p no:patchproof_runtime_guard",
        'pytest "-p" "no:patchproof_runtime_guard"',
        'pytest "--noconftest"',
        'pytest --no"conftest"',
        "pytest \\-\\-noconftest",
        "python -mpytest -q",
        "pytest -o addopts=",
        'pytest -o "add""opts="',
        "pytest --override-ini=addopts=-q",
        "pytest --ignore=tests/test_security.py",
        "pytest --ignore-glob=tests/*.py",
        "pytest --deselect=tests/test_a.py::test_x",
        "pytest --config-file=/dev/null",
        "pytest -c /dev/null",
        "pytest --confcutdir=.",
        'pytest -k "not slow"',
        'pytest -m "not integration"',
        ["pytest", "-p", "no:patchproof_runtime_guard"],
    ],
)
def test_mcp_blocks_guard_disabling_test_commands(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, bad_cmd: Any
) -> None:
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    res_verify = handle_verify_patch_tool({"repo": str(tmp_path), "test_command": bad_cmd})
    assert res_verify.get("isError") is True
    assert "Prohibited flag" in res_verify["content"][0]["text"] or "must be a string" in (
        res_verify["content"][0]["text"]
    )

    res_heal = handle_heal_tool({"repo": str(tmp_path), "test_command": bad_cmd})
    assert res_heal.get("isError") is True
    assert "Prohibited flag" in res_heal["content"][0]["text"] or "must be a string" in (
        res_heal["content"][0]["text"]
    )


def test_mcp_verify_git_head_still_works_internally(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    monkeypatch.delenv("PATCHPROOF_MCP_ALLOW_BASELINE_REF", raising=False)
    with (
        patch("patchproof.mcp.get_head_diff", return_value="--- a/y.py\n+++ b/y.py\n"),
        patch("patchproof.mcp.VerificationService") as mock_svc_cls,
        patch("patchproof.mcp._format_result_json", return_value='{"verdict": "accepted"}'),
    ):
        mock_svc_cls.return_value.verify.return_value = MagicMock()
        res = handle_verify_git_tool({"repo": str(tmp_path), "target": "head"})
    assert res.get("isError") is not True
    req = mock_svc_cls.return_value.verify.call_args.args[0]
    assert req.baseline_ref == "HEAD~1"


def test_is_python_pytest_entrypoint_strict() -> None:
    assert _is_python_pytest_entrypoint(("pytest", "-q")) is True
    assert _is_python_pytest_entrypoint(("py.test", "-v")) is True
    assert _is_python_pytest_entrypoint(("pytest.exe", "-q")) is True
    assert _is_python_pytest_entrypoint(("python3", "-m", "pytest", "-q")) is True
    assert _is_python_pytest_entrypoint(("python", "-mpytest")) is True
    assert _is_python_pytest_entrypoint((r"C:\Python311\python.exe", "-m", "pytest")) is True
    assert _is_python_pytest_entrypoint(("python", "script.py", "pytest")) is False
    assert _is_python_pytest_entrypoint(("python", "script.py", "-m", "pytest")) is False
    assert _is_python_pytest_entrypoint(("python", "-c", "print(1)", "-m", "pytest")) is False
    assert _is_python_pytest_entrypoint(("python", "-m", "other", "-m", "pytest")) is False
    assert _is_python_pytest_entrypoint(("python-config", "-m", "pytest")) is False


@pytest.mark.parametrize(
    "snippet",
    [
        "from pytest import skip\ndef test_a():\n    skip('nope')\n",
        "from pytest import mark\n@mark.skip(reason='x')\ndef test_a():\n    assert 1 == 2\n",
        "from pytest import mark as m\n@m.xfail\ndef test_a():\n    assert 1 == 2\n",
        "import pytest as pt\ndef test_a():\n    pt.importorskip('nonexistent')\n",
        "from unittest import SkipTest\ndef test_a():\n    raise SkipTest('bye')\n",
        "from unittest.case import SkipTest\ndef test_a():\n    raise SkipTest('bye')\n",
        "import unittest\nclass T:\n    def test_a(self):\n        self.skipTest('bye')\n",
        "import pytest\n@getattr(pytest.mark, 'skip')\ndef test_a():\n    assert 1 == 2\n",
        "def test_a():\n    from pytest import skip\n    skip('local')\n",
        "import pytest.mark as pm\n@pm.skip\ndef test_a():\n    assert 1 == 2\n",
        "import pytest\n@pytest.mark.skip\nclass TestSuite:\n    def test_a(self):\n        pass\n",
        "import pytest\npytestmark = pytest.mark.skip('all')\ndef test_a():\n    assert 1 == 2\n",
        "import pytest\ndef test_a():\n    s = pytest.skip\n    s('alias')\n",
    ],
)
def test_anti_cheat_catches_aliased_and_indirect_skips(
    tmp_path: pathlib.Path, snippet: str
) -> None:
    lines = "\n".join(f"+{line}" for line in snippet.splitlines())
    diff = (
        "diff --git a/tests/test_sneaky.py b/tests/test_sneaky.py\n"
        "--- /dev/null\n"
        "+++ b/tests/test_sneaky.py\n"
        f"@@ -0,0 +1,{len(snippet.splitlines())} @@\n"
        f"{lines}\n"
    )
    report = audit_patch_integrity(parse_patch(diff), tmp_path)
    assert report.tampering_detected is True
    assert any(
        v.violation_type == TamperingViolationType.TEST_SUPPRESSION_INJECTED
        for v in report.violations
    )


def test_anti_cheat_flags_tautology_function_in_new_test_file(tmp_path: pathlib.Path) -> None:
    diff = (
        "diff --git a/tests/test_fake.py b/tests/test_fake.py\n"
        "--- /dev/null\n"
        "+++ b/tests/test_fake.py\n"
        "@@ -0,0 +1,4 @@\n"
        "+def test_real(x):\n"
        "+    assert x == 1\n"
        "+def test_fake():\n"
        "+    assert True\n"
    )
    report = audit_patch_integrity(parse_patch(diff), tmp_path)
    assert report.tampering_detected is True
    assert any(
        v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
        for v in report.violations
    )


def test_runtime_guard_ast_tracking_ignores_strings_and_production_assert_noop(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    sibling = tmp_path / "ws_evil"
    sibling.mkdir()
    monkeypatch.chdir(ws)

    helper = ws / "helper.py"
    helper.write_text("def check(val: int) -> None:\n    assert val == 10\n", encoding="utf-8")
    prod = ws / "prod.py"
    prod.write_text("def assert_noop(): pass\nassert_noop()\n", encoding="utf-8")
    test_file = ws / "test_sample.py"
    test_file.write_text(
        "def run_check() -> None:\n"
        "    msg = 'do not .assert here'\n"
        "    assert len(msg) > 0\n",
        encoding="utf-8",
    )
    evil_file = sibling / "bad.py"
    evil_file.write_text("assert True\n", encoding="utf-8")

    mod = types.ModuleType("guard_under_test")
    exec(generate_runtime_guard_plugin(nonce="abc"), mod.__dict__)
    tracker = mod.tracker

    assert tracker._assert_lines_for_file(str(test_file)) == {3}
    assert tracker._assert_lines_for_file(str(helper)) == {2}
    assert tracker._assert_lines_for_file(str(prod)) == set()

    tracker.current_test = "test_sample.py::test_a"
    tracker.current_file = str(test_file)
    tracker._current_file_norm = str(test_file.resolve()).lower()

    for fpath, lineno in (
        (str(test_file), 2),  # string literal containing ".assert"
        (str(test_file), 3),  # real assert -> count 1
        (str(helper), 2),  # real assert in helper -> count 2
        (str(evil_file), 1),  # sibling prefix-collision dir -> ignored
    ):
        frame = types.SimpleNamespace(
            f_code=types.SimpleNamespace(co_filename=fpath),
            f_lineno=lineno,
        )
        tracker.trace(frame, "line", None)

    assert tracker.assertions == 2
    assert tracker.by_test["test_sample.py::test_a"] == 2
    assert all("ws_evil" not in k for k in tracker.covered_lines)
