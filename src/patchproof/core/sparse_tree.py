"""Monorepo Sparse Tree and Scoped Staging Subsystem.

Calculates minimal common ancestor directories for patches to enable fast scoped
git archive extraction in multi-gigabyte monorepos.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
from collections.abc import Sequence

from patchproof.core.anti_cheat import CONFIG_FILES, is_test_file
from patchproof.models.patch import CanonicalPatch


def compute_minimal_common_ancestor(modified_paths: Sequence[str]) -> str | None:
    """Calculate the shallowest common directory among all modified files in a patch.

    Example:
        ['services/auth/models.py', 'services/auth/tests/test_login.py']
        -> 'services/auth'
        ['foo.py', 'bar.py']
        -> None (root directory)
    """
    clean_paths: list[list[str]] = []
    for p in modified_paths:
        normalized = p.replace("\\", "/").strip("/")
        if not normalized or normalized in ("/dev/null", "dev/null"):
            continue
        parts = normalized.split("/")
        # Path must have at least 2 parts (dir + filename) to have a parent directory
        if len(parts) > 1:
            clean_paths.append(parts[:-1])  # Keep only directory segments
        else:
            # File is in root directory; no common non-root ancestor can exist
            return None

    if not clean_paths:
        return None

    common_segments: list[str] = []
    for segments in zip(*clean_paths, strict=False):
        if len(set(segments)) == 1:
            common_segments.append(segments[0])
        else:
            break

    return "/".join(common_segments) if common_segments else None


def extract_patch_modified_paths(patch: str | CanonicalPatch) -> list[str]:
    """Extract list of target file paths modified by a unified diff or CanonicalPatch."""
    if isinstance(patch, CanonicalPatch):
        return [delta.path for delta in patch.file_deltas if delta.path]

    paths: list[str] = []
    for line in patch.splitlines():
        if line.startswith("+++ "):
            # Strip +++ and b/ prefix if present
            raw_target = line[4:].strip()
            # Handle timestamps e.g. +++ b/file.py \t 2026-01-01
            target = raw_target.split("\t")[0].strip()
            if target.startswith("b/"):
                target = target[2:]
            if target and target != "/dev/null" and target not in paths:
                paths.append(target)
        elif line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.*?) b/(.*)", line)
            if match:
                b_path = match.group(2).strip()
                if b_path and b_path != "/dev/null" and b_path not in paths:
                    paths.append(b_path)

    return paths


def should_use_sparse_extraction(
    modified_paths: Sequence[str], min_depth: int = 1
) -> str | None:
    """Determine if a patch qualifies for scoped monorepo sparse extraction.

    Args:
        modified_paths: List of relative file paths in patch.
        min_depth: Minimum directory hierarchy depth required to activate scoping.

    Returns:
        str | None: Subtree directory path if applicable, None otherwise.
    """
    ancestor = compute_minimal_common_ancestor(modified_paths)
    if not ancestor:
        return None

    depth = len(ancestor.split("/"))
    if depth >= min_depth:
        return ancestor
    return None


_ROOT_CONFIG_MARKERS = CONFIG_FILES | {"conftest.py", "package.json"}


def _iter_repo_relative_paths(root: pathlib.Path) -> list[pathlib.PurePosixPath]:
    """List repository files from HEAD when available, else walk the working tree."""
    try:
        res = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            shell=False,
            timeout=5.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return [
                pathlib.PurePosixPath(line.strip())
                for line in res.stdout.splitlines()
                if line.strip()
            ]
    except (subprocess.TimeoutExpired, OSError):
        pass

    ignored_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__"}
    paths: list[pathlib.PurePosixPath] = []
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in ignored_dirs]
        current_dir = pathlib.Path(dirpath)
        for fname in files:
            rel = (current_dir / fname).relative_to(root)
            paths.append(pathlib.PurePosixPath(rel.as_posix()))
    return paths


def is_safe_sparse_subtree(repo_root: pathlib.Path | str, subtree: str) -> bool:
    """Return True only if sparse extraction of subtree preserves all tests and config.

    Inspects HEAD when available (matching export_git_tree), falling back to the
    working tree in non-git environments.
    """
    root = pathlib.Path(repo_root).resolve()
    norm_subtree = pathlib.PurePosixPath(subtree.replace("\\", "/").strip("/"))
    if not norm_subtree.parts:
        return False

    rel_paths = _iter_repo_relative_paths(root)
    if not rel_paths:
        return False

    for rel in rel_paths:
        if len(rel.parts) == 1 and rel.name.lower() in _ROOT_CONFIG_MARKERS:
            return False

    has_subtree_test = False
    subtree_prefix = norm_subtree.parts
    non_runtime_extensions = {".md", ".rst", ".txt"}
    non_runtime_names = {"license", "license.md", "license.txt", ".gitignore", ".gitattributes"}
    for rel in rel_paths:
        in_subtree = rel.parts[: len(subtree_prefix)] == subtree_prefix
        if is_test_file(rel.as_posix()):
            if in_subtree:
                has_subtree_test = True
            else:
                return False
        elif not in_subtree and (
            rel.suffix.lower() not in non_runtime_extensions
            and rel.name.lower() not in non_runtime_names
        ):
            return False

    return has_subtree_test
