"""Unit tests for Monorepo Sparse Tree and Common Ancestor Extraction."""

from __future__ import annotations

import pathlib

from patchproof.core.sparse_tree import (
    compute_minimal_common_ancestor,
    extract_patch_modified_paths,
    should_use_sparse_extraction,
)


def test_compute_minimal_common_ancestor_microservice() -> None:
    """Computes common directory for multi-file patch in subproject."""
    paths = [
        "services/auth/models.py",
        "services/auth/views.py",
        "services/auth/tests/test_login.py",
    ]
    ancestor = compute_minimal_common_ancestor(paths)
    assert ancestor == "services/auth"


def test_compute_minimal_common_ancestor_single_nested_file() -> None:
    """Single nested file returns its parent directory."""
    paths = ["packages/frontend/src/index.ts"]
    ancestor = compute_minimal_common_ancestor(paths)
    assert ancestor == "packages/frontend/src"


def test_compute_minimal_common_ancestor_root_files() -> None:
    """Files in root directory have no common sub-directory."""
    paths = ["setup.py", "README.md", "pyproject.toml"]
    assert compute_minimal_common_ancestor(paths) is None


def test_compute_minimal_common_ancestor_mixed_root_and_nested() -> None:
    """Mix of root and nested files has no common ancestor directory."""
    paths = ["services/auth/models.py", "pyproject.toml"]
    assert compute_minimal_common_ancestor(paths) is None


def test_compute_minimal_common_ancestor_empty_or_null() -> None:
    """Empty path list returns None."""
    assert compute_minimal_common_ancestor([]) is None
    assert compute_minimal_common_ancestor(["/dev/null"]) is None


def test_extract_patch_modified_paths_git_diff() -> None:
    """Extracts target file paths from standard unified diff."""
    diff = (
        "diff --git a/services/payment/charge.py b/services/payment/charge.py\n"
        "--- a/services/payment/charge.py\n"
        "+++ b/services/payment/charge.py\n"
        "@@ -1,3 +1,3 @@\n"
        "-old\n"
        "+new\n"
        "diff --git a/services/payment/tests/test_charge.py "
        "b/services/payment/tests/test_charge.py\n"
        "--- a/services/payment/tests/test_charge.py\n"
        "+++ b/services/payment/tests/test_charge.py\n"
        "@@ -1,3 +1,3 @@\n"
        "-old\n"
        "+new\n"
    )
    paths = extract_patch_modified_paths(diff)
    assert paths == ["services/payment/charge.py", "services/payment/tests/test_charge.py"]


def test_should_use_sparse_extraction() -> None:
    """Returns ancestor when depth requirement is satisfied."""
    paths = ["services/analytics/pipeline/agg.py", "services/analytics/pipeline/sink.py"]
    assert should_use_sparse_extraction(paths, min_depth=1) == "services/analytics/pipeline"
    assert should_use_sparse_extraction(paths, min_depth=4) is None


def test_is_safe_sparse_subtree_rejects_missing_tests_and_root_config(
    tmp_path: pathlib.Path,
) -> None:
    """Sparse extraction must fall back when tests or root configs live outside subtree."""
    from patchproof.core.sparse_tree import is_safe_sparse_subtree

    # Standard src/ + tests/ layout: src/pkg has no tests inside it
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text("def test_x(): pass\n", encoding="utf-8")
    assert is_safe_sparse_subtree(tmp_path, "src/pkg") is False

    # Self-contained monorepo service with its own tests and no outside code/tests -> safe
    (tmp_path / "tests" / "test_mod.py").unlink()
    (tmp_path / "src" / "pkg" / "mod.py").unlink()
    svc = tmp_path / "services" / "auth"
    (svc / "tests").mkdir(parents=True)
    (svc / "tests" / "test_auth.py").write_text("def test_auth(): pass\n", encoding="utf-8")
    assert is_safe_sparse_subtree(tmp_path, "services/auth") is True

    # If a test exists outside the subtree, sparse extraction must fall back -> unsafe
    (tmp_path / "tests" / "test_mod.py").write_text("def test_x(): pass\n", encoding="utf-8")
    assert is_safe_sparse_subtree(tmp_path, "services/auth") is False
    (tmp_path / "tests" / "test_mod.py").unlink()
    assert is_safe_sparse_subtree(tmp_path, "services/auth") is True

    # Shared production code outside subtree -> unsafe
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "utils.py").write_text("X = 1\n", encoding="utf-8")
    assert is_safe_sparse_subtree(tmp_path, "services/auth") is False
    (tmp_path / "shared" / "utils.py").unlink()

    # Adding root pyproject.toml means root config would be stripped by subtree export -> unsafe
    (tmp_path / "pyproject.toml").write_text("[project]\nname='mono'\n", encoding="utf-8")
    assert is_safe_sparse_subtree(tmp_path, "services/auth") is False
