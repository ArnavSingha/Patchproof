"""Unit tests for polyglot test output parsers (Go, Cargo, Node.js) and parser selection."""

from __future__ import annotations

import json
import pathlib
from unittest.mock import MagicMock, patch

from patchproof.models.sandbox import ContainerConfig, ExecutionResult, PatchVerdict
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.parser import PytestOutputParser
from patchproof.sandbox.polyglot_parsers import (
    CargoTestOutputParser,
    GoTestOutputParser,
    NodeTestOutputParser,
    select_parser,
)


class TestGoTestOutputParser:
    """Verify Go verbose and JSON test output parsing."""

    def test_parses_verbose_pass_fail_skip(self) -> None:
        stdout = (
            "=== RUN   TestAdd\n"
            "--- PASS: TestAdd (0.01s)\n"
            "=== RUN   TestSub\n"
            "--- FAIL: TestSub (0.02s)\n"
            "=== RUN   TestLegacy\n"
            "--- SKIP: TestLegacy (0.00s)\n"
            "FAIL\n"
        )
        report = GoTestOutputParser().parse(stdout, exit_code=1, duration_seconds=0.5)
        assert report.total_collected == 3
        assert report.passed_count == 1
        assert report.failed_count == 1
        assert report.skipped_count == 1
        assert report.collection_failed is False

    def test_parses_json_events(self) -> None:
        events = [
            {"Action": "run", "Package": "example/math", "Test": "TestAdd"},
            {"Action": "pass", "Package": "example/math", "Test": "TestAdd", "Elapsed": 0.01},
            {"Action": "fail", "Package": "example/math", "Test": "TestSub", "Elapsed": 0.02},
            {"Action": "skip", "Package": "example/math", "Test": "TestSkip", "Elapsed": 0.0},
        ]
        stdout = "\n".join(json.dumps(e) for e in events)
        report = GoTestOutputParser().parse(stdout, exit_code=1)
        assert report.total_collected == 3
        assert report.test_map["example/math::TestAdd"].outcome.value == "pass"
        assert report.test_map["example/math::TestSub"].outcome.value == "fail"
        assert report.test_map["example/math::TestSkip"].outcome.value == "skipped"

    def test_detects_go_build_failure(self) -> None:
        stderr = "FAIL\texample/math [build failed]\n./math.go:10:2: undefined: missingFunc\n"
        report = GoTestOutputParser().parse("", stderr=stderr, exit_code=2)
        assert report.collection_failed is True
        assert report.collection_error is not None


class TestCargoTestOutputParser:
    """Verify Rust cargo test output parsing."""

    def test_parses_ok_failed_ignored(self) -> None:
        stdout = (
            "running 3 tests\n"
            "test math::tests::test_add ... ok\n"
            "test math::tests::test_sub ... FAILED\n"
            "test math::tests::test_slow ... ignored\n"
            "test result: FAILED. 1 passed; 1 failed; 1 ignored\n"
        )
        report = CargoTestOutputParser().parse(stdout, exit_code=101)
        assert report.total_collected == 3
        assert report.passed_count == 1
        assert report.failed_count == 1
        assert report.skipped_count == 1
        assert report.collection_failed is False

    def test_detects_cargo_compile_failure(self) -> None:
        stderr = "error[E0425]: cannot find value `x` in this scope\nerror: could not compile `app`"
        report = CargoTestOutputParser().parse("", stderr=stderr, exit_code=101)
        assert report.collection_failed is True
        assert report.collection_error is not None


class TestNodeTestOutputParser:
    """Verify Node.js (Jest/Vitest and TAP) output parsing."""

    def test_parses_jest_vitest_checkmarks(self) -> None:
        stdout = (
            " PASS  src/math.test.js\n"
            "  ✓ adds numbers (2 ms)\n"
            "  ✕ subtracts numbers (5 ms)\n"
            "  ○ skipped test\n"
        )
        report = NodeTestOutputParser().parse(stdout, exit_code=1)
        assert report.total_collected == 3
        assert report.passed_count == 1
        assert report.failed_count == 1
        assert report.skipped_count == 1

    def test_parses_node_tap_output(self) -> None:
        stdout = (
            "TAP version 13\n"
            "ok 1 - adds numbers\n"
            "not ok 2 - subtracts numbers\n"
            "ok 3 - pending feature # SKIP\n"
        )
        report = NodeTestOutputParser().parse(stdout, exit_code=1)
        assert report.total_collected == 3
        assert report.passed_count == 1
        assert report.failed_count == 1
        assert report.skipped_count == 1

    def test_detects_syntax_error_collection_failure(self) -> None:
        stderr = "SyntaxError: Unexpected token '}'\n"
        report = NodeTestOutputParser().parse("", stderr=stderr, exit_code=1)
        assert report.collection_failed is True


class TestSelectParserAndComparativeIntegration:
    """Verify select_parser() routing and ComparativeRunner polyglot classification."""

    def test_select_parser_routes_by_entrypoint(self) -> None:
        assert isinstance(select_parser(("go", "test", "-v", "./...")), GoTestOutputParser)
        assert isinstance(select_parser(("cargo", "test")), CargoTestOutputParser)
        assert isinstance(select_parser(("npm", "test")), NodeTestOutputParser)
        assert isinstance(select_parser(("npx", "vitest", "run")), NodeTestOutputParser)
        assert isinstance(select_parser(("pytest", "-q")), PytestOutputParser)
        assert isinstance(select_parser(()), PytestOutputParser)

    def test_comparative_runner_rejects_go_regression(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "go.mod").write_text("module example/math\n\ngo 1.22\n", encoding="utf-8")
        (tmp_path / "math.go").write_text("package math\nfunc Sub(a, b int) int { return a - b }\n")

        mock_runner = MagicMock()
        mock_runner.run.side_effect = [
            ExecutionResult(
                exit_code=0,
                stdout="--- PASS: TestSub (0.00s)\nPASS\n",
                duration_seconds=0.1,
            ),
            ExecutionResult(
                exit_code=1,
                stdout="--- FAIL: TestSub (0.00s)\nFAIL\n",
                duration_seconds=0.1,
            ),
        ]

        config = ContainerConfig(
            host_repo_path=str(tmp_path),
            image="golang:1.22",
            entrypoint_command=("go", "test", "-v", "./..."),
        )
        patch_str = (
            "diff --git a/math.go b/math.go\n"
            "--- a/math.go\n"
            "+++ b/math.go\n"
            "@@ -1,2 +1,2 @@\n"
            " package math\n"
            "-func Sub(a, b int) int { return a - b }\n"
            "+func Sub(a, b int) int { return a + b }\n"
        )

        engine = ComparativeRunner(runner=mock_runner)
        with patch("patchproof.sandbox.comparative.is_git_repository", return_value=False):
            result = engine.run(config=config, patch=patch_str)

        assert result.verdict == PatchVerdict.REJECTED
        assert result.introduced_regressions_count == 1
