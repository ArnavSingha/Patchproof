"""Unit tests for PatchProof built-in Model Context Protocol (MCP) server."""

from __future__ import annotations

import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest

from patchproof import __version__
from patchproof.mcp import (
    MCPServer,
    handle_check_tool,
    handle_doctor_tool,
    handle_verify_git_tool,
    handle_verify_patch_tool,
)
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ExecutionResult,
    PatchVerdict,
    TestCaseResult,
    TestOutcome,
    TestRunReport,
)


def make_mock_result(
    verdict: PatchVerdict = PatchVerdict.ACCEPTED,
    summary: str = "Verification passed",
) -> ComparativeExecutionResult:
    """Helper to create dummy execution result."""
    pass_case = TestCaseResult(name="test_clean", outcome=TestOutcome.PASS, duration_seconds=0.1)
    test_cases = (pass_case,) if verdict == PatchVerdict.ACCEPTED else ()
    exec_res = ExecutionResult(
        exit_code=0 if verdict == PatchVerdict.ACCEPTED else 1,
        duration_seconds=1.0,
        test_report=TestRunReport(
            test_cases=test_cases,
            exit_code=0,
            duration_seconds=1.0,
            total_collected=len(test_cases) or 1,
        ),
    )
    return ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=verdict,
        summary=summary,
        introduced_regressions_count=0,
        resolved_defects_count=0,
        suppressed_tests_count=0,
        pre_existing_failures_count=0,
        test_comparisons=(),
    )


class TestMCPServerProtocol:
    """Test JSON-RPC 2.0 lifecycle and message handling."""

    def test_initialize_handshake(self) -> None:
        server = MCPServer()
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }
        res = server.process_request(req)
        assert res is not None
        assert res["id"] == 1
        assert "result" in res
        assert res["result"]["serverInfo"]["name"] == "patchproof"
        assert res["result"]["serverInfo"]["version"] == __version__
        assert "tools" in res["result"]["capabilities"]

    def test_tools_list(self) -> None:
        server = MCPServer()
        req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }
        res = server.process_request(req)
        assert res is not None
        assert res["id"] == 2
        tools = res["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        assert "patchproof_verify_patch" in tool_names
        assert "patchproof_verify_git" in tool_names
        assert "patchproof_doctor" in tool_names
        assert "patchproof_check" in tool_names

    def test_unknown_method_returns_error(self) -> None:
        server = MCPServer()
        req = {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "nonexistent/method",
            "params": {},
        }
        res = server.process_request(req)
        assert res is not None
        assert res["id"] == 99
        assert "error" in res
        assert res["error"]["code"] == -32601


class TestMCPTools:
    """Test individual MCP tool handlers."""

    @patch("patchproof.mcp.ComparativeRunner")
    def test_verify_patch_tool_success(
        self,
        mock_runner_cls: MagicMock,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        monkeypatch.setenv("PATCHPROOF_HMAC_SECRET", "mcp-test-secret")
        mock_runner = MagicMock()
        mock_runner.run.return_value = make_mock_result(verdict=PatchVerdict.ACCEPTED)
        mock_runner_cls.return_value = mock_runner

        args = {
            "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
            "repo": str(tmp_path),
            "test_command": "pytest -q",
        }
        res = handle_verify_patch_tool(args)
        assert "content" in res
        data = json.loads(res["content"][0]["text"])
        assert data["verdict"] == "accepted"
        assert "ai_feedback" in data
        assert "proof_certificate" in data


    @patch("patchproof.mcp.ComparativeRunner")
    def test_verify_patch_tool_without_credentials_reports_unsigned(
        self,
        mock_runner_cls: MagicMock,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        monkeypatch.delenv("PATCHPROOF_PRIVATE_KEY_PEM", raising=False)
        monkeypatch.delenv("PATCHPROOF_PRIVATE_KEY_PATH", raising=False)
        monkeypatch.delenv("PATCHPROOF_HMAC_SECRET", raising=False)
        mock_runner = MagicMock()
        mock_runner.run.return_value = make_mock_result(verdict=PatchVerdict.ACCEPTED)
        mock_runner_cls.return_value = mock_runner

        res = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(tmp_path),
                "test_command": "pytest -q",
            }
        )
        data = json.loads(res["content"][0]["text"])
        assert data["verdict"] == "accepted"
        assert "proof_certificate" not in data
        assert data["certificate_status"] == "unsigned_no_credentials"

    @patch("patchproof.mcp.get_uncommitted_diff")
    @patch("patchproof.mcp.ComparativeRunner")
    def test_verify_git_tool_uncommitted(
        self,
        mock_runner_cls: MagicMock,
        mock_get_diff: MagicMock,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        monkeypatch.setenv("PATCHPROOF_HMAC_SECRET", "mcp-test-secret")
        mock_get_diff.return_value = "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\n+b\n"
        mock_runner = MagicMock()
        mock_runner.run.return_value = make_mock_result(verdict=PatchVerdict.ACCEPTED)
        mock_runner_cls.return_value = mock_runner

        args = {"repo": str(tmp_path), "target": "uncommitted"}
        res = handle_verify_git_tool(args)
        assert "content" in res
        data = json.loads(res["content"][0]["text"])
        assert data["verdict"] == "accepted"
        assert "ai_feedback" in data
        assert "proof_certificate" in data

    @patch("patchproof.mcp.SystemDoctor")
    def test_doctor_tool(self, mock_doctor_cls: MagicMock) -> None:
        mock_doc = MagicMock()
        mock_check = MagicMock()
        mock_check.passed = True
        mock_check.name = "Docker CLI"
        mock_check.details = "Available"
        mock_check.remediation = ""
        mock_doc.run_all_checks.return_value = [mock_check]
        mock_doctor_cls.return_value = mock_doc

        res = handle_doctor_tool({})
        assert "content" in res
        data = json.loads(res["content"][0]["text"])
        assert data["all_passed"] is True

    def test_verify_patch_rejects_path_outside_allowed_root(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        allowed_dir = tmp_path / "allowed"
        allowed_dir.mkdir()
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(allowed_dir))

        res = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(outside_dir),
            }
        )
        assert res.get("isError") is True
        assert "outside allowed workspace root" in res["content"][0]["text"]

    def test_verify_patch_rejects_allow_test_edits(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        res = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(tmp_path),
                "allow_test_edits": True,
            }
        )
        assert res.get("isError") is True
        assert "allow_test_edits=True" in res["content"][0]["text"]

    def test_verify_patch_rejects_excessive_timeout(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        res = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(tmp_path),
                "timeout": 999.0,
            }
        )
        assert res.get("isError") is True
        assert "Timeout" in res["content"][0]["text"]

    @patch("patchproof.mcp.get_head_diff")
    @patch("patchproof.mcp.ComparativeRunner")
    def test_verify_git_head_uses_head_tilde_1_baseline(
        self,
        mock_runner_cls: MagicMock,
        mock_head_diff: MagicMock,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
        mock_head_diff.return_value = "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\n+b\n"
        mock_runner = MagicMock()
        mock_runner.run.return_value = make_mock_result(verdict=PatchVerdict.ACCEPTED)
        mock_runner_cls.return_value = mock_runner

        res = handle_verify_git_tool({"repo": str(tmp_path), "target": "head"})
        assert res.get("isError") is not True
        mock_runner.run.assert_called_once()
        assert mock_runner.run.call_args.kwargs["baseline_ref"] == "HEAD~1"

    def test_heal_rejects_outside_repo_excessive_timeout_and_iterations(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from patchproof.mcp import handle_heal_tool

        allowed = tmp_path / "allowed"
        allowed.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(allowed))

        res_outside = handle_heal_tool({"repo": str(outside), "patch": "diff"})
        assert res_outside.get("isError") is True

        res_timeout = handle_heal_tool({"repo": str(allowed), "patch": "diff", "timeout": 9999.0})
        assert res_timeout.get("isError") is True

        res_iter = handle_heal_tool({"repo": str(allowed), "patch": "diff", "max_iterations": 999})
        assert res_iter.get("isError") is True

        res_edits = handle_heal_tool(
            {"repo": str(allowed), "patch": "diff", "allow_test_edits": True}
        )
        assert res_edits.get("isError") is True

    def test_verify_patch_rejects_nan_coverage_and_bad_baseline_ref(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))

        res_nan = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(tmp_path),
                "coverage_tolerance": float("nan"),
            }
        )
        assert res_nan.get("isError") is True

        res_ref = handle_verify_patch_tool(
            {
                "patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
                "repo": str(tmp_path),
                "_baseline_ref": "--exec=id",
            }
        )
        assert res_ref.get("isError") is True

    def test_process_request_handles_non_dict_payloads_safely(self) -> None:
        server = MCPServer()
        bad_payloads: list[object] = [[], None, 123, "hello"]
        for bad_req in bad_payloads:
            res = server.process_request(bad_req)  # type: ignore[arg-type]
            assert res is not None
            assert res["error"]["code"] == -32600

        res_params = server.process_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []}
        )
        assert res_params is not None
        assert res_params["error"]["code"] == -32602

        res_args = server.process_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "patchproof_doctor", "arguments": []},
            }
        )
        assert res_args is not None
        assert res_args["error"]["code"] == -32602


def test_verify_git_tool_rejects_invalid_target(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """handle_verify_git_tool must reject targets outside ('uncommitted', 'head')."""
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    res = handle_verify_git_tool({"repo": str(tmp_path), "target": "evil-ref"})
    assert res.get("isError") is True
    assert "Invalid target" in res["content"][0]["text"]


def test_check_tool_rejects_allow_test_edits_invalid_target_and_outside_repo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """handle_check_tool must reject allow_test_edits, bad targets, and outside repos."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(allowed))

    res_edits = handle_check_tool(
        {"repo": str(allowed), "patch": "diff", "allow_test_edits": True}
    )
    assert res_edits.get("isError") is True

    res_target = handle_check_tool({"repo": str(allowed), "target": "evil-ref"})
    assert res_target.get("isError") is True
    assert "Invalid target" in res_target["content"][0]["text"]

    res_outside = handle_check_tool({"repo": str(outside), "patch": "diff"})
    assert res_outside.get("isError") is True


def test_check_tool_detects_secret_and_passes_clean_patch_skip_sandbox(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """handle_check_tool runs static gates cleanly and short-circuits on secret leaks."""
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOWED_ROOT", str(tmp_path))
    monkeypatch.setenv("PATCHPROOF_MCP_ALLOW_SKIP_SANDBOX", "1")
    fake_tok = "ghp_" + "Q" * 40
    bad_patch = (
        "--- /dev/null\n"
        "+++ b/secret.py\n"
        "@@ -0,0 +1 @@\n"
        f'+TOKEN = "{fake_tok}"\n'
    )
    res_bad = handle_check_tool(
        {
            "repo": str(tmp_path),
            "patch": bad_patch,
            "run_lint": False,
            "run_mypy": False,
            "skip_sandbox": True,
        }
    )
    assert res_bad.get("isError") is not True
    bad_data = json.loads(res_bad["content"][0]["text"])
    assert bad_data["verdict"] == "rejected"
    assert bad_data["findings"][0]["gate"] == "secrets"

    clean_patch = (
        "--- /dev/null\n"
        "+++ b/ok.py\n"
        "@@ -0,0 +1 @@\n"
        "+VALUE = 1\n"
    )
    res_ok = handle_check_tool(
        {
            "repo": str(tmp_path),
            "patch": clean_patch,
            "run_lint": False,
            "run_mypy": False,
            "skip_sandbox": True,
        }
    )
    assert res_ok.get("isError") is not True
    ok_data = json.loads(res_ok["content"][0]["text"])
    assert ok_data["verdict"] == "accepted"
    assert "sandbox" in ok_data["gates_skipped"]
