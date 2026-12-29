"""Unit tests for ChangeType.RENAME parsing, application, and anti-cheat auditing."""

from __future__ import annotations

import pathlib

import pytest

from patchproof.core.anti_cheat import TamperingViolationType, audit_patch_integrity
from patchproof.core.applier import apply_patch
from patchproof.core.normalizer import parse_patch
from patchproof.exceptions import PatchApplicationError
from patchproof.models.patch import ChangeType


def test_parse_pure_and_modified_rename_diffs() -> None:
    pure_diff = (
        "diff --git a/tests/old_mod.py b/tests/sub/new_mod.py\n"
        "similarity index 100%\n"
        "rename from tests/old_mod.py\n"
        "rename to tests/sub/new_mod.py\n"
    )
    pure_patch = parse_patch(pure_diff)
    assert len(pure_patch.file_deltas) == 1
    delta = pure_patch.file_deltas[0]
    assert delta.change_type == ChangeType.RENAME
    assert delta.is_renamed_file is True
    assert delta.path == "tests/sub/new_mod.py"
    assert delta.old_path == "tests/old_mod.py"
    assert delta.hunks == ()

    mod_diff = (
        "diff --git a/src/a.py b/src/b.py\n"
        "similarity index 80%\n"
        "rename from src/a.py\n"
        "rename to src/b.py\n"
        "--- a/src/a.py\n"
        "+++ b/src/b.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def greet() -> str:\n"
        '-    return "hi"\n'
        '+    return "hello"\n'
    )
    mod_patch = parse_patch(mod_diff)
    mod_delta = mod_patch.file_deltas[0]
    assert mod_delta.change_type == ChangeType.RENAME
    assert mod_delta.path == "src/b.py"
    assert len(mod_delta.hunks) == 1


def test_apply_patch_handles_pure_and_hunk_renames(tmp_path: pathlib.Path) -> None:
    src_pure = tmp_path / "pkg" / "old.py"
    src_pure.parent.mkdir(parents=True)
    src_pure.write_text("X = 1\n", encoding="utf-8")

    pure_diff = (
        "diff --git a/pkg/old.py b/pkg/sub/new.py\n"
        "similarity index 100%\n"
        "rename from pkg/old.py\n"
        "rename to pkg/sub/new.py\n"
    )
    applied = apply_patch(pure_diff, tmp_path)
    assert applied == ["pkg/sub/new.py"]
    assert not src_pure.exists()
    assert (tmp_path / "pkg" / "sub" / "new.py").read_text(encoding="utf-8") == "X = 1\n"

    src_edit = tmp_path / "pkg" / "a.py"
    src_edit.write_text("VALUE = 1\n", encoding="utf-8")
    edit_diff = (
        "diff --git a/pkg/a.py b/pkg/b.py\n"
        "similarity index 70%\n"
        "rename from pkg/a.py\n"
        "rename to pkg/b.py\n"
        "--- a/pkg/a.py\n"
        "+++ b/pkg/b.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 2\n"
    )
    apply_patch(edit_diff, tmp_path)
    assert not src_edit.exists()
    assert (tmp_path / "pkg" / "b.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_apply_patch_rename_rejects_missing_source_and_collision(tmp_path: pathlib.Path) -> None:
    diff = (
        "diff --git a/missing.py b/dest.py\n"
        "rename from missing.py\n"
        "rename to dest.py\n"
    )
    with pytest.raises(PatchApplicationError, match="does not exist"):
        apply_patch(diff, tmp_path)

    (tmp_path / "src.py").write_text("A = 1\n", encoding="utf-8")
    (tmp_path / "dst.py").write_text("B = 2\n", encoding="utf-8")
    coll_diff = (
        "diff --git a/src.py b/dst.py\n"
        "rename from src.py\n"
        "rename to dst.py\n"
    )
    with pytest.raises(PatchApplicationError, match="existing file"):
        apply_patch(coll_diff, tmp_path)


def test_anti_cheat_audits_test_renames_accurately(tmp_path: pathlib.Path) -> None:
    orig_test = tmp_path / "tests" / "test_old.py"
    orig_test.parent.mkdir(parents=True)
    orig_test.write_text("def test_ok() -> None:\n    assert 1 == 1\n", encoding="utf-8")

    # Clean rename with zero tampering -> ACCEPTED
    clean_rename = (
        "diff --git a/tests/test_old.py b/tests/unit/test_old.py\n"
        "similarity index 100%\n"
        "rename from tests/test_old.py\n"
        "rename to tests/unit/test_old.py\n"
    )
    clean_report = audit_patch_integrity(parse_patch(clean_rename), repo_root=tmp_path)
    assert clean_report.tampering_detected is False
    assert clean_report.violations == ()

    # Sneaky rename to non-test path -> TEST_FILE_DELETED
    hide_rename = (
        "diff --git a/tests/test_old.py b/notes/hidden.txt\n"
        "similarity index 100%\n"
        "rename from tests/test_old.py\n"
        "rename to notes/hidden.txt\n"
    )
    hide_report = audit_patch_integrity(parse_patch(hide_rename), repo_root=tmp_path)
    assert hide_report.tampering_detected is True
    assert any(
        v.violation_type == TamperingViolationType.TEST_FILE_DELETED
        for v in hide_report.violations
    )

    # Rename that injects @pytest.mark.skip -> TEST_SUPPRESSION_INJECTED
    skip_rename = (
        "diff --git a/tests/test_old.py b/tests/unit/test_old.py\n"
        "similarity index 60%\n"
        "rename from tests/test_old.py\n"
        "rename to tests/unit/test_old.py\n"
        "--- a/tests/test_old.py\n"
        "+++ b/tests/unit/test_old.py\n"
        "@@ -1,2 +1,4 @@\n"
        "+import pytest\n"
        "+@pytest.mark.skip(reason='bypass')\n"
        " def test_ok() -> None:\n"
        "     assert 1 == 1\n"
    )
    skip_report = audit_patch_integrity(parse_patch(skip_rename), repo_root=tmp_path)
    assert skip_report.tampering_detected is True
    assert any(
        v.violation_type == TamperingViolationType.TEST_SUPPRESSION_INJECTED
        for v in skip_report.violations
    )
