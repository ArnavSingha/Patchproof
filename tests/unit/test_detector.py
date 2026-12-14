"""Unit tests for polyglot project stack auto-detection."""

from __future__ import annotations

import pathlib

from patchproof.core.detector import ProjectKind, detect_project_stack
from patchproof.models.sandbox import TestOutcome
from patchproof.sandbox.parser import PytestOutputParser


class TestProjectStackDetector:
    """Test auto-detecting repository language, runner image, and default test command."""

    def test_detects_python_project_pyproject_toml(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname='foo'\n")
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.PYTHON
        assert profile.default_image == "patchproof-runner-python:3.11"
        assert profile.default_test_command == ("pytest", "-v", "-rA")

    def test_detects_python_project_requirements_txt(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "requirements.txt").write_text("pytest>=8.0.0\n")
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.PYTHON
        assert profile.default_test_command == ("pytest", "-v", "-rA")

    def test_detects_node_project_package_json(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "package.json").write_text('{"name": "foo", "scripts": {"test": "jest"}}\n')
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.NODE
        assert profile.default_image is None
        assert profile.default_test_command == ("npm", "test")

    def test_detects_go_project_go_mod(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/foo\ngo 1.22\n")
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.GO
        assert profile.default_image is None
        assert profile.default_test_command == ("go", "test", "-v", "./...")

    def test_detects_rust_project_cargo_toml(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "Cargo.toml").write_text("[package]\nname = 'foo'\nversion = '0.1.0'\n")
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.RUST
        assert profile.default_image is None
        assert profile.default_test_command == ("cargo", "test")

    def test_fallback_to_python_default(self, tmp_path: pathlib.Path) -> None:
        # Empty directory with no recognized markers
        profile = detect_project_stack(tmp_path)

        assert profile.kind == ProjectKind.PYTHON
        assert profile.default_image == "patchproof-runner-python:3.11"
        assert profile.default_test_command == ("pytest", "-v", "-rA")


def test_pytest_parser_extracts_passed_cases_from_rA_summary_under_quiet_addopts() -> None:
    """Verify -rA short test summary info is parsed even when addopts=-q forces dot output."""
    stdout = (
        "tests/test_x.py ..                                                      [100%]\n"
        "=========================== short test summary info ============================\n"
        "PASSED tests/test_x.py::test_one\n"
        "PASSED tests/test_x.py::test_two\n"
        "2 passed in 0.05s\n"
    )
    report = PytestOutputParser().parse(stdout, "", exit_code=0)
    assert report.passed_count == 2
    assert len(report.test_cases) == 2
    assert all(tc.outcome == TestOutcome.PASS for tc in report.test_cases)
