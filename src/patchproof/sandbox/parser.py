"""Structured test output parser for Pytest container execution results."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from patchproof.models.sandbox import (
    TestCaseResult,
    TestOutcome,
    TestRunReport,
)

VERBOSE_TEST_LINE_RE = re.compile(
    r"^(?P<name>\S+?::.*?)\s+(?P<outcome>PASSED|FAILED|SKIPPED|XFAIL|XPASS|ERROR)"
    r"(?:\s+\(.*?\))?(?:\s+\[\s*\d+%\])?\s*$"
)

SHORT_SUMMARY_LINE_RE = re.compile(
    r"^(?P<outcome>PASSED|FAILED|SKIPPED|XFAIL|XPASS|ERROR)\s+(?P<name>\S+?::.*?)(?:\s+-\s+(?P<msg>.*))?$"
)

SHORT_SUMMARY_SKIPPED_LINE_RE = re.compile(
    r"^SKIPPED\s+\[\d+\]\s+(?P<name>[^:]+:\d+)(?::\s+(?P<msg>.*))?$"
)

COLLECTION_ERROR_SIGNATURES = (
    "error collecting ",
    "error during collection",
    "errors during collection",
    "interrupted: 1 error during collection",
)

SUMMARY_FOOTER_RE = re.compile(
    r"^(?:=+\s+)?(?P<body>\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed)\b.*"
    r"in\s+\d+(?:\.\d+)?s)(?:\s+=+)?$"
)
SUMMARY_COUNT_RE = re.compile(
    r"\b(?P<count>\d+)\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed)\b"
)

OUTCOME_MAP: dict[str, TestOutcome] = {
    "PASSED": TestOutcome.PASS,
    "FAILED": TestOutcome.FAIL,
    "ERROR": TestOutcome.ERROR,
    "SKIPPED": TestOutcome.SKIPPED,
    "XFAIL": TestOutcome.XFAIL,
    "XPASS": TestOutcome.XPASS,
}


class PytestOutputParser:
    """Parses raw container stdout/stderr streams into structured TestRunReport models."""

    def parse(
        self,
        stdout: str,
        stderr: str = "",
        exit_code: int = 0,
        duration_seconds: float = 0.0,
        junit_xml: str | None = None,
    ) -> TestRunReport:
        """Parse pytest execution streams into an immutable TestRunReport."""
        combined_text = f"{stdout}\n{stderr}"
        collection_failed, collection_error = self._detect_collection_failure(combined_text)

        test_cases_map: dict[str, TestCaseResult] = {}
        failure_messages: dict[str, str] = self._extract_failure_messages(stdout)

        # 1. Parse individual test lines (verbose output)
        for line in stdout.splitlines():
            line_clean = line.strip()
            match = VERBOSE_TEST_LINE_RE.match(line_clean)
            if match:
                name = match.group("name")
                outcome_str = match.group("outcome")
                outcome = OUTCOME_MAP.get(outcome_str, TestOutcome.ERROR)
                msg = failure_messages.get(name)

                test_cases_map[name] = TestCaseResult(
                    name=name,
                    outcome=outcome,
                    duration_seconds=0.0,
                    failure_message=msg,
                )

        # 2. Parse short test summary info if present
        in_short_summary = False
        for line in stdout.splitlines():
            line_clean = line.strip()
            if "short test summary info" in line_clean:
                in_short_summary = True
                continue
            if in_short_summary and line_clean.startswith("==="):
                in_short_summary = False
                continue

            if in_short_summary:
                match = SHORT_SUMMARY_LINE_RE.match(line_clean)
                if match:
                    name = match.group("name")
                    outcome_str = match.group("outcome")
                    outcome = OUTCOME_MAP.get(outcome_str, TestOutcome.ERROR)
                    msg = match.group("msg") or failure_messages.get(name)

                    if name not in test_cases_map:
                        test_cases_map[name] = TestCaseResult(
                            name=name,
                            outcome=outcome,
                            duration_seconds=0.0,
                            failure_message=msg,
                        )
                    elif msg and not test_cases_map[name].failure_message:
                        test_cases_map[name] = TestCaseResult(
                            name=name,
                            outcome=test_cases_map[name].outcome,
                            duration_seconds=test_cases_map[name].duration_seconds,
                            failure_message=msg,
                        )
                else:
                    skip_match = SHORT_SUMMARY_SKIPPED_LINE_RE.match(line_clean)
                    if skip_match:
                        skip_name = skip_match.group("name").replace("\\", "/")
                        if skip_name not in test_cases_map:
                            test_cases_map[skip_name] = TestCaseResult(
                                name=skip_name,
                                outcome=TestOutcome.SKIPPED,
                                duration_seconds=0.0,
                                failure_message=skip_match.group("msg"),
                            )

        test_cases_tuple = tuple(test_cases_map.values())
        total_collected = len(test_cases_tuple)

        if not collection_failed:
            summary_total = self._extract_summary_total(stdout)
            if summary_total is not None and summary_total > total_collected:
                total_collected = summary_total

        if junit_xml is not None:
            junit_total = self._extract_junit_xml_total(junit_xml)
            if junit_total is not None and junit_total > total_collected:
                total_collected = junit_total

        return TestRunReport(
            test_cases=test_cases_tuple,
            exit_code=exit_code,
            duration_seconds=round(duration_seconds, 3),
            total_collected=total_collected,
            collection_failed=collection_failed,
            collection_error=collection_error,
        )

    @staticmethod
    def _extract_summary_total(stdout: str) -> int | None:
        """Extract total test outcome count from the final pytest summary footer line."""
        last_total: int | None = None
        for line in stdout.splitlines():
            match = SUMMARY_FOOTER_RE.match(line.strip())
            if match:
                body = match.group("body")
                total = sum(int(m.group("count")) for m in SUMMARY_COUNT_RE.finditer(body))
                last_total = total
        return last_total

    @staticmethod
    def _extract_junit_xml_total(junit_xml: str) -> int | None:
        """Count <testcase> elements from JUnit XML, rejecting DTD/entity declarations."""
        upper = junit_xml.upper()
        if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
            raise ValueError("Unsafe JUnit XML rejected: DTD/ENTITY declarations are prohibited")
        try:
            root = ET.fromstring(junit_xml)
        except ET.ParseError:
            return None
        return sum(1 for elem in root.iter() if elem.tag == "testcase")

    def _detect_collection_failure(self, text: str) -> tuple[bool, str | None]:
        """Detect whether test discovery failed during the run."""
        text_lower = text.lower()
        for sig in COLLECTION_ERROR_SIGNATURES:
            if sig in text_lower:
                # Extract collection error lines
                err_lines: list[str] = []
                capturing = False
                for line in text.splitlines():
                    if "error collecting" in line.lower() or "=== errors ===" in line.lower():
                        capturing = True
                    if capturing:
                        err_lines.append(line)
                        if len(err_lines) >= 30:
                            break
                error_snippet = "\n".join(err_lines) if err_lines else "Collection error detected"
                return True, error_snippet.strip()
        return False, None

    def _extract_failure_messages(self, stdout: str) -> dict[str, str]:
        """Extract failure traceback messages associated with test identifiers."""
        messages: dict[str, str] = {}
        lines = stdout.splitlines()
        current_test: str | None = None
        current_msg_lines: list[str] = []

        in_failures = False
        for line in lines:
            if "=== FAILURES ===" in line or "=== ERRORS ===" in line:
                in_failures = True
                continue
            if (
                in_failures
                and line.startswith("===")
                and "FAILURES" not in line
                and "ERRORS" not in line
            ):
                in_failures = False
                if current_test:
                    messages[current_test] = "\n".join(current_msg_lines).strip()
                break

            if in_failures:
                if line.startswith("___") and line.endswith("___"):
                    if current_test:
                        messages[current_test] = "\n".join(current_msg_lines).strip()
                        current_msg_lines = []
                    current_test = line.strip("_ ")
                elif current_test:
                    current_msg_lines.append(line)

        if current_test and current_msg_lines:
            messages[current_test] = "\n".join(current_msg_lines).strip()

        return messages
