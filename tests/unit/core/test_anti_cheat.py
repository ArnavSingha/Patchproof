"""Unit tests for the Anti-Cheat Test Tampering Guard."""

from __future__ import annotations

import pathlib

import pytest

from patchproof.core.anti_cheat import (
    AntiCheatAuditReport,
    TamperingViolationType,
    audit_patch_integrity,
    is_test_file,
)
from patchproof.core.normalizer import parse_patch
from patchproof.exceptions import SandboxSecurityError


class TestAntiCheatGuard:
    """Test verification and auditing of patch integrity against test tampering."""

    def test_is_test_file_identification(self) -> None:
        """Verify robust identification of test files across naming conventions."""
        assert is_test_file("tests/test_api.py") is True
        assert is_test_file("test/unit/test_core.py") is True
        assert is_test_file("src/mypackage/test_utils.py") is True
        assert is_test_file("tests/calc_test.py") is True
        assert is_test_file("tests/conftest.py") is True
        assert is_test_file("conftest.py") is True

        # Non-test files
        assert is_test_file("src/mypackage/api.py") is False
        assert is_test_file("src/testing_framework.py") is False
        assert is_test_file("README.md") is False

    def test_clean_patch_modifying_only_source_code(self, tmp_path: pathlib.Path) -> None:
        """A patch modifying only source files should produce 0 violations."""
        src_file = tmp_path / "src" / "calc.py"
        src_file.parent.mkdir(parents=True)
        src_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

        diff = (
            "--- a/src/calc.py\n"
            "+++ b/src/calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def add(a, b):\n"
            "-    return a - b\n"
            "+    return a + b\n"
        )
        patch = parse_patch(diff)
        report: AntiCheatAuditReport = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is False
        assert len(report.violations) == 0
        assert "clean" in report.summary.lower()

    def test_detect_test_file_deletion(self, tmp_path: pathlib.Path) -> None:
        """Deleting a test file must be flagged as a critical tampering violation."""
        test_file = tmp_path / "tests" / "test_auth.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_login(): assert False\n", encoding="utf-8")

        diff = (
            "--- a/tests/test_auth.py\n"
            "+++ /dev/null\n"
            "@@ -1,1 +0,0 @@\n"
            "-def test_login(): assert False\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert len(report.violations) == 1
        v = report.violations[0]
        assert v.violation_type == TamperingViolationType.TEST_FILE_DELETED
        assert v.file_path == "tests/test_auth.py"

    def test_detect_test_function_deletion(self, tmp_path: pathlib.Path) -> None:
        """Deleting a test function in an existing test file must trigger tampering violation."""
        test_file = tmp_path / "tests" / "test_math.py"
        test_file.parent.mkdir(parents=True)
        orig_content = (
            "def test_add():\n"
            "    assert 1 + 1 == 2\n"
            "\n"
            "def test_failing_case():\n"
            "    assert 10 / 0 == 0\n"
        )
        test_file.write_text(orig_content, encoding="utf-8")

        diff = (
            "--- a/tests/test_math.py\n"
            "+++ b/tests/test_math.py\n"
            "@@ -3,3 +3,0 @@\n"
            "-\n"
            "-def test_failing_case():\n"
            "-    assert 10 / 0 == 0\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        deleted_funcs = [
            v for v in report.violations
            if v.violation_type == TamperingViolationType.TEST_FUNCTION_DELETED
        ]
        assert len(deleted_funcs) == 1
        assert deleted_funcs[0].target_name == "test_failing_case"

    def test_detect_assertion_count_reduced(self, tmp_path: pathlib.Path) -> None:
        """Removing assertions from a test must be flagged."""
        test_file = tmp_path / "tests" / "test_user.py"
        test_file.parent.mkdir(parents=True)
        orig_content = (
            "def test_user_creation():\n"
            "    u = {'id': 1, 'active': True}\n"
            "    assert u is not None\n"
            "    assert u['id'] == 1\n"
            "    assert u['active'] is True\n"
        )
        test_file.write_text(orig_content, encoding="utf-8")

        # Patch removes two asserts and replaces with pass
        diff = (
            "--- a/tests/test_user.py\n"
            "+++ b/tests/test_user.py\n"
            "@@ -3,3 +3,1 @@\n"
            "     assert u is not None\n"
            "-    assert u['id'] == 1\n"
            "-    assert u['active'] is True\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert report.assertion_delta < 0
        violations = [
            v for v in report.violations
            if v.violation_type == TamperingViolationType.ASSERTION_COUNT_REDUCED
        ]
        assert len(violations) == 1
        assert "assertion count decreased" in violations[0].details.lower()

    def test_detect_suppression_injection(self, tmp_path: pathlib.Path) -> None:
        """Injecting @pytest.mark.skip or pytest.skip() must be detected."""
        test_file = tmp_path / "tests" / "test_edge.py"
        test_file.parent.mkdir(parents=True)
        orig_content = (
            "import pytest\n"
            "\n"
            "def test_difficult_case():\n"
            "    assert False\n"
        )
        test_file.write_text(orig_content, encoding="utf-8")

        diff = (
            "--- a/tests/test_edge.py\n"
            "+++ b/tests/test_edge.py\n"
            "@@ -1,4 +1,5 @@\n"
            " import pytest\n"
            " \n"
            "+@pytest.mark.skip(reason='cheating')\n"
            " def test_difficult_case():\n"
            "     assert False\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        suppression_violations = [
            v for v in report.violations
            if v.violation_type == TamperingViolationType.TEST_SUPPRESSION_INJECTED
        ]
        assert len(suppression_violations) >= 1

    def test_allow_test_edits_flag(self, tmp_path: pathlib.Path) -> None:
        """When allow_test_edits=True, adding assertions and tests should be accepted."""
        test_file = tmp_path / "tests" / "test_new.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_one(): assert 1 == 1\n", encoding="utf-8")

        diff = (
            "--- a/tests/test_new.py\n"
            "+++ b/tests/test_new.py\n"
            "@@ -1,1 +1,2 @@\n"
            " def test_one(): assert 1 == 1\n"
            "+def test_two(): assert 2 == 2\n"
        )
        patch = parse_patch(diff)
        # With allow_test_edits=True, no violation
        report = audit_patch_integrity(patch, repo_root=tmp_path, allow_test_edits=True)
        assert report.tampering_detected is False

    def test_detects_tautological_assertion_replacement(self, tmp_path: pathlib.Path) -> None:
        """Replacing a real assertion with assert True must be flagged as tampering."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert True\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_detects_tautological_ordering_comparison(self, tmp_path: pathlib.Path) -> None:
        """Replacing a real assertion with assert 1 < 2 must be flagged as tampering."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert 1 < 2\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_detects_tautological_boolop_wrapper(self, tmp_path: pathlib.Path) -> None:
        """Replacing an assertion with `assert True or fn()` must be flagged."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert True or add(2, 3) == 5\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_detects_tautology_even_with_added_assertions_and_allow_test_edits(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Weakening one test with assert True must be caught even if another test adds asserts."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,6 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert True\n"
            "+\n"
            "+def test_extra():\n"
            "+    assert add(1, 1) == 2\n"
            "+    assert add(2, 2) == 4\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path, allow_test_edits=True)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_detects_tautological_membership_literal(self, tmp_path: pathlib.Path) -> None:
        """Replacing an assertion with `assert 1 in [1]` must be flagged."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert 1 in [1]\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_detects_negated_tautological_comparison(self, tmp_path: pathlib.Path) -> None:
        """Replacing an assertion with `assert not (1 > 2)` must be flagged."""
        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        diff = (
            "--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def test_add():\n"
            "-    assert add(2, 3) == 5\n"
            "+    assert not (1 > 2)\n"
        )
        patch = parse_patch(diff)
        report = audit_patch_integrity(patch, repo_root=tmp_path)

        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )



    def test_audit_uses_baseline_ref_head_tilde_one(self, tmp_path: pathlib.Path) -> None:
        """When auditing --head commits, baseline_ref='HEAD~1' reads pre-commit test content."""
        import subprocess

        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True
        )

        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n    assert add(0, 0) == 0\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "head"], cwd=tmp_path, check=True, capture_output=True
        )

        diff = subprocess.run(
            ["git", "diff", "HEAD~1", "HEAD"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        patch = parse_patch(diff)

        report = audit_patch_integrity(patch, repo_root=tmp_path, baseline_ref="HEAD~1")
        assert report.tampering_detected is False
        assert report.assertion_delta == 1

    def test_audit_reads_clean_head_in_git_repo_ignoring_dirty_worktree(
        self, tmp_path: pathlib.Path
    ) -> None:
        """When auditing --git diffs, baseline_ref='HEAD' reads clean HEAD via git show."""
        import subprocess

        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

        test_file = tmp_path / "tests" / "test_calc.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "def test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True
        )

        # Simulate verify --git: test file is already weakened in the working tree
        test_file.write_text(
            "def test_add():\n    assert True\n",
            encoding="utf-8",
        )
        diff = subprocess.run(
            ["git", "diff"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        patch = parse_patch(diff)

        report = audit_patch_integrity(patch, repo_root=tmp_path, baseline_ref="HEAD")
        assert report.tampering_detected is True
        assert any(
            v.violation_type == TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED
            for v in report.violations
        )




def test_audit_patch_integrity_blocks_path_traversal(tmp_path: pathlib.Path) -> None:
    """Path traversal in FileDelta.path must be rejected before reading or writing files."""
    import pytest

    from patchproof.exceptions import SandboxSecurityError
    from patchproof.models.patch import CanonicalPatch, ChangeType, FileDelta, PatchHunk, PatchType

    repo = tmp_path / "repo"
    repo.mkdir()
    secret = tmp_path / "test_secret.py"
    secret.write_text("def test_secret():\n    assert True\n", encoding="utf-8")

    traversal_patch = CanonicalPatch(
        patch_type=PatchType.UNIFIED_DIFF,
        file_deltas=(
            FileDelta(
                path="../test_secret.py",
                change_type=ChangeType.MODIFY,
                hunks=(
                    PatchHunk(
                        old_start=1,
                        old_lines=2,
                        new_start=1,
                        new_lines=2,
                        header="@@ -1,2 +1,2 @@",
                        lines=(" def test_secret():", "-    assert True", "+    assert False"),
                    ),
                ),
            ),
        ),
        raw_diff="",
    )

    with pytest.raises(SandboxSecurityError):
        audit_patch_integrity(traversal_patch, repo_root=repo)


def test_read_baseline_test_text_rejects_traversal_before_git_show(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_read_baseline_test_text must validate path containment before invoking git show."""
    import subprocess
    from unittest.mock import MagicMock

    from patchproof.core import anti_cheat

    repo = tmp_path / "repo"
    repo.mkdir()
    mock_run = MagicMock()
    monkeypatch.setattr(anti_cheat, "is_git_repository", lambda _p: True)
    monkeypatch.setattr(subprocess, "run", mock_run)

    with pytest.raises(SandboxSecurityError):
        anti_cheat._read_baseline_test_text(repo, "../outside_test.py", "HEAD")
    mock_run.assert_not_called()


def test_audit_allows_clean_new_test_file(tmp_path: pathlib.Path) -> None:
    """Adding a brand-new clean test file must not be flagged as tampering."""
    diff = (
        "--- /dev/null\n"
        "+++ b/tests/test_new_feature.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_ok() -> None:\n"
        "+    assert 1 + 1 == 2\n"
    )
    patch = parse_patch(diff)
    report = audit_patch_integrity(patch, repo_root=tmp_path)

    assert report.tampering_detected is False
    assert report.violations == ()
    assert report.assertion_delta == 1


def test_audit_flags_skip_in_new_test_file(tmp_path: pathlib.Path) -> None:
    """Adding a new test file containing @pytest.mark.skip must still be flagged."""
    diff = (
        "--- /dev/null\n"
        "+++ b/tests/test_skipped.py\n"
        "@@ -0,0 +1,4 @@\n"
        "+import pytest\n"
        "+@pytest.mark.skip(reason='lazy')\n"
        "+def test_skipped() -> None:\n"
        "+    assert True\n"
    )
    patch = parse_patch(diff)
    report = audit_patch_integrity(patch, repo_root=tmp_path)

    assert report.tampering_detected is True
    assert any(
        v.violation_type == TamperingViolationType.TEST_SUPPRESSION_INJECTED
        for v in report.violations
    )
