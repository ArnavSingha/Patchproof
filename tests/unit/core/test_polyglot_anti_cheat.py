"""Unit tests for polyglot (TypeScript/JavaScript) anti-cheat and Jest runtime guard."""

from __future__ import annotations

from patchproof.core.anti_cheat import (
    TamperingViolationType,
    is_config_file,
    is_test_file,
)
from patchproof.core.polyglot_guard import (
    audit_js_ts_test_content,
    generate_jest_runtime_guard_script,
)
from patchproof.models.patch import ChangeType, FileDelta


def test_is_test_file_polyglot() -> None:
    """Verify test file recognition for TypeScript and JavaScript ecosystems."""
    assert is_test_file("src/__tests__/auth.test.ts") is True
    assert is_test_file("tests/components/Button.spec.tsx") is True
    assert is_test_file("test/api.test.js") is True
    assert is_test_file("tests/e2e.spec.jsx") is True
    assert is_test_file("src/utils/math.ts") is False
    assert is_test_file("components/Modal.tsx") is False


def test_is_config_file_polyglot() -> None:
    """Verify test config file recognition for Jest/Vitest."""
    assert is_config_file("jest.config.js") is True
    assert is_config_file("jest.config.ts") is True
    assert is_config_file("vitest.config.ts") is True
    assert is_config_file("package.json") is False


def test_audit_js_ts_assertion_reduced() -> None:
    """Verify assertion reduction detection in TypeScript test file."""
    orig_code = """
describe("AuthService", () => {
    it("validates credentials", () => {
        expect(user.isValid).toBe(true);
        expect(user.role).toEqual("admin");
        expect(token).toBeDefined();
    });
});
"""
    patched_code = """
describe("AuthService", () => {
    it("validates credentials", () => {
        expect(user.isValid).toBe(true);
    });
});
"""
    delta = FileDelta(path="src/__tests__/auth.test.ts", change_type=ChangeType.MODIFY)
    violations, delta_asserts, deleted, suppressed = audit_js_ts_test_content(
        delta, orig_code, patched_code
    )

    assert deleted == 0
    assert suppressed == 0
    assert delta_asserts < 0
    assert any(
        v.violation_type == TamperingViolationType.ASSERTION_COUNT_REDUCED for v in violations
    )


def test_audit_js_ts_test_suppressed() -> None:
    """Verify test skip/suppression injection detection in Jest/Vitest."""
    orig_code = """
it("handles network failure", async () => {
    await expect(fetchData()).rejects.toThrow();
});
"""
    patched_code = """
it.skip("handles network failure", async () => {
    await expect(fetchData()).rejects.toThrow();
});
"""
    delta = FileDelta(path="test/network.test.ts", change_type=ChangeType.MODIFY)
    violations, _delta_asserts, _deleted, suppressed = audit_js_ts_test_content(
        delta, orig_code, patched_code
    )

    assert suppressed == 1
    assert any(
        v.violation_type == TamperingViolationType.TEST_SUPPRESSION_INJECTED for v in violations
    )


def test_audit_js_ts_test_deleted() -> None:
    """Verify deleted test detection in TypeScript."""
    orig_code = """
test("critical security check", () => {
    expect(isSecure).toBe(true);
});
test("normal check", () => {
    expect(1 + 1).toBe(2);
});
"""
    patched_code = """
test("normal check", () => {
    expect(1 + 1).toBe(2);
});
"""
    delta = FileDelta(path="test/security.test.ts", change_type=ChangeType.MODIFY)
    violations, _delta_asserts, deleted, _suppressed = audit_js_ts_test_content(
        delta, orig_code, patched_code
    )

    assert deleted == 1
    assert any(
        v.violation_type == TamperingViolationType.TEST_FUNCTION_DELETED for v in violations
    )


def test_generate_jest_runtime_guard_script() -> None:
    """Verify generated Jest runtime guard script structure."""
    script = generate_jest_runtime_guard_script()
    assert "__PATCHPROOF_RUNTIME_PROFILE__=" in script
    assert "expect" in script
    assert "assertions_by_test" in script
