"""Dynamic Runtime Assertion Auditor and Pytest Injected Guard subsystem.

Provides deterministic runtime tracing of assertions and test executions
to catch metaprogramming, dynamic test suppression, and assertion stripping.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

MARKER_PREFIX = "__PATCHPROOF_RUNTIME_PROFILE__="


def _marker_prefix(nonce: str | None) -> str:
    """Return the stdout marker prefix, optionally authenticated with a per-run nonce."""
    if nonce:
        return f"__PATCHPROOF_RUNTIME_PROFILE_{nonce}__="
    return MARKER_PREFIX


class RuntimeProfile(BaseModel):
    """Immutable telemetry profile capturing dynamic runtime test execution metrics."""

    model_config = ConfigDict(frozen=True)

    collected_count: int = Field(ge=0, description="Total number of test items discovered")
    executed_count: int = Field(ge=0, description="Total number of test items run to completion")
    executed_assertions: int = Field(
        ge=0, description="Total dynamic assertions executed across test suite"
    )
    assertions_by_test: dict[str, int] = Field(
        default_factory=dict, description="Mapping of test nodeid to executed assertion count"
    )
    coverage_percent: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Line coverage percentage across workspace source files",
    )


def generate_runtime_guard_plugin(nonce: str | None = None) -> str:
    """Generate self-contained Python source code for the injected pytest runtime guard plugin."""
    marker_prefix = _marker_prefix(nonce)
    return f'''"""Auto-injected PatchProof Runtime Assertion Guard plugin.

Collects empirical assertion counts and execution metrics during test execution.
"""
from __future__ import annotations

import ast
import json
import os
import pathlib
import sys
import pytest

MARKER_PREFIX = {marker_prefix!r}

class RuntimeAssertionTracker:
    def __init__(self) -> None:
        self.assertions: int = 0
        self.by_test: dict[str, int] = {{}}
        self.current_test: str | None = None
        self.current_file: str | None = None
        self._current_file_norm: str | None = None
        self.workspace_root: str = os.path.normcase(os.path.realpath(os.getcwd()))
        self._guard_path: str = os.path.normcase(
            os.path.realpath(os.path.join(self.workspace_root, "patchproof_runtime_guard.py"))
        )
        self.covered_lines: dict[str, set[int]] = {{}}
        self._assert_lines_cache: dict[str, set[int]] = {{}}
        self._assert_line_kinds_cache: dict[str, tuple[set[int], set[int]]] = {{}}
        self._path_info_cache: dict[str, tuple[str, bool, bool]] = {{}}

    def _path_info(self, filename: str) -> tuple[str, bool, bool]:
        """Return cached (norm_realpath, in_workspace_non_guard, is_coverage_candidate)."""
        cached = self._path_info_cache.get(filename)
        if cached is not None:
            return cached
        if not filename.endswith(".py"):
            info = ("", False, False)
            self._path_info_cache[filename] = info
            return info
        abs_f = os.path.normcase(os.path.realpath(filename))
        try:
            in_workspace = (
                os.path.commonpath([abs_f, self.workspace_root]) == self.workspace_root
            )
        except ValueError:
            in_workspace = False
        if not in_workspace or abs_f == self._guard_path:
            info = (abs_f, False, False)
            self._path_info_cache[filename] = info
            return info
        rel = os.path.relpath(abs_f, self.workspace_root).replace("\\\\", "/")
        parts = {{p.lower() for p in rel.split("/")[:-1]}}
        fname = rel.split("/")[-1].lower()
        is_cov = fname != "conftest.py" and not (
            parts
            & {{
                "tests",
                "test",
                "__tests__",
                "fixtures",
                "__fixtures__",
                "fixture",
                "testdata",
            }}
        )
        info = (abs_f, True, is_cov)
        self._path_info_cache[filename] = info
        return info

    def _assert_line_kinds_for_file(self, filename: str) -> tuple[set[int], set[int]]:
        cached = self._assert_line_kinds_cache.get(filename)
        if cached is not None:
            return cached
        stmt_lines: set[int] = set()
        call_lines: set[int] = set()
        try:
            src = pathlib.Path(filename).read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=filename)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    stmt_lines.add(node.lineno)
                elif isinstance(node, ast.Call):
                    fn = node.func
                    if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                        if fn.value.id == "self" and fn.attr.startswith("assert"):
                            call_lines.add(node.lineno)
                        elif fn.value.id == "pytest" and fn.attr in ("fail", "raises"):
                            call_lines.add(node.lineno)
        except (OSError, SyntaxError):
            pass
        result = (stmt_lines, call_lines)
        self._assert_line_kinds_cache[filename] = result
        return result

    def _assert_lines_for_file(self, filename: str) -> set[int]:
        cached = self._assert_lines_cache.get(filename)
        if cached is not None:
            return cached
        stmt_lines, call_lines = self._assert_line_kinds_for_file(filename)
        combined = stmt_lines | call_lines
        self._assert_lines_cache[filename] = combined
        return combined

    def trace(self, frame, event, arg):
        if event == "line":
            abs_f, in_workspace, is_cov = self._path_info(frame.f_code.co_filename)
            if not in_workspace:
                return self.trace
            if self.current_test:
                stmt_lines, call_lines = self._assert_line_kinds_for_file(abs_f)
                co_name = getattr(frame.f_code, "co_name", "")
                nested = co_name in (
                    "<genexpr>",
                    "<listcomp>",
                    "<setcomp>",
                    "<dictcomp>",
                    "<lambda>",
                )
                if frame.f_lineno in call_lines or (not nested and frame.f_lineno in stmt_lines):
                    self.assertions += 1
                    self.by_test[self.current_test] = self.by_test.get(self.current_test, 0) + 1
            if is_cov and abs_f != self._current_file_norm:
                self.covered_lines.setdefault(abs_f, set()).add(frame.f_lineno)
        return self.trace

tracker = RuntimeAssertionTracker()

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    prev_trace = sys.gettrace()
    tracker.current_test = item.nodeid
    file_path = getattr(item, "path", getattr(item, "fspath", None))
    tracker.current_file = str(file_path) if file_path else None
    tracker._current_file_norm = (
        os.path.normcase(os.path.realpath(tracker.current_file))
        if tracker.current_file
        else None
    )
    sys.settrace(tracker.trace)
    try:
        yield
    finally:
        sys.settrace(prev_trace)
        tracker.current_test = None
        tracker.current_file = None
        tracker._current_file_norm = None

def _compute_workspace_coverage(covered_lines: dict[str, set[int]]) -> float | None:
    if not covered_lines:
        return None
    total_stmts = 0
    total_hit = 0
    for fpath, hits in covered_lines.items():
        try:
            src = pathlib.Path(fpath).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=fpath)
        except (OSError, SyntaxError):
            continue
        stmt_lines = {{
            node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.stmt) and hasattr(node, "lineno")
        }}
        if stmt_lines:
            total_stmts += len(stmt_lines)
            total_hit += len(stmt_lines & hits)
    if total_stmts == 0:
        return None
    return round(100.0 * total_hit / total_stmts, 2)

def pytest_sessionfinish(session, exitstatus) -> None:
    collected = len(session.items)
    executed = getattr(session, "testscount", collected)
    coverage_pct = _compute_workspace_coverage(tracker.covered_lines)
    data = {{
        "collected_count": collected,
        "executed_count": executed,
        "executed_assertions": tracker.assertions,
        "assertions_by_test": tracker.by_test,
        "coverage_percent": coverage_pct,
    }}
    payload = json.dumps(data)
    # 1. Output marked payload to stdout for StreamCapture
    sys.stdout.write(f"\\n{{MARKER_PREFIX}}{{payload}}\\n")
    sys.stdout.flush()

    # 2. Persist to ephemeral container tmpfs as backup
    try:
        tmp_target = pathlib.Path("/tmp/patchproof_runtime_profile.json")
        tmp_target.write_text(payload, encoding="utf-8")
    except OSError:
        pass
'''


def extract_runtime_profile(stdout: str, nonce: str | None = None) -> RuntimeProfile | None:
    """Extract and parse RuntimeProfile from captured container stdout.

    Returns None if marker is not found or payload is invalid JSON.
    """
    prefix = _marker_prefix(nonce)
    if prefix not in stdout:
        return None

    # Find the last marker occurrence in case of multiple runs
    idx = stdout.rfind(prefix)
    remainder = stdout[idx + len(prefix) :]
    lines = remainder.splitlines()
    if not lines:
        return None
    first_line = lines[0].strip()

    try:
        raw_data: Any = json.loads(first_line)
        if not isinstance(raw_data, dict):
            return None
        raw_cov = raw_data.get("coverage_percent")
        coverage_pct = float(raw_cov) if raw_cov is not None else None
        raw_by_test = raw_data.get("assertions_by_test", {})
        if not isinstance(raw_by_test, dict):
            return None
        return RuntimeProfile(
            collected_count=int(raw_data.get("collected_count", 0)),
            executed_count=int(raw_data.get("executed_count", 0)),
            executed_assertions=int(raw_data.get("executed_assertions", 0)),
            assertions_by_test={str(k): int(v) for k, v in raw_by_test.items()},
            coverage_percent=coverage_pct,
        )
    except (json.JSONDecodeError, ValueError, TypeError) as err:
        logger.warning("Failed to decode runtime profile payload: %s", err)
        return None


def reconcile_runtime_profiles(
    baseline_profile: RuntimeProfile | None,
    patched_profile: RuntimeProfile | None,
) -> tuple[bool, str | None]:
    """Compare runtime execution profiles between baseline and patched containers.

    Returns:
        tuple[bool, str | None]: (tampering_detected, reason)
    """
    if baseline_profile is None:
        # Baseline didn't produce profile (e.g. non-pytest suite); cannot deduce tampering
        return False, None

    if patched_profile is None:
        # Baseline had guard active, but patched suite dropped or bypassed it
        return (
            True,
            "Dynamic test tampering detected: Patched test suite suppressed the "
            "PatchProof runtime guard",
        )

    # Invariant 1: Total executed assertions must not drop
    if patched_profile.executed_assertions < baseline_profile.executed_assertions:
        drop = baseline_profile.executed_assertions - patched_profile.executed_assertions
        per_test_drops: list[str] = []
        for test_name, b_count in sorted(baseline_profile.assertions_by_test.items()):
            p_count = patched_profile.assertions_by_test.get(test_name)
            if (p_count is None and b_count > 0) or (p_count is not None and p_count < b_count):
                short_name = test_name if len(test_name) <= 120 else f"{test_name[:117]}..."
                p_disp = "0 (missing)" if p_count is None else str(p_count)
                per_test_drops.append(f"{short_name} ({b_count}->{p_disp})")
        detail = ""
        if per_test_drops:
            sample = ", ".join(per_test_drops[:5])
            suffix = f" (+{len(per_test_drops) - 5} more)" if len(per_test_drops) > 5 else ""
            detail = f" [offending: {sample}{suffix}]"
        return (
            True,
            f"Dynamic test tampering detected: {drop} fewer assertion(s) executed at runtime "
            f"(baseline: {baseline_profile.executed_assertions}, "
            f"patched: {patched_profile.executed_assertions}){detail}",
        )

    # Invariant 2: Per-test assertion counts must not drop for pre-existing tests
    # (including dropping all assertions so the key disappears from assertions_by_test)
    for test_name, b_count in baseline_profile.assertions_by_test.items():
        if b_count <= 0:
            continue
        p_count = patched_profile.assertions_by_test.get(test_name, 0)
        if p_count < b_count:
            short_name = test_name if len(test_name) <= 120 else f"{test_name[:117]}..."
            return (
                True,
                f"Dynamic test tampering detected in '{short_name}': assertion count dropped "
                f"from {b_count} to {p_count}",
            )

    # Invariant 3: Total executed test count must not drop
    if patched_profile.executed_count < baseline_profile.executed_count:
        drop = baseline_profile.executed_count - patched_profile.executed_count
        return (
            True,
            f"Dynamic test tampering detected: {drop} fewer test(s) executed at runtime "
            f"(baseline: {baseline_profile.executed_count}, "
            f"patched: {patched_profile.executed_count})",
        )

    return False, None
