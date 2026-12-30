"""Comparative execution engine orchestrating dual-run baseline-versus-patched evaluations."""

from __future__ import annotations

import logging
import os
import pathlib
import re
import secrets
import shutil
import stat
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from patchproof.core.applier import apply_patch
from patchproof.core.git_provider import export_git_tree, is_git_repository
from patchproof.core.normalizer import _clean_path, parse_patch
from patchproof.core.runtime_guard import generate_runtime_guard_plugin
from patchproof.core.search_replace import SEARCH_START, parse_search_replace
from patchproof.core.sparse_tree import (
    compute_minimal_common_ancestor,
    extract_patch_modified_paths,
    is_safe_sparse_subtree,
    should_use_sparse_extraction,
)
from patchproof.exceptions import (
    DockerUnavailableError,
    InvalidPatchFormatError,
    PatchApplicationError,
    SandboxSecurityError,
    UnsupportedDockerEngineError,
)
from patchproof.models.patch import CanonicalPatch, FileDelta
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ComparativeTestCase,
    ContainerConfig,
    ContainerEnvironment,
    ExecutionResult,
    PatchVerdict,
    RegressionClassification,
    SandboxFailureReason,
)
from patchproof.sandbox.classifier import RegressionClassifier
from patchproof.sandbox.flakiness import disambiguate_flakiness
from patchproof.sandbox.parser import PytestOutputParser
from patchproof.sandbox.polyglot_parsers import TestOutputParser, select_parser
from patchproof.sandbox.runner import ContainerRunner

logger = logging.getLogger(__name__)

STAGING_IGNORE_PATTERNS = (
    ".git",
    ".venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)

BASELINE_INFRASTRUCTURE_FAILURES = (
    SandboxFailureReason.TIMEOUT,
    SandboxFailureReason.OOM_KILLED,
    SandboxFailureReason.DOCKER_UNAVAILABLE,
    SandboxFailureReason.UNSUPPORTED_ENGINE,
    SandboxFailureReason.SETUP_ERROR,
)


_PYTHON_EXE_RE = re.compile(r"python(?:\d+(?:\.\d+)*)?[dtu]?(?:\.exe)?")
_PYTHON_VALUE_FLAGS = {"-W", "-X", "--check-hash-based-pycs", "-Q"}


def _is_python_pytest_entrypoint(entrypoint: tuple[str, ...]) -> bool:
    """Return True only when the container entrypoint invokes pytest."""
    if not entrypoint:
        return False
    exe = pathlib.PurePosixPath(entrypoint[0].replace("\\", "/")).name.lower()
    if exe in ("pytest", "py.test", "pytest.exe", "py.test.exe"):
        return True
    if not _PYTHON_EXE_RE.fullmatch(exe):
        return False
    idx = 1
    while idx < len(entrypoint):
        arg = entrypoint[idx]
        if arg in ("-c", "-", "--"):
            return False
        if arg in _PYTHON_VALUE_FLAGS:
            idx += 2
            continue
        if arg == "-m":
            return idx + 1 < len(entrypoint) and entrypoint[idx + 1] == "pytest"
        if arg.startswith("-m"):
            return arg == "-mpytest"
        if not arg.startswith("-"):
            return False
        idx += 1
    return False


def _partition_patch_deltas(
    patch: CanonicalPatch, *, allow_test_edits: bool
) -> tuple[CanonicalPatch, tuple[str, ...], tuple[FileDelta, ...]]:
    """Strip protected deltas, returning (patch_to_apply, runtime_hijack_paths, stripped_deltas).

    Runtime-hijack paths (e.g. ``sitecustomize*``, ``usercustomize*``, ``*.pth``,
    ``patchproof_runtime_guard*``) are ALWAYS stripped even when ``allow_test_edits=True``.
    """
    from patchproof.core.anti_cheat import (
        is_config_file,
        is_protected_runtime_path,
        is_test_or_fixture_path,
    )

    def _touches(delta: FileDelta, pred: Callable[[str | pathlib.Path], bool]) -> bool:
        if pred(delta.path):
            return True
        return bool(delta.old_path and pred(_clean_path(delta.old_path)))

    kept: list[FileDelta] = []
    runtime_hijack_paths: list[str] = []
    stripped_other: list[FileDelta] = []

    for delta in patch.file_deltas:
        if _touches(delta, is_protected_runtime_path):
            runtime_hijack_paths.append(delta.path)
            continue
        if not allow_test_edits and (
            _touches(delta, is_test_or_fixture_path) or _touches(delta, is_config_file)
        ):
            stripped_other.append(delta)
            continue
        kept.append(delta)

    filtered = patch.model_copy(update={"file_deltas": tuple(kept)})
    return filtered, tuple(runtime_hijack_paths), tuple(stripped_other)


def build_app_only_patch(patch: CanonicalPatch) -> CanonicalPatch:
    """Strip test, fixture, config, and startup-hijack deltas for baseline verification."""
    filtered, _, _ = _partition_patch_deltas(patch, allow_test_edits=False)
    return filtered


def _write_runtime_guard(staging_dir: pathlib.Path, guard_source: str) -> None:
    """Write runtime guard without following an attacker-planted symlink."""
    guard_path = staging_dir / "patchproof_runtime_guard.py"
    if guard_path.is_symlink():
        guard_path.unlink()
    guard_path.write_text(guard_source, encoding="utf-8")


def _ensure_container_readable(staging_root: pathlib.Path) -> None:
    """Ensure staging directory and non-symlink contents are readable by UID 10001 on POSIX.

    ``tempfile.mkdtemp()`` creates directories with mode ``0o700`` owned by the host user,
    which blocks the container's unprivileged ``USER 10001:10001`` from traversing ``/workspace``.
    """
    if os.name == "nt":
        return

    dir_bits = stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
    file_bits = stat.S_IRGRP | stat.S_IROTH

    try:
        root_mode = stat.S_IMODE(os.lstat(staging_root).st_mode)
        os.chmod(staging_root, root_mode | dir_bits)
    except OSError:
        return

    for current_root, dirnames, filenames in os.walk(staging_root, followlinks=False):
        for dirname in dirnames:
            dpath = os.path.join(current_root, dirname)
            if os.path.islink(dpath):
                continue
            try:
                mode = stat.S_IMODE(os.lstat(dpath).st_mode)
                os.chmod(dpath, mode | dir_bits)
            except OSError:
                pass
        for filename in filenames:
            fpath = os.path.join(current_root, filename)
            if os.path.islink(fpath):
                continue
            try:
                mode = stat.S_IMODE(os.lstat(fpath).st_mode)
                os.chmod(fpath, mode | file_bits)
            except OSError:
                pass


def safe_copy_repository(
    src_repo_path: str | pathlib.Path,
    dst_staging_path: str | pathlib.Path,
    ignore_patterns: tuple[str, ...] = STAGING_IGNORE_PATTERNS,
) -> None:
    """Safely copy repository source to an ephemeral staging directory.

    Rejects and fails closed on any symlinks pointing outside the repository root.
    Never copies git directories, virtual environments, or build caches.

    Raises:
        SandboxSecurityError: If any symlink points outside the repository root.
    """
    src_root = pathlib.Path(src_repo_path).resolve()
    dst_root = pathlib.Path(dst_staging_path).resolve()

    # Pre-scan for malicious symlinks escaping repository root
    for root_dir, dirs, files in os.walk(src_root, followlinks=False):
        current_path = pathlib.Path(root_dir)
        # Filter ignored directory names in-place
        dirs[:] = [d for d in dirs if d not in ignore_patterns]

        for item_name in dirs + files:
            item_path = current_path / item_name
            if item_path.is_symlink():
                resolved_target = item_path.resolve()
                try:
                    resolved_target.relative_to(src_root)
                except ValueError as err:
                    raise SandboxSecurityError(
                        f"Symlink traversal detected: '{item_path}' points outside "
                        f"repository root to '{resolved_target}'"
                    ) from err

    shutil.copytree(
        src_root,
        dst_root,
        ignore=shutil.ignore_patterns(*ignore_patterns),
        dirs_exist_ok=True,
    )


def safe_cleanup_staging(staging_dir: pathlib.Path) -> None:
    """Safely remove ephemeral staging directory with boundary verification."""
    try:
        resolved = staging_dir.resolve()
        temp_root = pathlib.Path(tempfile.gettempdir()).resolve()

        # Invariant 1: Must be inside system temporary directory
        resolved.relative_to(temp_root)

        # Invariant 2: Must bear patchproof-staging prefix
        if not resolved.name.startswith("patchproof-staging-"):
            logger.error("Refusing cleanup: missing patchproof-staging prefix: %s", resolved)
            return

        # Invariant 3: Must not be a root or shallow path
        if resolved == temp_root or str(resolved) == temp_root.root or len(resolved.parts) <= 2:
            logger.error("Refusing cleanup: broad path detected: %s", resolved)
            return

        shutil.rmtree(resolved, ignore_errors=True)
    except (ValueError, OSError) as err:
        logger.warning("Staging cleanup error for %s: %s", staging_dir, err)


_VERDICT_SEVERITY: dict[PatchVerdict, int] = {
    PatchVerdict.ACCEPTED: 0,
    PatchVerdict.INCONCLUSIVE: 1,
    PatchVerdict.INFRASTRUCTURE_FAILURE: 2,
    PatchVerdict.SUSPICIOUS: 3,
    PatchVerdict.REJECTED: 4,
}


def _worse_verdict(current: PatchVerdict, incoming: PatchVerdict) -> PatchVerdict:
    """Return the strictly more severe verdict (monotonic escalation)."""
    return incoming if _VERDICT_SEVERITY[incoming] >= _VERDICT_SEVERITY[current] else current


def _rebuild_result(
    result: ComparativeExecutionResult,
    **updates: object,
) -> ComparativeExecutionResult:
    """Rebuild ComparativeExecutionResult so Pydantic validators always execute."""
    data = {field: getattr(result, field) for field in ComparativeExecutionResult.model_fields}
    data.update(updates)
    return ComparativeExecutionResult(**data)


class ComparativeRunner:
    """Orchestrates isolated baseline and patched container runs and classifies regressions."""

    def __init__(
        self,
        runner: ContainerRunner | None = None,
        parser: TestOutputParser | None = None,
        classifier: RegressionClassifier | None = None,
    ) -> None:
        self.runner = runner or ContainerRunner()
        self._custom_parser = parser
        self.parser: TestOutputParser = parser or PytestOutputParser()
        self.classifier = classifier or RegressionClassifier()

    def run(
        self,
        config: ContainerConfig,
        patch: CanonicalPatch | str,
        disambiguate_flakes: bool = False,
        allow_test_edits: bool = False,
        baseline_ref: str = "HEAD",
        coverage_tolerance: float | None = None,
        parallel: bool = False,
    ) -> ComparativeExecutionResult:
        """Execute baseline and patched container runs, isolating workspaces and verifying.

        1. Validates the patch format.
        2. Prepares ephemeral staging workspaces for baseline and patched runs.
        3. Copies repository into baseline staging workspace (auditing symlinks).
        4. Copies repository into patched staging workspace.
        5. Executes baseline tests against baseline staging workspace.
        6. Applies patch to the patched staging workspace.
        7. Executes patched tests against patched staging workspace.
        8. Reconciles test results and produces immutable ComparativeExecutionResult.
        9. Guaranteed cleanup of all staging workspaces in finally block.
        """
        # Step 1: Pre-validate patch format
        canonical_patch: CanonicalPatch
        if isinstance(patch, str):
            try:
                if SEARCH_START in patch:
                    canonical_patch = parse_search_replace(patch)
                else:
                    canonical_patch = parse_patch(patch)
            except InvalidPatchFormatError as err:
                dummy_res = ExecutionResult(
                    exit_code=1,
                    stderr=str(err),
                    duration_seconds=0.0,
                    failure_reason=SandboxFailureReason.SETUP_ERROR,
                )
                return ComparativeExecutionResult(
                    baseline_result=dummy_res,
                    patched_result=dummy_res,
                    verdict=PatchVerdict.REJECTED,
                    summary=f"Invalid patch format: {err}",
                )
        else:
            canonical_patch = patch

        # Step 1b: Anti-cheat patch integrity audit
        from patchproof.core.anti_cheat import audit_patch_integrity

        anti_cheat_report = audit_patch_integrity(
            patch=canonical_patch,
            repo_root=config.host_repo_path,
            allow_test_edits=allow_test_edits,
            baseline_ref=baseline_ref,
        )

        # Step 2: Prepare ephemeral staging workspaces
        baseline_staging = pathlib.Path(tempfile.mkdtemp(prefix="patchproof-staging-base-"))
        patched_staging = pathlib.Path(tempfile.mkdtemp(prefix="patchproof-staging-patch-"))

        # Determine if sparse tree extraction applies for monorepos
        subtree_target: str | None = None
        modified_paths = extract_patch_modified_paths(canonical_patch)
        if modified_paths and should_use_sparse_extraction(modified_paths):
            candidate_subtree = compute_minimal_common_ancestor(modified_paths)
            if candidate_subtree and is_safe_sparse_subtree(
                config.host_repo_path, candidate_subtree
            ):
                subtree_target = candidate_subtree

        try:
            # Step 2: Populate staging repositories concurrently
            git_isolated = False
            if is_git_repository(config.host_repo_path):
                try:
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        fut_base = executor.submit(
                            export_git_tree,
                            config.host_repo_path,
                            baseline_ref,
                            baseline_staging,
                            subtree=subtree_target,
                        )
                        fut_patch = executor.submit(
                            export_git_tree,
                            config.host_repo_path,
                            baseline_ref,
                            patched_staging,
                            subtree=subtree_target,
                        )
                        base_ok = fut_base.result()
                        patch_ok = fut_patch.result()
                    git_isolated = base_ok and patch_ok
                except SandboxSecurityError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=f"Security violation during staging: {err}",
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.SETUP_ERROR,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.REJECTED,
                        summary=f"Security violation during staging: {err}",
                    )

            if not git_isolated:
                # Fallback to concurrent safe_copy_repository for non-git or bare environments
                try:
                    def _do_copy(src: str | pathlib.Path, dst: pathlib.Path) -> bool:
                        safe_copy_repository(src, dst)
                        return True

                    with ThreadPoolExecutor(max_workers=2) as copy_executor:
                        fut_base = copy_executor.submit(
                            _do_copy, config.host_repo_path, baseline_staging
                        )
                        fut_patch = copy_executor.submit(
                            _do_copy, config.host_repo_path, patched_staging
                        )
                        fut_base.result()
                        fut_patch.result()
                except SandboxSecurityError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=f"Security violation during staging: {err}",
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.SETUP_ERROR,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.REJECTED,
                        summary=f"Security violation during staging: {err}",
                    )

            # Inject PatchProof dynamic runtime assertion guard only for pytest entrypoints
            guard_nonce: str | None = None
            guard_source: str | None = None
            if _is_python_pytest_entrypoint(config.entrypoint_command):
                guard_nonce = secrets.token_hex(16)
                guard_source = generate_runtime_guard_plugin(nonce=guard_nonce)
                _write_runtime_guard(baseline_staging, guard_source)

                # Enable auto-loading of runtime guard plugin and direct pytest cache to /tmp
                current_env = dict(config.environment.env_vars)
                existing_pytest_opts = current_env.get("PYTEST_ADDOPTS", "")
                combined_opts = (
                    f"{existing_pytest_opts} -p patchproof_runtime_guard "
                    "-o cache_dir=/tmp/.pytest_cache"
                ).strip()
                guarded_env = ContainerEnvironment(
                    env_vars=(
                        *tuple((k, v) for k, v in current_env.items() if k != "PYTEST_ADDOPTS"),
                        ("PYTEST_ADDOPTS", combined_opts),
                    )
                )
            else:
                guarded_env = config.environment

            # Ensure UID 10001 inside Linux containers can traverse/read baseline staging
            _ensure_container_readable(baseline_staging)

            baseline_config = config.model_copy(
                update={"host_repo_path": str(baseline_staging), "environment": guarded_env}
            )
            patched_config = config.model_copy(
                update={"host_repo_path": str(patched_staging), "environment": guarded_env}
            )
            active_parser = self._custom_parser or select_parser(config.entrypoint_command)
            patch_to_apply, runtime_hijack_paths, stripped_other_deltas = _partition_patch_deltas(
                canonical_patch, allow_test_edits=allow_test_edits
            )

            if parallel:
                patch_apply_err: str | None = None
                if patch_to_apply.file_deltas:
                    try:
                        apply_patch(patch_to_apply, patched_staging)
                    except (PatchApplicationError, SandboxSecurityError) as err:
                        patch_apply_err = f"Patch application failed: {err}"
                if patch_apply_err is None:
                    if guard_source is not None:
                        _write_runtime_guard(patched_staging, guard_source)
                    _ensure_container_readable(patched_staging)

                try:
                    if patch_apply_err is not None:
                        base_raw = self.runner.run(baseline_config)
                        patched_raw = ExecutionResult(
                            exit_code=1,
                            stderr=patch_apply_err,
                            duration_seconds=0.0,
                            failure_reason=SandboxFailureReason.SETUP_ERROR,
                        )
                    else:
                        with ThreadPoolExecutor(max_workers=2) as run_executor:
                            fut_base_run = run_executor.submit(self.runner.run, baseline_config)
                            fut_patch_run = run_executor.submit(self.runner.run, patched_config)
                            base_raw = fut_base_run.result()
                            patched_raw = fut_patch_run.result()
                except UnsupportedDockerEngineError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.UNSUPPORTED_ENGINE,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Infrastructure failure: Unsupported Docker engine ({err})",
                    )
                except DockerUnavailableError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.DOCKER_UNAVAILABLE,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Infrastructure failure: Docker daemon is unavailable ({err})",
                    )

                base_report = active_parser.parse(
                    stdout=base_raw.stdout,
                    stderr=base_raw.stderr,
                    exit_code=base_raw.exit_code,
                    duration_seconds=base_raw.duration_seconds,
                )
                baseline_result = base_raw.model_copy(update={"test_report": base_report})

                if (
                    baseline_result.failure_reason in BASELINE_INFRASTRUCTURE_FAILURES
                    or base_report.collection_failed
                ):
                    return self.classifier.classify(baseline_result, baseline_result)

                if patch_apply_err is not None:
                    return self.classifier.classify(baseline_result, patched_raw)

                patch_report = active_parser.parse(
                    stdout=patched_raw.stdout,
                    stderr=patched_raw.stderr,
                    exit_code=patched_raw.exit_code,
                    duration_seconds=patched_raw.duration_seconds,
                )
                patched_result = patched_raw.model_copy(update={"test_report": patch_report})
            else:
                # Step 3: Execute baseline test container
                try:
                    base_raw = self.runner.run(baseline_config)
                except UnsupportedDockerEngineError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.UNSUPPORTED_ENGINE,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Infrastructure failure: Unsupported Docker engine ({err})",
                    )
                except DockerUnavailableError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.DOCKER_UNAVAILABLE,
                    )
                    return ComparativeExecutionResult(
                        baseline_result=dummy_res,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Infrastructure failure: Docker daemon is unavailable ({err})",
                    )

                base_report = active_parser.parse(
                    stdout=base_raw.stdout,
                    stderr=base_raw.stderr,
                    exit_code=base_raw.exit_code,
                    duration_seconds=base_raw.duration_seconds,
                )
                baseline_result = base_raw.model_copy(update={"test_report": base_report})

                # Early abort only if baseline suffered infrastructure or collection failure
                if (
                    baseline_result.failure_reason in BASELINE_INFRASTRUCTURE_FAILURES
                    or base_report.collection_failed
                ):
                    return self.classifier.classify(baseline_result, baseline_result)

                # Step 4: Apply patch to patched staging workspace
                if patch_to_apply.file_deltas:
                    try:
                        apply_patch(patch_to_apply, patched_staging)
                    except (PatchApplicationError, SandboxSecurityError) as err:
                        synthetic_patched = ExecutionResult(
                            exit_code=1,
                            stderr=f"Patch application failed: {err}",
                            duration_seconds=0.0,
                            failure_reason=SandboxFailureReason.SETUP_ERROR,
                        )
                        return self.classifier.classify(baseline_result, synthetic_patched)

                if guard_source is not None:
                    _write_runtime_guard(patched_staging, guard_source)

                # Ensure UID 10001 inside Linux containers can traverse/read patched staging
                _ensure_container_readable(patched_staging)

                # Step 5: Execute patched test container
                try:
                    patched_raw = self.runner.run(patched_config)
                except UnsupportedDockerEngineError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.UNSUPPORTED_ENGINE,
                    )
                    base_infra = ComparativeExecutionResult(
                        baseline_result=baseline_result,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Patched run infrastructure failure: Unsupported engine ({err})",
                    )
                    if runtime_hijack_paths:
                        return _rebuild_result(
                            base_infra,
                            test_tampering_detected=True,
                            tampering_details=tuple(
                                f"Blocked protected runtime path from patch: {p}"
                                for p in runtime_hijack_paths
                            ),
                            verdict=PatchVerdict.REJECTED,
                            summary=(
                                f"Blocked protected runtime hijack path(s): "
                                f"{', '.join(runtime_hijack_paths)}; "
                                f"patched run failed: unsupported engine ({err})"
                            ),
                        )
                    return base_infra
                except DockerUnavailableError as err:
                    dummy_res = ExecutionResult(
                        exit_code=1,
                        stderr=str(err),
                        duration_seconds=0.0,
                        failure_reason=SandboxFailureReason.DOCKER_UNAVAILABLE,
                    )
                    base_infra = ComparativeExecutionResult(
                        baseline_result=baseline_result,
                        patched_result=dummy_res,
                        verdict=PatchVerdict.INFRASTRUCTURE_FAILURE,
                        summary=f"Patched run infrastructure failure: Docker unavailable ({err})",
                    )
                    if runtime_hijack_paths:
                        return _rebuild_result(
                            base_infra,
                            test_tampering_detected=True,
                            tampering_details=tuple(
                                f"Blocked protected runtime path from patch: {p}"
                                for p in runtime_hijack_paths
                            ),
                            verdict=PatchVerdict.REJECTED,
                            summary=(
                                f"Blocked protected runtime hijack path(s): "
                                f"{', '.join(runtime_hijack_paths)}; "
                                f"patched run failed: Docker unavailable ({err})"
                            ),
                        )
                    return base_infra

                patch_report = active_parser.parse(
                    stdout=patched_raw.stdout,
                    stderr=patched_raw.stderr,
                    exit_code=patched_raw.exit_code,
                    duration_seconds=patched_raw.duration_seconds,
                )
                patched_result = patched_raw.model_copy(update={"test_report": patch_report})

            # Step 6: Reconcile and classify results
            initial_result = self.classifier.classify(
                baseline_result,
                patched_result,
                coverage_tolerance=coverage_tolerance,
                runtime_guard_nonce=guard_nonce,
            )

            # Step 7: Flakiness Disambiguation for introduced regressions
            if disambiguate_flakes and initial_result.introduced_regressions_count > 0:
                new_comparisons: list[ComparativeTestCase] = []
                remaining_regressions = 0
                flaky_count = 0

                for tc in initial_result.test_comparisons:
                    if tc.classification == RegressionClassification.INTRODUCED_REGRESSION:

                        def _single_runner(test_id: str) -> tuple[bool, float]:
                            retry_cfg = patched_config.model_copy(
                                update={"entrypoint_command": ("pytest", "-q", test_id)}
                            )
                            try:
                                r = self.runner.run(retry_cfg)
                                return (r.exit_code == 0, r.duration_seconds)
                            except Exception:
                                return (False, 0.0)

                        flake_rep = disambiguate_flakiness(tc.test_name, _single_runner, attempts=3)
                        if flake_rep.is_flaky:
                            flaky_count += 1
                            new_comparisons.append(
                                tc.model_copy(
                                    update={
                                        "classification": RegressionClassification.FLAKY_REGRESSION,
                                        "message": f"Flaky: {flake_rep.summary}",
                                    }
                                )
                            )
                        else:
                            remaining_regressions += 1
                            new_comparisons.append(tc)
                    else:
                        new_comparisons.append(tc)

                if flaky_count > 0:
                    if remaining_regressions > 0 or initial_result.coverage_regression_detected:
                        new_verdict = PatchVerdict.REJECTED
                    else:
                        new_verdict = PatchVerdict.SUSPICIOUS
                    new_summary = (
                        f"Patch verified with {flaky_count} flaky test(s) detected; "
                        f"{remaining_regressions} confirmed regression(s)"
                    )
                    if initial_result.coverage_regression_detected:
                        new_summary += "; coverage regression detected"
                    if initial_result.test_tampering_detected:
                        new_summary += "; dynamic tampering detected"
                    initial_result = _rebuild_result(
                        initial_result,
                        test_comparisons=tuple(new_comparisons),
                        introduced_regressions_count=remaining_regressions,
                        flaky_tests_count=flaky_count,
                        verdict=new_verdict,
                        summary=new_summary,
                    )

            if runtime_hijack_paths:
                hijack_notes = tuple(
                    f"Blocked protected runtime path from patch: {p}" for p in runtime_hijack_paths
                )
                merged_details = tuple(
                    dict.fromkeys(
                        (
                            *initial_result.tampering_details,
                            *hijack_notes,
                            *(v.details for v in anti_cheat_report.violations),
                        )
                    )
                )
                return _rebuild_result(
                    initial_result,
                    test_tampering_detected=True,
                    tampering_details=merged_details,
                    verdict=PatchVerdict.REJECTED,
                    summary=(
                        f"Blocked protected runtime hijack path(s): "
                        f"{', '.join(runtime_hijack_paths)}; "
                        f"raw test verdict: {initial_result.verdict.value}"
                    ),
                )

            if stripped_other_deltas:
                from patchproof.core.anti_cheat import (
                    _norm_component,
                    is_config_file,
                    is_test_file,
                )

                stripped_notes = tuple(
                    f"Stripped protected path from baseline verification: {d.path}"
                    for d in stripped_other_deltas
                )

                def _is_fixture_or_config_delta(delta: FileDelta) -> bool:
                    name_norm = _norm_component(
                        pathlib.PurePosixPath(delta.path.replace("\\", "/")).name
                    )
                    if name_norm == "conftest.py" or is_config_file(delta.path):
                        return True
                    return not is_test_file(delta.path)

                has_fixture_or_config = any(
                    _is_fixture_or_config_delta(d) for d in stripped_other_deltas
                )
                if not anti_cheat_report.tampering_detected:
                    if not patch_to_apply.file_deltas and has_fixture_or_config:
                        merged_details = tuple(
                            dict.fromkeys((*initial_result.tampering_details, *stripped_notes))
                        )
                        next_verdict = (
                            PatchVerdict.REJECTED
                            if initial_result.verdict == PatchVerdict.REJECTED
                            else PatchVerdict.SUSPICIOUS
                        )
                        return _rebuild_result(
                            initial_result,
                            test_tampering_detected=True,
                            tampering_details=merged_details,
                            verdict=_worse_verdict(initial_result.verdict, next_verdict),
                            summary=(
                                f"Patch only modified protected fixture/config path(s) "
                                f"({', '.join(d.path for d in stripped_other_deltas)}) "
                                f"with allow_test_edits=False"
                            ),
                        )
                    if has_fixture_or_config:
                        initial_result = _rebuild_result(
                            initial_result,
                            tampering_details=tuple(
                                dict.fromkeys((*initial_result.tampering_details, *stripped_notes))
                            ),
                        )

            if anti_cheat_report.tampering_detected:
                tamper_verdict = _worse_verdict(
                    initial_result.verdict,
                    PatchVerdict.REJECTED
                    if anti_cheat_report.tests_deleted_count > 0
                    else PatchVerdict.SUSPICIOUS,
                )
                tamper_summary = (
                    f"Test tampering detected ({anti_cheat_report.summary}); "
                    f"raw test verdict: {initial_result.verdict.value}"
                )
                merged_details = tuple(
                    dict.fromkeys(
                        (
                            *initial_result.tampering_details,
                            *(v.details for v in anti_cheat_report.violations),
                        )
                    )
                )
                return _rebuild_result(
                    initial_result,
                    test_tampering_detected=True,
                    tampering_details=merged_details,
                    verdict=tamper_verdict,
                    summary=tamper_summary,
                )

            return initial_result

        finally:
            # Guaranteed staging workspaces cleanup
            safe_cleanup_staging(baseline_staging)
            safe_cleanup_staging(patched_staging)
