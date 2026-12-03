"""Unit tests for DEFER-1 Python dependency extraction and cached runner image builder."""

from __future__ import annotations

import pathlib
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from patchproof.exceptions import SandboxSecurityError
from patchproof.sandbox.deps import (
    compute_deps_cache_key,
    extract_python_dependencies,
    validate_pep508_requirement,
)
from patchproof.sandbox.setup_runner import DEFAULT_RUNNER_TAG, ensure_dependency_image


class TestPep508Validation:
    """Test strict PEP 508 requirement grammar validation."""

    @pytest.mark.parametrize(
        "spec",
        [
            "pydantic>=2.0.0,<3.0.0",
            "cryptography>=41.0.0",
            "pytest>=8.0.0",
            "uvicorn[standard]==0.30.1",
            "tomli>=2.0; python_version < '3.11'",
            "typing_extensions>=4.10.0",
        ],
    )
    def test_accepts_safe_pep508_specifiers(self, spec: str) -> None:
        assert validate_pep508_requirement(spec) == spec.strip()

    @pytest.mark.parametrize(
        "unsafe_spec",
        [
            "-e .",
            "--index-url https://evil.example/simple",
            "-r other.txt",
            "pkg @ https://evil.example/pkg.whl",
            "git+https://github.com/org/repo.git",
            "https://example.com/pkg.tar.gz",
            "./local_pkg",
            "../other_pkg",
            "pkg; rm -rf /",
            "pkg && echo pwn",
        ],
    )
    def test_rejects_unsafe_or_url_specifiers(self, unsafe_spec: str) -> None:
        with pytest.raises(SandboxSecurityError):
            validate_pep508_requirement(unsafe_spec)


class TestDependencyExtraction:
    """Test extraction of dependencies from pyproject.toml and requirements files."""

    def test_extracts_pyproject_core_and_dev_groups(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            """
[project]
name = "sample"
version = "0.1.0"
dependencies = [
    "pydantic>=2.0.0,<3.0.0",
    "cryptography>=41.0.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.0.0", "ruff>=0.4.0"]
docs = ["mkdocs>=1.5"]

[dependency-groups]
test = ["hypothesis>=6.0"]
""",
            encoding="utf-8",
        )
        specs = extract_python_dependencies(tmp_path)
        assert specs == (
            "cryptography>=41.0.0",
            "hypothesis>=6.0",
            "pydantic>=2.0.0,<3.0.0",
            "pytest>=8.0.0",
            "ruff>=0.4.0",
        )

    def test_extracts_requirements_txt_with_comments(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "requirements.txt").write_text(
            "# core deps\nrequests>=2.31.0  # http\n\nhttpx==0.27.0\n",
            encoding="utf-8",
        )
        specs = extract_python_dependencies(tmp_path)
        assert specs == ("httpx==0.27.0", "requests>=2.31.0")

    def test_reads_from_git_head_ignoring_dirty_worktree(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "requirements.txt").write_text("pydantic>=2.0.0\n", encoding="utf-8")
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=tmp_path, check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True)
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        subprocess.run(
            ["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True
        )

        # Dirty worktree tries to inject an evil URL dependency
        (tmp_path / "requirements.txt").write_text(
            "pydantic>=2.0.0\nhttps://evil.example/pwn.whl\n", encoding="utf-8"
        )
        specs = extract_python_dependencies(tmp_path)
        assert specs == ("pydantic>=2.0.0",)

    def test_returns_empty_for_stdlib_repo(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
        assert extract_python_dependencies(tmp_path) == ()

    def test_extracts_setup_cfg_install_requires(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "setup.cfg").write_text(
            "[options]\ninstall_requires =\n    pydantic>=2.0.0\n\n"
            "[options.extras_require]\ndev =\n    pytest>=8.0.0\n",
            encoding="utf-8",
        )
        assert extract_python_dependencies(tmp_path) == ("pydantic>=2.0.0", "pytest>=8.0.0")

    def test_setup_py_install_requires_fails_closed(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "setup.py").write_text(
            "from setuptools import setup\nsetup(name='x', install_requires=['requests'])\n",
            encoding="utf-8",
        )
        with pytest.raises(SandboxSecurityError, match=r"setup\.py"):
            extract_python_dependencies(tmp_path)


class TestCacheKeyAndImageBuilder:
    """Test cache key determinism and ensure_dependency_image lifecycle."""

    def test_cache_key_deterministic_and_sensitive(self) -> None:
        k1 = compute_deps_cache_key("sha256:abc", ("pydantic>=2.0", "pytest>=8.0"))
        k2 = compute_deps_cache_key("sha256:abc", ("pydantic>=2.0", "pytest>=8.0"))
        k3 = compute_deps_cache_key("sha256:def", ("pydantic>=2.0", "pytest>=8.0"))
        k4 = compute_deps_cache_key("sha256:abc", ("pydantic>=2.0",))
        assert k1 == k2
        assert len(k1) == 16
        assert k1 != k3
        assert k1 != k4

    def test_empty_deps_returns_default_runner_tag(self, tmp_path: pathlib.Path) -> None:
        assert ensure_dependency_image(tmp_path) == DEFAULT_RUNNER_TAG

    def test_skips_self_editable_entries_in_requirements(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "requirements.txt").write_text(
            "-e .[brotli,cli,http2,socks,zstd]\n-e .\npytest>=8.0.0\n",
            encoding="utf-8",
        )
        assert extract_python_dependencies(tmp_path) == ("pytest>=8.0.0",)

    def test_rejects_non_self_editable_path_in_requirements(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "requirements.txt").write_text("-e ../other_pkg\n", encoding="utf-8")
        with pytest.raises(SandboxSecurityError):
            extract_python_dependencies(tmp_path)

    @patch("patchproof.sandbox.deps.is_git_repository", return_value=False)
    @patch("patchproof.sandbox.setup_runner.subprocess.run")
    @patch("patchproof.sandbox.setup_runner.DockerPreflight")
    def test_cache_hit_skips_docker_build(
        self,
        mock_preflight: MagicMock,
        mock_run: MagicMock,
        _mock_is_git: MagicMock,
        tmp_path: pathlib.Path,
    ) -> None:
        (tmp_path / "requirements.txt").write_text("pydantic>=2.0.0\n", encoding="utf-8")
        mock_run.side_effect = [
            # 1. inspect base image ID
            subprocess.CompletedProcess(args=[], returncode=0, stdout="sha256:base123\n"),
            # 2. inspect cached deps image -> exists!
            subprocess.CompletedProcess(args=[], returncode=0, stdout="sha256:deps456\n"),
        ]
        tag = ensure_dependency_image(tmp_path)
        assert tag.startswith("patchproof-runner-deps:")
        assert mock_run.call_count == 2

    @patch("patchproof.sandbox.deps.is_git_repository", return_value=False)
    @patch("patchproof.sandbox.setup_runner.subprocess.run")
    @patch("patchproof.sandbox.setup_runner.DockerPreflight")
    def test_cache_miss_builds_with_only_binary(
        self,
        mock_preflight: MagicMock,
        mock_run: MagicMock,
        _mock_is_git: MagicMock,
        tmp_path: pathlib.Path,
    ) -> None:
        (tmp_path / "requirements.txt").write_text("pydantic>=2.0.0\n", encoding="utf-8")
        mock_run.side_effect = [
            # 1. inspect base image ID
            subprocess.CompletedProcess(args=[], returncode=0, stdout="sha256:base123\n"),
            # 2. inspect cached deps image -> missing
            subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="No such image"),
            # 3. inspect base architecture
            subprocess.CompletedProcess(args=[], returncode=0, stdout="amd64\n"),
            # 4. pip download
            subprocess.CompletedProcess(args=[], returncode=0, stdout="Downloaded\n"),
            # 5. docker build --network none
            subprocess.CompletedProcess(args=[], returncode=0, stdout="Successfully built\n"),
        ]
        tag = ensure_dependency_image(tmp_path)
        assert tag.startswith("patchproof-runner-deps:")
        dl_cmd = mock_run.call_args_list[3].args[0]
        assert "download" in dl_cmd
        assert "--only-binary=:all:" in dl_cmd
        build_cmd = mock_run.call_args_list[4].args[0]
        assert build_cmd[0:2] == ["docker", "build"]
        assert "--network" in build_cmd
        assert "none" in build_cmd
        assert tag in build_cmd

    @patch("patchproof.sandbox.deps.is_git_repository", return_value=False)
    @patch("patchproof.sandbox.setup_runner.subprocess.run")
    @patch("patchproof.sandbox.setup_runner.DockerPreflight")
    def test_build_timeout_raises_docker_unavailable(
        self,
        mock_preflight: MagicMock,
        mock_run: MagicMock,
        _mock_is_git: MagicMock,
        tmp_path: pathlib.Path,
    ) -> None:
        from patchproof.exceptions import DockerUnavailableError

        (tmp_path / "requirements.txt").write_text("pydantic>=2.0.0\n", encoding="utf-8")
        mock_run.side_effect = [
            subprocess.CompletedProcess(args=[], returncode=0, stdout="sha256:base123\n"),
            subprocess.CompletedProcess(args=[], returncode=1, stdout=""),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="amd64\n"),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="Downloaded\n"),
            subprocess.TimeoutExpired(cmd=["docker", "build"], timeout=10.0),
        ]
        with pytest.raises(DockerUnavailableError, match="timed out"):
            ensure_dependency_image(tmp_path, timeout_seconds=10.0)
