"""Polyglot test output parsers for Go, Rust (Cargo), Node.js, and Python (Pytest)."""

from __future__ import annotations

import json
import pathlib
import re
from typing import ClassVar, Protocol

from patchproof.models.sandbox import TestCaseResult, TestOutcome, TestRunReport
from patchproof.sandbox.parser import PytestOutputParser

_GO_VERBOSE_RE = re.compile(
    r"^---\s+(?P<outcome>PASS|FAIL|SKIP):\s+(?P<name>\S+)"
    r"(?:\s+\((?P<duration>\d+(?:\.\d+)?)s\))?"
)
_GO_BUILD_ERROR_SIGNATURES = (
    "[build failed]",
    "[setup failed]",
    "cannot find package",
    "undefined:",
)

_CARGO_TEST_RE = re.compile(
    r"^test\s+(?P<name>\S+)\s+\.\.\.\s+(?P<outcome>ok|FAILED|ignored)\s*$"
)
_CARGO_BUILD_ERROR_SIGNATURES = (
    "could not compile",
    "error[e",
)

_NODE_CHECKMARK_RE = re.compile(
    r"^\s*(?P<symbol>[✓✔✕\u00d7✖○↓])\s+(?P<name>.+?)(?:\s+\(\d+(?:\.\d+)?\s*(?:ms|s)\))?\s*$"
)
_NODE_TAP_RE = re.compile(
    r"^(?P<status>ok|not ok)\s+\d+\s+-\s+(?P<name>.+?)(?:\s+#\s*(?P<directive>SKIP|TODO).*)?$",
    re.IGNORECASE,
)
_NODE_COLLECTION_ERROR_SIGNATURES = (
    "syntaxerror:",
    "cannot find module",
    "test suite failed to run",
)

_NODE_EXECUTABLES = frozenset(
    {"npm", "npx", "yarn", "pnpm", "node", "jest", "vitest", "bun"}
)


class TestOutputParser(Protocol):
    """Protocol implemented by all language-specific test output parsers."""

    def parse(
        self,
        stdout: str,
        stderr: str = "",
        exit_code: int = 0,
        duration_seconds: float = 0.0,
    ) -> TestRunReport:
        """Parse raw container stdout/stderr streams into a TestRunReport."""
        ...


def _detect_error_signature(
    combined_text: str,
    signatures: tuple[str, ...],
) -> tuple[bool, str | None]:
    lower_text = combined_text.lower()
    for sig in signatures:
        if sig in lower_text:
            for line in combined_text.splitlines():
                if sig in line.lower():
                    return True, line.strip()[:300]
            return True, f"Build/collection error matching '{sig}'"
    return False, None


class GoTestOutputParser:
    """Parser for `go test -v` and `go test -json` output streams."""

    _OUTCOME_MAP: ClassVar[dict[str, TestOutcome]] = {
        "PASS": TestOutcome.PASS,
        "FAIL": TestOutcome.FAIL,
        "SKIP": TestOutcome.SKIPPED,
        "pass": TestOutcome.PASS,
        "fail": TestOutcome.FAIL,
        "skip": TestOutcome.SKIPPED,
    }

    def parse(
        self,
        stdout: str,
        stderr: str = "",
        exit_code: int = 0,
        duration_seconds: float = 0.0,
    ) -> TestRunReport:
        cases: dict[str, TestCaseResult] = {}

        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            if line.startswith("{"):
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    event = None
                if isinstance(event, dict):
                    action = str(event.get("Action", "")).lower()
                    test_name = event.get("Test")
                    if test_name and action in ("pass", "fail", "skip"):
                        pkg = str(event.get("Package", "")).strip()
                        full_name = f"{pkg}::{test_name}" if pkg else str(test_name)
                        elapsed = float(event.get("Elapsed") or 0.0)
                        cases[full_name] = TestCaseResult(
                            name=full_name,
                            outcome=self._OUTCOME_MAP[action],
                            duration_seconds=max(0.0, elapsed),
                        )
                    continue

            match = _GO_VERBOSE_RE.match(line)
            if match:
                name = match.group("name")
                outcome = self._OUTCOME_MAP[match.group("outcome")]
                dur_str = match.group("duration")
                dur = float(dur_str) if dur_str else 0.0
                cases[name] = TestCaseResult(
                    name=name,
                    outcome=outcome,
                    duration_seconds=max(0.0, dur),
                )

        combined = f"{stdout}\n{stderr}"
        collection_failed = False
        collection_error: str | None = None
        if exit_code != 0 and not cases:
            collection_failed, collection_error = _detect_error_signature(
                combined, _GO_BUILD_ERROR_SIGNATURES
            )

        results = tuple(cases.values())
        return TestRunReport(
            test_cases=results,
            exit_code=exit_code,
            duration_seconds=round(duration_seconds, 3),
            total_collected=len(results),
            collection_failed=collection_failed,
            collection_error=collection_error,
        )


class CargoTestOutputParser:
    """Parser for `cargo test` output streams."""

    _OUTCOME_MAP: ClassVar[dict[str, TestOutcome]] = {
        "ok": TestOutcome.PASS,
        "FAILED": TestOutcome.FAIL,
        "ignored": TestOutcome.SKIPPED,
    }

    def parse(
        self,
        stdout: str,
        stderr: str = "",
        exit_code: int = 0,
        duration_seconds: float = 0.0,
    ) -> TestRunReport:
        cases: dict[str, TestCaseResult] = {}

        for raw_line in stdout.splitlines():
            match = _CARGO_TEST_RE.match(raw_line.strip())
            if match:
                name = match.group("name")
                outcome = self._OUTCOME_MAP[match.group("outcome")]
                cases[name] = TestCaseResult(
                    name=name,
                    outcome=outcome,
                    duration_seconds=0.0,
                )

        combined = f"{stdout}\n{stderr}"
        collection_failed = False
        collection_error: str | None = None
        if exit_code != 0 and not cases:
            collection_failed, collection_error = _detect_error_signature(
                combined, _CARGO_BUILD_ERROR_SIGNATURES
            )

        results = tuple(cases.values())
        return TestRunReport(
            test_cases=results,
            exit_code=exit_code,
            duration_seconds=round(duration_seconds, 3),
            total_collected=len(results),
            collection_failed=collection_failed,
            collection_error=collection_error,
        )


class NodeTestOutputParser:
    """Parser for Node.js (Jest, Vitest, and `node --test` TAP) output streams."""

    def parse(
        self,
        stdout: str,
        stderr: str = "",
        exit_code: int = 0,
        duration_seconds: float = 0.0,
    ) -> TestRunReport:
        cases: dict[str, TestCaseResult] = {}

        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            check_match = _NODE_CHECKMARK_RE.match(line)
            if check_match:
                symbol = check_match.group("symbol")
                name = check_match.group("name").strip()
                if symbol in ("✓", "✔"):
                    outcome = TestOutcome.PASS
                elif symbol in ("✕", "\u00d7", "✖"):
                    outcome = TestOutcome.FAIL
                else:
                    outcome = TestOutcome.SKIPPED
                cases[name] = TestCaseResult(
                    name=name,
                    outcome=outcome,
                    duration_seconds=0.0,
                )
                continue

            tap_match = _NODE_TAP_RE.match(line)
            if tap_match:
                status = tap_match.group("status").lower()
                name = tap_match.group("name").strip()
                directive = (tap_match.group("directive") or "").upper()
                if directive == "SKIP":
                    outcome = TestOutcome.SKIPPED
                elif status == "ok":
                    outcome = TestOutcome.PASS
                else:
                    outcome = TestOutcome.FAIL
                cases[name] = TestCaseResult(
                    name=name,
                    outcome=outcome,
                    duration_seconds=0.0,
                )

        combined = f"{stdout}\n{stderr}"
        collection_failed = False
        collection_error: str | None = None
        if exit_code != 0 and not cases:
            collection_failed, collection_error = _detect_error_signature(
                combined, _NODE_COLLECTION_ERROR_SIGNATURES
            )

        results = tuple(cases.values())
        return TestRunReport(
            test_cases=results,
            exit_code=exit_code,
            duration_seconds=round(duration_seconds, 3),
            total_collected=len(results),
            collection_failed=collection_failed,
            collection_error=collection_error,
        )


def select_parser(entrypoint_command: tuple[str, ...]) -> TestOutputParser:
    """Select the appropriate TestOutputParser for the configured container entrypoint."""
    if not entrypoint_command:
        return PytestOutputParser()

    exe = pathlib.Path(entrypoint_command[0]).name.lower()
    if exe == "go":
        return GoTestOutputParser()
    if exe == "cargo":
        return CargoTestOutputParser()
    if exe in _NODE_EXECUTABLES:
        return NodeTestOutputParser()
    return PytestOutputParser()
