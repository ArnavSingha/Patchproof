"""Unit tests for SBOM dependency diffing and supply-chain drift detection."""

from __future__ import annotations

import pathlib

from patchproof.reporting.sbom import (
    diff_declared_dependencies,
    extract_dependencies_from_dir,
)


def test_extract_dependencies_pyproject(tmp_path: pathlib.Path) -> None:
    """Test extracting Python dependencies from pyproject.toml."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        """
[project]
name = "demo"
dependencies = [
    "requests>=2.28.0",
    "pydantic~=2.0",
    "flask",
]
""",
        encoding="utf-8",
    )

    deps = extract_dependencies_from_dir(tmp_path)
    assert "requests" in deps
    assert "pydantic" in deps
    assert "flask" in deps


def test_extract_dependencies_requirements_txt(tmp_path: pathlib.Path) -> None:
    """Test extracting Python dependencies from requirements.txt."""
    reqs = tmp_path / "requirements.txt"
    reqs.write_text(
        """
# Comment line
pytest==8.0.0
cryptography>=42.0.0
--extra-index-url https://example.com
docker
""",
        encoding="utf-8",
    )

    deps = extract_dependencies_from_dir(tmp_path)
    assert deps["pytest"] == "8.0.0"
    assert "cryptography" in deps
    assert "docker" in deps


def test_diff_declared_dependencies(tmp_path: pathlib.Path) -> None:
    """Test detecting added, removed, and modified dependencies."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text(
        "requests==2.28.0\npytest==7.4.0\n", encoding="utf-8"
    )

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text(
        "requests==2.31.0\npytest==7.4.0\nhttpx==0.24.0\n", encoding="utf-8"
    )

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert "httpx" in diff.added
    assert len(diff.removed) == 0
    assert any(m.package == "requests" and m.new_spec == "2.31.0" for m in diff.modified)


def test_diff_dependencies_added_only(tmp_path: pathlib.Path) -> None:
    """Test detecting newly added dependencies without modifications."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text("fastapi==0.100.0\n", encoding="utf-8")

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text(
        "fastapi==0.100.0\nuvicorn==0.22.0\n", encoding="utf-8"
    )

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert diff.added == ["uvicorn"]
    assert diff.removed == []
    assert diff.modified == []


def test_diff_dependencies_removed_only(tmp_path: pathlib.Path) -> None:
    """Test detecting removed dependencies."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text("numpy==1.24.0\nscipy==1.10.0\n", encoding="utf-8")

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text("numpy==1.24.0\n", encoding="utf-8")

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert diff.added == []
    assert diff.removed == ["scipy"]
    assert diff.modified == []


def test_diff_dependencies_version_change_only(tmp_path: pathlib.Path) -> None:
    """Test detecting version specification change without add or remove."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text("cryptography>=41.0.0\n", encoding="utf-8")

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text("cryptography>=42.0.0\n", encoding="utf-8")

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert diff.added == []
    assert diff.removed == []
    assert len(diff.modified) == 1
    assert diff.modified[0].package == "cryptography"
    assert diff.modified[0].old_spec == ">=41.0.0"
    assert diff.modified[0].new_spec == ">=42.0.0"


def test_diff_dependencies_no_modifications(tmp_path: pathlib.Path) -> None:
    """Test that identical dependencies report has_modifications = False."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text("pydantic>=2.0.0\npytest==8.0.0\n", encoding="utf-8")

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text(
        "pydantic>=2.0.0\npytest==8.0.0\n", encoding="utf-8"
    )

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is False
    assert diff.added == []
    assert diff.removed == []
    assert diff.modified == []


def test_extract_dependencies_package_json(tmp_path: pathlib.Path) -> None:
    """Test extracting dependencies from Node package.json."""
    pkg_json = tmp_path / "package.json"
    pkg_json.write_text(
        """
{
  "name": "frontend",
  "dependencies": {
    "react": "^18.2.0",
    "lodash": "4.17.21"
  },
  "devDependencies": {
    "typescript": "^5.0.0",
    "jest": "^29.5.0"
  }
}
""",
        encoding="utf-8",
    )

    deps = extract_dependencies_from_dir(tmp_path)
    assert deps["react"] == "^18.2.0"
    assert deps["lodash"] == "4.17.21"
    assert deps["typescript"] == "^5.0.0"
    assert deps["jest"] == "^29.5.0"


def test_extract_dependencies_multi_ecosystem_dir(tmp_path: pathlib.Path) -> None:
    """Test extracting dependencies in a repository with both Python and Node manifests."""
    (tmp_path / "requirements.txt").write_text("flask==2.3.0\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"express": "4.18.2"}}', encoding="utf-8"
    )

    deps = extract_dependencies_from_dir(tmp_path)
    assert "flask" in deps
    assert deps["flask"] == "2.3.0"
    assert "express" in deps
    assert deps["express"] == "4.18.2"


def test_diff_dependencies_hash_change_only(tmp_path: pathlib.Path) -> None:
    """Test detecting integrity hash change when package version string is unchanged."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text(
        "requests==2.28.0 --hash=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n",
        encoding="utf-8",
    )

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text(
        "requests==2.28.0 --hash=sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n",
        encoding="utf-8",
    )

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert len(diff.modified) == 1
    assert diff.modified[0].package == "requests"
    assert "--hash=sha256:aaaaaaaa" in diff.modified[0].old_spec
    assert "--hash=sha256:bbbbbbbb" in diff.modified[0].new_spec


def test_diff_dependencies_same_version_different_hash(tmp_path: pathlib.Path) -> None:
    """Test flagging security tampering when an attacker keeps version but swaps wheel hash."""
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "requirements.txt").write_text(
        "torch==2.0.0 --hash=sha256:validhash123\n",
        encoding="utf-8",
    )

    patched_dir = tmp_path / "patched"
    patched_dir.mkdir()
    (patched_dir / "requirements.txt").write_text(
        "torch==2.0.0 --hash=sha256:tamperedhash456\n",
        encoding="utf-8",
    )

    diff = diff_declared_dependencies(base_dir, patched_dir)
    assert diff.has_modifications is True
    assert diff.added == []
    assert diff.removed == []
    assert len(diff.modified) == 1
    assert diff.modified[0].package == "torch"
    assert "tamperedhash456" in diff.modified[0].new_spec
