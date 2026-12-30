"""Unified verification orchestration service shared across CLI and MCP interfaces."""

from __future__ import annotations

import pathlib
import subprocess
from dataclasses import dataclass

from patchproof.core.detector import ProjectKind, detect_project_stack
from patchproof.core.normalizer import parse_patch
from patchproof.core.slicer import slice_test_suite
from patchproof.exceptions import SandboxSecurityError
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ContainerConfig,
    ContainerEnvironment,
    ResourceLimits,
)
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.docker_cli import parse_test_command
from patchproof.sandbox.setup_runner import ensure_dependency_image


class VerificationConfigurationError(ValueError):
    """Raised when verification request parameters or environment configuration are invalid."""


_MIN_PYTHON_HASH_SEED = 0
_MAX_PYTHON_HASH_SEED = 4_294_967_295
_MIN_MEMORY_LIMIT_MB = 128
_MAX_MEMORY_LIMIT_MB = 4096


def _validate_memory_limit_mb(memory_limit_mb: object) -> int:
    """Validate container memory limit as an exact int in [128, 4096]."""
    if (
        type(memory_limit_mb) is not int
        or memory_limit_mb < _MIN_MEMORY_LIMIT_MB
        or memory_limit_mb > _MAX_MEMORY_LIMIT_MB
    ):
        raise VerificationConfigurationError(
            f"memory_limit_mb must be an exact int between {_MIN_MEMORY_LIMIT_MB} "
            f"and {_MAX_MEMORY_LIMIT_MB}, got {memory_limit_mb!r}"
        )
    return memory_limit_mb


def _validate_python_hash_seed(seed: object) -> int | None:
    """Validate an optional PYTHONHASHSEED as an exact int in [0, 4294967295]."""
    if seed is None:
        return None
    if type(seed) is not int or seed < _MIN_PYTHON_HASH_SEED or seed > _MAX_PYTHON_HASH_SEED:
        raise VerificationConfigurationError(
            "python_hash_seed must be an exact int between 0 and 4294967295, "
            f"got {seed!r}"
        )
    return seed


@dataclass(frozen=True)
class VerificationRequest:
    """Immutable request describing a single comparative patch verification run."""

    repo_path: pathlib.Path
    patch_content: str
    image: str | None = None
    test_command: str | None = None
    timeout_seconds: float = 15.0
    slice_tests: bool = False
    disambiguate_flakes: bool = False
    allow_test_edits: bool = False
    baseline_ref: str = "HEAD"
    coverage_tolerance: float | None = None
    auto_deps: bool = True
    parallel: bool = False
    python_hash_seed: int | None = None
    memory_limit_mb: int = 1024

    def __post_init__(self) -> None:
        _validate_python_hash_seed(self.python_hash_seed)
        _validate_memory_limit_mb(self.memory_limit_mb)


@dataclass(frozen=True)
class VerificationOutcome:
    """Result and resolved execution metadata returned by VerificationService.verify()."""

    result: ComparativeExecutionResult
    resolved_image: str
    entrypoint_command: tuple[str, ...]
    sliced_test_count: int | None = None
    slice_duration_ms: float | None = None
    used_cached_dep_image: bool = False
    python_hash_seed: int | None = None

    def __post_init__(self) -> None:
        _validate_python_hash_seed(self.python_hash_seed)


def _filter_paths_in_baseline_ref(
    repo_path: pathlib.Path,
    baseline_ref: str,
    paths: tuple[str, ...],
) -> tuple[str, ...]:
    """Keep only sliced test paths that exist in ``baseline_ref`` when in a Git repo."""
    if not paths:
        return paths
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "ls-tree", "-r", "--name-only", baseline_ref],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return paths
    if proc.returncode != 0:
        return paths
    tracked = {line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()}
    return tuple(p for p in paths if p.replace("\\", "/") in tracked)


class VerificationService:
    """Shared orchestration layer resolving stack, slicing, dependencies, and sandbox execution."""

    def __init__(self, runner: ComparativeRunner | None = None) -> None:
        self.runner = runner or ComparativeRunner()

    def resolve_config(
        self,
        request: VerificationRequest,
    ) -> tuple[ContainerConfig, int | None, float | None, bool]:
        """Resolve ContainerConfig and metadata from a VerificationRequest."""
        if request.timeout_seconds <= 0.0 or request.timeout_seconds > 300.0:
            raise VerificationConfigurationError(
                f"timeout must be between 0.1 and 300.0s, got {request.timeout_seconds}"
            )
        if request.coverage_tolerance is not None and request.coverage_tolerance < 0.0:
            raise VerificationConfigurationError(
                f"coverage tolerance must be >= 0.0, got {request.coverage_tolerance}"
            )
        seed = _validate_python_hash_seed(request.python_hash_seed)
        memory_mb = _validate_memory_limit_mb(request.memory_limit_mb)

        project_profile = detect_project_stack(request.repo_path)
        if request.image is not None:
            resolved_image = request.image
        elif project_profile.default_image is not None:
            resolved_image = project_profile.default_image
        else:
            raise VerificationConfigurationError(
                f"verification for {project_profile.kind.value} projects "
                "requires --image <runner-image> (no default container image is bundled in v0.3.0)"
            )

        entrypoint_cmd: tuple[str, ...]
        if request.test_command is not None:
            try:
                entrypoint_cmd = parse_test_command(request.test_command)
            except SandboxSecurityError as err:
                raise VerificationConfigurationError(f"invalid test command: {err}") from err
        else:
            entrypoint_cmd = project_profile.default_test_command

        sliced_test_count: int | None = None
        slice_duration_ms: float | None = None
        if request.slice_tests and request.test_command is None:
            try:
                can_p = parse_patch(request.patch_content)
                slice_res = slice_test_suite(request.repo_path, can_p)
                if not slice_res.is_full_suite_fallback and slice_res.selected_test_paths:
                    selected = _filter_paths_in_baseline_ref(
                        request.repo_path,
                        request.baseline_ref,
                        slice_res.selected_test_paths,
                    )
                    if selected:
                        entrypoint_cmd = (
                            entrypoint_cmd[0],
                            "-v",
                            "-rA",
                            *selected,
                        )
                        sliced_test_count = len(selected)
                        slice_duration_ms = slice_res.duration_ms
            except Exception:
                pass

        used_cached_dep_image = False
        if (
            request.image is None
            and project_profile.kind == ProjectKind.PYTHON
            and project_profile.default_image is not None
            and request.auto_deps
        ):
            dep_image = ensure_dependency_image(
                request.repo_path,
                base_image=project_profile.default_image,
            )
            if dep_image != resolved_image:
                used_cached_dep_image = True
            resolved_image = dep_image

        env_vars: tuple[tuple[str, str], ...] = (
            (("PYTHONHASHSEED", str(seed)),) if seed is not None else ()
        )
        try:
            config = ContainerConfig(
                host_repo_path=str(request.repo_path),
                image=resolved_image,
                resources=ResourceLimits(
                    timeout_seconds=request.timeout_seconds,
                    memory_limit_mb=memory_mb,
                ),
                entrypoint_command=entrypoint_cmd,
                environment=ContainerEnvironment(env_vars=env_vars),
            )
        except Exception as err:
            raise VerificationConfigurationError(f"configuration error: {err}") from err

        return config, sliced_test_count, slice_duration_ms, used_cached_dep_image

    def verify(self, request: VerificationRequest) -> VerificationOutcome:
        """Resolve execution configuration and run comparative verification."""
        config, sliced_count, slice_ms, used_dep_image = self.resolve_config(request)
        result = self.runner.run(
            config,
            request.patch_content,
            disambiguate_flakes=request.disambiguate_flakes,
            allow_test_edits=request.allow_test_edits,
            baseline_ref=request.baseline_ref,
            coverage_tolerance=request.coverage_tolerance,
            parallel=request.parallel,
        )
        return VerificationOutcome(
            result=result,
            resolved_image=config.image,
            entrypoint_command=config.entrypoint_command,
            sliced_test_count=sliced_count,
            slice_duration_ms=slice_ms,
            used_cached_dep_image=used_dep_image,
            python_hash_seed=request.python_hash_seed,
        )
