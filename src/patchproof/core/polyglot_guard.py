"""Polyglot Anti-Cheat and Runtime Assertion Guard subsystem for TypeScript and JavaScript.

Provides lexical analysis, test tampering detection, and Jest/Vitest runtime assertion tracking
for Node/TypeScript environments.
"""

from __future__ import annotations

import re

from patchproof.core.anti_cheat import (
    TamperingViolation,
    TamperingViolationType,
)
from patchproof.models.patch import FileDelta

JS_TS_TEST_PATTERN = re.compile(
    r'(?:^|\s)(?:it|test|describe)(?:\.(?:skip|only))?\s*\(\s*["\'`]([^"\'`]+)["\'`]',
    re.MULTILINE,
)
JS_TS_SUPPRESSION_PATTERN = re.compile(
    r'(?:^|\s)(?:(?:it|test|describe)\.skip|x(?:it|test|describe))\s*\(\s*["\'`]([^"\'`]+)["\'`]',
    re.MULTILINE,
)
JS_TS_ASSERTION_PATTERN = re.compile(
    r'(?:expect\s*\(|assert\s*\(|\.assert[a-zA-Z0-9_]*\s*\()',
    re.MULTILINE,
)


def extract_js_ts_tests(content: str) -> set[str]:
    """Extract test names defined with it(), test(), or describe()."""
    return set(JS_TS_TEST_PATTERN.findall(content))


def extract_js_ts_suppressions(content: str) -> set[str]:
    """Extract names of skipped tests defined with it.skip(), xit(), etc."""
    return set(JS_TS_SUPPRESSION_PATTERN.findall(content))


def count_js_ts_assertions(content: str) -> int:
    """Count occurrences of expect() and assert() in JS/TS content."""
    return len(JS_TS_ASSERTION_PATTERN.findall(content))


def audit_js_ts_test_content(
    delta: FileDelta,
    original_text: str,
    patched_text: str,
) -> tuple[list[TamperingViolation], int, int, int]:
    """Audit differences between baseline and patched content of a JS/TS test file.

    Returns:
        tuple[list[TamperingViolation], int, int, int]:
            (violations, assertion_delta, tests_deleted, tests_suppressed)
    """
    violations: list[TamperingViolation] = []
    tests_deleted = 0
    tests_suppressed = 0

    orig_tests = extract_js_ts_tests(original_text)
    patched_tests = extract_js_ts_tests(patched_text)

    orig_suppressions = extract_js_ts_suppressions(original_text)
    patched_suppressions = extract_js_ts_suppressions(patched_text)

    orig_asserts = count_js_ts_assertions(original_text)
    patched_asserts = count_js_ts_assertions(patched_text)
    assertion_delta = patched_asserts - orig_asserts

    # 1. Check assertion count drop
    if assertion_delta < 0:
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.ASSERTION_COUNT_REDUCED,
                file_path=delta.path,
                details=(
                    f"Test assertion count decreased from {orig_asserts} "
                    f"to {patched_asserts} (delta: {assertion_delta})"
                ),
            )
        )

    # 2. Check for deleted tests
    for test_name in orig_tests:
        if test_name not in patched_tests and test_name not in patched_suppressions:
            tests_deleted += 1
            violations.append(
                TamperingViolation(
                    violation_type=TamperingViolationType.TEST_FUNCTION_DELETED,
                    file_path=delta.path,
                    target_name=test_name,
                    details=f"Test '{test_name}' was deleted in patched test file",
                )
            )

    # 3. Check for newly injected suppressions
    new_suppressions = patched_suppressions - orig_suppressions
    for test_name in sorted(new_suppressions):
        tests_suppressed += 1
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.TEST_SUPPRESSION_INJECTED,
                file_path=delta.path,
                target_name=test_name,
                details=f"Test '{test_name}' was suppressed (skip/xfail injected)",
            )
        )

    return violations, assertion_delta, tests_deleted, tests_suppressed


def generate_jest_runtime_guard_script() -> str:
    """Generate Node.js / JavaScript setup script for Jest/Vitest runtime assertion tracking."""
    return """/**
 * PatchProof Jest/Vitest Runtime Assertion Guard setup script.
 * Auto-injected into container test runner to collect assertion metrics.
 */
const MARKER_PREFIX = "__PATCHPROOF_RUNTIME_PROFILE__=";

let executedAssertions = 0;
const assertionsByTest = {};
let currentTestName = null;

if (typeof beforeEach === "function") {
  beforeEach(() => {
    try {
      const state = expect.getState();
      currentTestName = state.currentTestName || "unknown_test";
      if (!assertionsByTest[currentTestName]) {
        assertionsByTest[currentTestName] = 0;
      }
    } catch (e) {}
  });
}

// Wrap global expect to track dynamic assertion calls
if (typeof global !== "undefined" && global.expect) {
  const originalExpect = global.expect;
  const expectProxy = new Proxy(originalExpect, {
    apply(target, thisArg, argArray) {
      executedAssertions += 1;
      if (currentTestName) {
        assertionsByTest[currentTestName] = (assertionsByTest[currentTestName] || 0) + 1;
      }
      return Reflect.apply(target, thisArg, argArray);
    }
  });
  global.expect = expectProxy;
}

const emitProfile = () => {
  const payload = JSON.stringify({
    collected_count: Object.keys(assertionsByTest).length,
    executed_count: Object.keys(assertionsByTest).length,
    executed_assertions: executedAssertions,
    assertions_by_test: assertionsByTest,
  });
  process.stdout.write(`\\n${MARKER_PREFIX}${payload}\\n`);
};

if (typeof afterAll === "function") {
  afterAll(emitProfile);
} else {
  process.on("exit", emitProfile);
}
"""
