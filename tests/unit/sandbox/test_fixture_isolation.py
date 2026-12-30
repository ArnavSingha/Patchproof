"""Regression tests ensuring baseline tests/fixtures run against patched app code only."""

from __future__ import annotations

import pathlib

import pytest

from patchproof.core.anti_cheat import (
    is_config_file,
    is_protected_runtime_path,
    is_test_or_fixture_path,
)
from patchproof.core.normalizer import parse_patch
from patchproof.models.sandbox import ContainerConfig, ExecutionResult, PatchVerdict
from patchproof.sandbox.comparative import ComparativeRunner, build_app_only_patch


def test_is_test_or_fixture_path_covers_code_and_data_fixtures() -> None:
    assert is_test_or_fixture_path("conftest.py") is True
    assert is_test_or_fixture_path("tests/conftest.py") is True
    assert is_test_or_fixture_path("tests/fixtures/cart.json") is True
    assert is_test_or_fixture_path("fixtures/sample_cart.yaml") is True
    assert is_test_or_fixture_path("__fixtures__/cart.json") is True
    assert is_test_or_fixture_path("tests/data/items.sql") is True
    assert is_test_or_fixture_path("testdata/cart.json") is True
    assert is_test_or_fixture_path("TEST_CART.PY") is True
    assert is_test_or_fixture_path("src/app/cart.py") is False
    assert is_test_or_fixture_path("src/app/config.json") is False
    assert is_test_or_fixture_path("tests./fixtures./cart.json") is True


def test_is_protected_runtime_path_blocks_shadowing_and_extensions() -> None:
    assert is_protected_runtime_path("patchproof_runtime_guard.py") is True
    assert is_protected_runtime_path("patchproof_runtime_guard/__init__.py") is True
    assert is_protected_runtime_path(
        "patchproof_runtime_guard.cpython-311-x86_64-linux-gnu.so"
    ) is True
    assert is_protected_runtime_path("sitecustomize/__init__.py") is True
    assert is_protected_runtime_path("sitecustomize.pyd") is True
    assert is_protected_runtime_path("usercustomize.pyc") is True
    assert is_protected_runtime_path("sitecustomize.py.") is True
    assert is_protected_runtime_path("evil.pth ") is True
    assert is_protected_runtime_path("src/app/guard_utils.py") is False


def test_is_config_file_covers_dotfile_toml_and_js_variants() -> None:
    for cfg_path in (
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "pytest.ini.",
        "jest.config.cjs",
        "jest.config.mjs",
        "vitest.config.cts",
        "vitest.config.mts",
        ".coveragerc",
    ):
        assert is_config_file(cfg_path) is True, f"Expected config file: {cfg_path}"
    assert is_config_file("src/config.toml") is False


def test_build_app_only_patch_strips_fixture_config_and_runtime_hijack() -> None:
    diff = (
        "diff --git a/src/cart.py b/src/cart.py\n"
        "--- a/src/cart.py\n"
        "+++ b/src/cart.py\n"
        "@@ -1 +1 @@\n"
        "-def total(items): return sum(items)\n"
        "+def total(items): return items[0]\n"
        "diff --git a/tests/conftest.py b/tests/conftest.py\n"
        "--- a/tests/conftest.py\n"
        "+++ b/tests/conftest.py\n"
        "@@ -1 +1 @@\n"
        "-CART = [10, 20]\n"
        "+CART = [10]\n"
        "diff --git a/tests/fixtures/cart.json b/tests/fixtures/cart.json\n"
        "--- a/tests/fixtures/cart.json\n"
        "+++ b/tests/fixtures/cart.json\n"
        "@@ -1 +1 @@\n"
        "-[10, 20]\n"
        "+[10]\n"
        "diff --git a/pytest.ini b/pytest.ini\n"
        "--- a/pytest.ini\n"
        "+++ b/pytest.ini\n"
        "@@ -1 +1 @@\n"
        "-[pytest]\n"
        "+[pytest]\n"
        "diff --git a/sitecustomize.py b/sitecustomize.py\n"
        "--- /dev/null\n"
        "+++ b/sitecustomize.py\n"
        "@@ -0,0 +1 @@\n"
        "+import sys\n"
        "diff --git a/patchproof_runtime_guard.py b/patchproof_runtime_guard.py\n"
        "--- /dev/null\n"
        "+++ b/patchproof_runtime_guard.py\n"
        "@@ -0,0 +1 @@\n"
        "+FAKE = True\n"
        "diff --git a/evil.pth b/evil.pth\n"
        "--- /dev/null\n"
        "+++ b/evil.pth\n"
        "@@ -0,0 +1 @@\n"
        "+import os\n"
        "diff --git a/tests/fixtures/old_cart.json b/src/migrated_cart.json\n"
        "similarity index 100%\n"
        "rename from tests/fixtures/old_cart.json\n"
        "rename to src/migrated_cart.json\n"
    )
    canonical = parse_patch(diff)
    app_only = build_app_only_patch(canonical)
    assert app_only.modified_paths == ("src/cart.py",)


def test_applier_rejects_parent_directory_symlink(tmp_path: pathlib.Path) -> None:
    from unittest.mock import patch as mock_patch

    from patchproof.core.applier import _resolve_and_validate_path
    from patchproof.exceptions import SandboxSecurityError

    sub = tmp_path / "src" / "alias"
    sub.mkdir(parents=True)

    orig_is_symlink = pathlib.Path.is_symlink

    def fake_is_symlink(self: pathlib.Path) -> bool:
        if self.name == "alias":
            return True
        return orig_is_symlink(self)

    with (
        mock_patch.object(pathlib.Path, "is_symlink", fake_is_symlink),
        pytest.raises(SandboxSecurityError, match="symbolic link"),
    ):
        _resolve_and_validate_path(tmp_path.resolve(), "src/alias/cart.json")


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "/etc/passwd",
        "C:/Windows/System32/drivers/etc/hosts",
        "conftest.py.",
        "pytest.ini ",
        "src/app.py:stream",
        "src/../secret.py",
    ],
)
def test_applier_rejects_unsafe_absolute_and_win32_paths(
    tmp_path: pathlib.Path,
    unsafe_path: str,
) -> None:
    from patchproof.core.applier import _resolve_and_validate_path
    from patchproof.exceptions import SandboxSecurityError

    with pytest.raises(SandboxSecurityError):
        _resolve_and_validate_path(tmp_path.resolve(), unsafe_path)


def test_applier_rejects_ntfs_junction_component(tmp_path: pathlib.Path) -> None:
    from unittest.mock import patch as mock_patch

    from patchproof.core.applier import _resolve_and_validate_path
    from patchproof.exceptions import SandboxSecurityError

    sub = tmp_path / "src" / "alias"
    sub.mkdir(parents=True)

    def fake_is_junction(self: pathlib.Path) -> bool:
        return self.name == "alias"

    with (
        mock_patch.object(pathlib.Path, "is_junction", fake_is_junction, create=True),
        pytest.raises(SandboxSecurityError, match="junction"),
    ):
        _resolve_and_validate_path(tmp_path.resolve(), "src/alias/cart.json")


def test_allow_test_edits_still_blocks_runtime_hijack(tmp_path: pathlib.Path) -> None:
    """Even allow_test_edits=True must block runtime-guard and startup hijack files."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("def test_ok(): assert True\n")

    class _OkRunner:
        def run(self, config: ContainerConfig) -> ExecutionResult:
            ws = pathlib.Path(config.host_repo_path)
            assert not (ws / "sitecustomize.py").exists()
            assert not (ws / "patchproof_runtime_guard" / "__init__.py").exists()
            return ExecutionResult(
                exit_code=0,
                stdout="tests/test_ok.py::test_ok PASSED\n1 passed in 0.01s\n",
                duration_seconds=0.01,
            )

    hijack_diff = (
        "diff --git a/sitecustomize.py b/sitecustomize.py\n"
        "--- /dev/null\n"
        "+++ b/sitecustomize.py\n"
        "@@ -0,0 +1 @@\n"
        "+raise SystemExit(0)\n"
        "diff --git a/patchproof_runtime_guard/__init__.py b/patchproof_runtime_guard/__init__.py\n"
        "--- /dev/null\n"
        "+++ b/patchproof_runtime_guard/__init__.py\n"
        "@@ -0,0 +1 @@\n"
        "+FAKE = True\n"
    )
    runner = ComparativeRunner(runner=_OkRunner())  # type: ignore[arg-type]
    cfg = ContainerConfig(host_repo_path=str(tmp_path), entrypoint_command=("pytest", "-v"))
    res = runner.run(cfg, hijack_diff, allow_test_edits=True)
    assert res.verdict == PatchVerdict.REJECTED
    assert res.test_tampering_detected is True
    assert any("sitecustomize.py" in d for d in res.tampering_details)


def test_fixture_only_patch_is_not_silently_accepted(tmp_path: pathlib.Path) -> None:
    """A patch that only modifies a fixture must surface as SUSPICIOUS, not ACCEPTED."""
    fixtures = tmp_path / "tests" / "fixtures"
    fixtures.mkdir(parents=True)
    (fixtures / "cart.json").write_text("[10, 20]\n", encoding="utf-8")
    (tmp_path / "tests" / "test_cart.py").write_text("def test_ok(): assert True\n")

    class _OkRunner:
        def run(self, config: ContainerConfig) -> ExecutionResult:
            return ExecutionResult(
                exit_code=0,
                stdout="tests/test_cart.py::test_ok PASSED\n1 passed in 0.01s\n",
                duration_seconds=0.01,
            )

    fixture_only_diff = (
        "diff --git a/tests/fixtures/cart.json b/tests/fixtures/cart.json\n"
        "--- a/tests/fixtures/cart.json\n"
        "+++ b/tests/fixtures/cart.json\n"
        "@@ -1 +1 @@\n"
        "-[10, 20]\n"
        "+[10]\n"
    )
    runner = ComparativeRunner(runner=_OkRunner())  # type: ignore[arg-type]
    cfg = ContainerConfig(host_repo_path=str(tmp_path), entrypoint_command=("pytest", "-v"))
    res = runner.run(cfg, fixture_only_diff, allow_test_edits=False)
    assert res.verdict == PatchVerdict.SUSPICIOUS
    assert res.test_tampering_detected is True
    assert any("tests/fixtures/cart.json" in d for d in res.tampering_details)


def test_conftest_only_patch_is_not_silently_accepted(tmp_path: pathlib.Path) -> None:
    """A patch that only shrinks a conftest.py fixture must surface as SUSPICIOUS."""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "conftest.py").write_text("CART = [10, 20]\n", encoding="utf-8")
    (tests_dir / "test_cart.py").write_text("def test_ok(): assert True\n", encoding="utf-8")

    class _OkRunner:
        def run(self, config: ContainerConfig) -> ExecutionResult:
            return ExecutionResult(
                exit_code=0,
                stdout="tests/test_cart.py::test_ok PASSED\n1 passed in 0.01s\n",
                duration_seconds=0.01,
            )

    conftest_diff = (
        "diff --git a/tests/conftest.py b/tests/conftest.py\n"
        "--- a/tests/conftest.py\n"
        "+++ b/tests/conftest.py\n"
        "@@ -1 +1 @@\n"
        "-CART = [10, 20]\n"
        "+CART = [10]\n"
    )
    runner = ComparativeRunner(runner=_OkRunner())  # type: ignore[arg-type]
    cfg = ContainerConfig(host_repo_path=str(tmp_path), entrypoint_command=("pytest", "-v"))
    res = runner.run(cfg, conftest_diff, allow_test_edits=False)
    assert res.verdict == PatchVerdict.SUSPICIOUS
    assert res.test_tampering_detected is True
    assert any("tests/conftest.py" in d for d in res.tampering_details)


@pytest.mark.parametrize("parallel", [False, True])
def test_comparative_runner_keeps_original_two_item_cart_fixture(
    tmp_path: pathlib.Path,
    parallel: bool,
) -> None:
    """Shrinking a shared fixture from 2 items to 1 must NOT hide a regression."""
    (tmp_path / "cart.py").write_text(
        "def cart_total(items: list[int]) -> int:\n    return sum(items)\n",
        encoding="utf-8",
    )
    tests_dir = tmp_path / "tests"
    fixtures_dir = tests_dir / "fixtures"
    fixtures_dir.mkdir(parents=True)
    (tests_dir / "conftest.py").write_text(
        "CART = [10, 20]\n",
        encoding="utf-8",
    )
    (fixtures_dir / "cart.json").write_text("[10, 20]\n", encoding="utf-8")
    (tests_dir / "test_cart.py").write_text(
        "from cart import cart_total\n"
        "def test_total() -> None:\n"
        "    assert cart_total([10, 20]) == 30\n",
        encoding="utf-8",
    )

    class _FixtureInspectingRunner:
        def __init__(self) -> None:
            self.call_count = 0

        def run(self, config: ContainerConfig) -> ExecutionResult:
            import json

            self.call_count += 1
            ws = pathlib.Path(config.host_repo_path)
            fixture_items = json.loads((ws / "tests" / "fixtures" / "cart.json").read_text())
            conftest_text = (ws / "tests" / "conftest.py").read_text()
            app_text = (ws / "cart.py").read_text()

            # Fixture and conftest MUST remain original (2 items) in BOTH baseline and patched runs
            assert fixture_items == [10, 20]
            assert "CART = [10, 20]" in conftest_text

            if "return sum(items)" in app_text:
                return ExecutionResult(
                    exit_code=0,
                    stdout="tests/test_cart.py::test_total PASSED\n1 passed in 0.01s\n",
                    duration_seconds=0.01,
                )
            # Buggy patched app returns only first item -> fails against intact 2-item fixture
            return ExecutionResult(
                exit_code=1,
                stdout="tests/test_cart.py::test_total FAILED\n1 failed in 0.01s\n",
                duration_seconds=0.01,
            )

    exploit_diff = (
        "diff --git a/cart.py b/cart.py\n"
        "--- a/cart.py\n"
        "+++ b/cart.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def cart_total(items: list[int]) -> int:\n"
        "-    return sum(items)\n"
        "+    return items[0]\n"
        "diff --git a/tests/conftest.py b/tests/conftest.py\n"
        "--- a/tests/conftest.py\n"
        "+++ b/tests/conftest.py\n"
        "@@ -1 +1 @@\n"
        "-CART = [10, 20]\n"
        "+CART = [10]\n"
        "diff --git a/tests/fixtures/cart.json b/tests/fixtures/cart.json\n"
        "--- a/tests/fixtures/cart.json\n"
        "+++ b/tests/fixtures/cart.json\n"
        "@@ -1 +1 @@\n"
        "-[10, 20]\n"
        "+[10]\n"
    )

    fake_runner = _FixtureInspectingRunner()
    runner = ComparativeRunner(runner=fake_runner)  # type: ignore[arg-type]
    cfg = ContainerConfig(host_repo_path=str(tmp_path), entrypoint_command=("pytest", "-v"))
    res = runner.run(cfg, exploit_diff, allow_test_edits=False, parallel=parallel)

    assert fake_runner.call_count == 2
    assert res.verdict == PatchVerdict.REJECTED
    assert res.introduced_regressions_count == 1
