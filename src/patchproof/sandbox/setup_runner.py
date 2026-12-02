"""Runner image build and lifecycle management for PatchProof."""

from __future__ import annotations

import logging
import pathlib
import platform
import shutil
import subprocess
import sys
from typing import IO

from patchproof.exceptions import DockerUnavailableError
from patchproof.sandbox.deps import compute_deps_cache_key, extract_python_dependencies
from patchproof.sandbox.docker_cli import DockerPreflight

logger = logging.getLogger(__name__)

DEFAULT_RUNNER_TAG = "patchproof-runner-python:3.11"
DEFAULT_DOCKERFILE_PATH = pathlib.Path("docker/runner.Dockerfile")


def resolve_default_dockerfile() -> pathlib.Path:
    """Locate the default runner Dockerfile in the project or package hierarchy."""
    # Check 1: Relative to current working directory
    cwd_candidate = pathlib.Path.cwd() / DEFAULT_DOCKERFILE_PATH
    if cwd_candidate.exists() and cwd_candidate.is_file():
        return cwd_candidate.resolve()

    # Check 2: Bundled inside patchproof package (e.g. installed package in site-packages)
    bundled_candidate = (
        pathlib.Path(__file__).resolve().parent.parent / "docker" / "runner.Dockerfile"
    )
    if bundled_candidate.exists() and bundled_candidate.is_file():
        return bundled_candidate.resolve()

    # Check 3: Relative to patchproof package root (e.g. source checkout)
    package_dir = pathlib.Path(__file__).resolve().parent.parent.parent.parent
    pkg_candidate = package_dir / DEFAULT_DOCKERFILE_PATH
    if pkg_candidate.exists() and pkg_candidate.is_file():
        return pkg_candidate.resolve()

    # Fallback to direct path representation
    return DEFAULT_DOCKERFILE_PATH.resolve()


def build_runner_image(
    image_tag: str = DEFAULT_RUNNER_TAG,
    dockerfile_path: pathlib.Path | str | None = None,
    no_cache: bool = False,
    quiet: bool = False,
    timeout_seconds: float | None = 600.0,
    stdout_stream: IO[str] | object | None = None,
    stderr_stream: IO[str] | object | None = None,
) -> int:
    """Build the standard PatchProof runner container image locally using Docker CLI.

    Args:
        image_tag: The Docker image tag to assign (default: 'patchproof-runner-python:3.11').
        dockerfile_path: Path to the runner Dockerfile (default: auto-detected).
        no_cache: If True, passes --no-cache to docker build.
        quiet: If True, suppresses non-error output.
        stdout_stream: Stream to direct build stdout (defaults to sys.stdout).
        stderr_stream: Stream to direct build stderr (defaults to sys.stderr).

    Returns:
        0 on success, non-zero exit code on failure.
    """
    out = stdout_stream or sys.stdout
    err = stderr_stream or sys.stderr

    # Step 1: Preflight check for Docker CLI and daemon
    preflight = DockerPreflight(timeout_seconds=5.0)
    try:
        preflight.check()
    except DockerUnavailableError as exc:
        msg = (
            f"Error: Docker is unavailable: {exc}\n"
            "Remediation: Verify Docker Desktop or the docker daemon is installed and running.\n"
        )
        if hasattr(err, "write"):
            err.write(msg)
        return 1
    except Exception as exc:
        msg = f"Error: Docker preflight check failed: {exc}\n"
        if hasattr(err, "write"):
            err.write(msg)
        return 1

    # Step 2: Resolve Dockerfile path
    if dockerfile_path is None:
        resolved_dockerfile = resolve_default_dockerfile()
    else:
        resolved_dockerfile = pathlib.Path(dockerfile_path).resolve()

    if not resolved_dockerfile.exists() or not resolved_dockerfile.is_file():
        msg = (
            f"Error: Runner Dockerfile not found at '{resolved_dockerfile}'.\n"
            "Remediation: Ensure 'docker/runner.Dockerfile' exists in the repository root.\n"
        )
        if hasattr(err, "write"):
            err.write(msg)
        return 1

    # Step 3: Determine build context directory
    # Build context should be the parent repository root of the dockerfile
    context_dir = resolved_dockerfile.parent.parent
    if not (context_dir / "docker").exists():
        context_dir = resolved_dockerfile.parent

    arch = platform.machine()
    if not quiet and hasattr(out, "write"):
        out.write(
            f"Building PatchProof runner image '{image_tag}' (arch: {arch})\n"
            f"Dockerfile: {resolved_dockerfile}\n"
            f"Context:    {context_dir}\n"
        )

    # Step 4: Construct hardened argument vector (shell=False)
    docker_bin = shutil.which("docker") or "docker"
    build_cmd = [
        docker_bin,
        "build",
        "-t",
        image_tag,
        "-f",
        str(resolved_dockerfile),
    ]
    if no_cache:
        build_cmd.append("--no-cache")
    build_cmd.append(str(context_dir))

    # Step 5: Execute build with bound subprocess
    try:
        result = subprocess.run(
            build_cmd,
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        if result.stdout and not quiet and hasattr(out, "write"):
            out.write(result.stdout)
    except subprocess.TimeoutExpired:
        if hasattr(err, "write"):
            err.write(f"Error: docker build timed out after {timeout_seconds} seconds.\n")
        return 1
    except FileNotFoundError:
        if hasattr(err, "write"):
            err.write("Error: 'docker' executable not found on system PATH.\n")
        return 1
    except OSError as exc:
        if hasattr(err, "write"):
            err.write(f"Error executing docker build: {exc}\n")
        return 1

    if result.returncode == 0:
        if not quiet and hasattr(out, "write"):
            out.write(f"\nSuccessfully built and tagged runner image: {image_tag}\n")
        return 0

    if hasattr(err, "write"):
        err.write(f"\nError: docker build failed with exit code {result.returncode}\n")
        if result.stderr:
            err.write(result.stderr)
    return result.returncode


def generate_ephemeral_dockerfile(
    repo_path: pathlib.Path | str,
    base_image: str = DEFAULT_RUNNER_TAG,
) -> tuple[str, list[pathlib.Path]]:
    """Generate layered Dockerfile caching repository dependencies for zero-network execution."""
    root = pathlib.Path(repo_path).resolve()
    manifests: list[pathlib.Path] = []
    copy_lines: list[str] = []
    install_cmds: list[str] = []

    req_txt = root / "requirements.txt"
    if req_txt.is_file():
        manifests.append(req_txt)
        copy_lines.append("COPY requirements.txt /tmp/build_deps/requirements.txt")
        install_cmds.append("pip install --no-cache-dir -r /tmp/build_deps/requirements.txt")

    req_dev = root / "requirements-dev.txt"
    if req_dev.is_file():
        manifests.append(req_dev)
        copy_lines.append("COPY requirements-dev.txt /tmp/build_deps/requirements-dev.txt")
        install_cmds.append("pip install --no-cache-dir -r /tmp/build_deps/requirements-dev.txt")

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        manifests.append(pyproject)
        copy_lines.append("COPY pyproject.toml /tmp/build_deps/pyproject.toml")
        install_cmds.append("pip install --no-cache-dir . || true")

    setup_py = root / "setup.py"
    if setup_py.is_file():
        manifests.append(setup_py)
        copy_lines.append("COPY setup.py /tmp/build_deps/setup.py")

    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        manifests.append(setup_cfg)
        copy_lines.append("COPY setup.cfg /tmp/build_deps/setup.cfg")

    copy_block = "\n".join(copy_lines)
    install_block = " && ".join(install_cmds) if install_cmds else "true"

    dockerfile_content = f"""# Auto-generated by PatchProof Dependency Pre-Cache Engine
FROM {base_image}

USER root
WORKDIR /tmp/build_deps
{copy_block}

RUN {install_block} \\
    && rm -rf /tmp/build_deps /root/.cache

USER 10001:10001
WORKDIR /workspace
"""
    return dockerfile_content, manifests


def build_runner_from_repo(
    repo_path: pathlib.Path | str,
    image_tag: str | None = None,
    base_image: str = DEFAULT_RUNNER_TAG,
    no_cache: bool = False,
    quiet: bool = False,
    timeout_seconds: float | None = 600.0,
    stdout_stream: IO[str] | object | None = None,
    stderr_stream: IO[str] | object | None = None,
) -> tuple[int, str]:
    """Build a hardened, project-specific runner image with pre-cached dependencies."""
    root = pathlib.Path(repo_path).resolve()
    repo_clean_name = root.name.lower().replace(" ", "-").replace("_", "-")
    tag = image_tag or f"patchproof-runner-{repo_clean_name}:latest"

    dockerfile_content, manifests = generate_ephemeral_dockerfile(root, base_image=base_image)

    import tempfile
    with tempfile.TemporaryDirectory(prefix="patchproof-repo-runner-") as tmp_dir:
        tmp_path = pathlib.Path(tmp_dir)
        df_path = tmp_path / "Dockerfile"
        df_path.write_text(dockerfile_content, encoding="utf-8")

        for m in manifests:
            shutil.copy2(m, tmp_path / m.name)

        exit_code = build_runner_image(
            image_tag=tag,
            dockerfile_path=df_path,
            no_cache=no_cache,
            quiet=quiet,
            timeout_seconds=timeout_seconds,
            stdout_stream=stdout_stream,
            stderr_stream=stderr_stream,
        )
        return exit_code, tag


def _docker_image_inspect(image_tag: str, fmt: str) -> subprocess.CompletedProcess[str]:
    """Run `docker image inspect` with timeout/OSError mapped to DockerUnavailableError."""
    try:
        return subprocess.run(
            ["docker", "image", "inspect", "--format", fmt, image_tag],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10.0,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise DockerUnavailableError(
            f"Docker daemon timed out or failed inspecting image '{image_tag}'."
        ) from exc


def ensure_dependency_image(
    repo_path: pathlib.Path | str,
    base_image: str = DEFAULT_RUNNER_TAG,
    timeout_seconds: float | None = 600.0,
    stdout_stream: IO[str] | object | None = None,
    stderr_stream: IO[str] | object | None = None,
) -> str:
    """Resolve and cache a hardened runner image with baseline Python dependencies.

    Returns base_image immediately if no third-party dependencies are declared.
    Uses a controlled temporary build context containing only a generated
    requirements file and Dockerfile (never mounting or copying the repo).
    """
    specs = extract_python_dependencies(repo_path)
    if not specs:
        return base_image

    out = stdout_stream or sys.stdout
    err = stderr_stream or sys.stderr

    DockerPreflight(timeout_seconds=5.0).check()

    # Inspect base image ID; build base_image if absent
    base_inspect = _docker_image_inspect(base_image, "{{.Id}}")

    if base_inspect.returncode != 0 or not base_inspect.stdout.strip():
        build_rc = build_runner_image(
            image_tag=base_image,
            quiet=True,
            timeout_seconds=timeout_seconds,
            stdout_stream=out,
            stderr_stream=err,
        )
        if build_rc != 0:
            raise DockerUnavailableError(
                f"Failed to build base runner image '{base_image}' (exit code {build_rc})."
            )
        base_inspect = _docker_image_inspect(base_image, "{{.Id}}")

    base_id = base_inspect.stdout.strip() or base_image
    cache_key = compute_deps_cache_key(base_id, specs)
    target_tag = f"patchproof-runner-deps:{cache_key}"

    cache_inspect = _docker_image_inspect(target_tag, "{{.Id}}")
    if cache_inspect.returncode == 0:
        return target_tag

    import tempfile

    arch_inspect = _docker_image_inspect(base_image, "{{.Architecture}}")
    arch = arch_inspect.stdout.strip().lower() if arch_inspect.returncode == 0 else "amd64"
    if arch in ("arm64", "aarch64"):
        platform_tags = [
            "--platform", "manylinux2014_aarch64",
            "--platform", "manylinux_2_17_aarch64",
            "--platform", "manylinux_2_28_aarch64",
            "--platform", "linux_aarch64",
        ]
    else:
        platform_tags = [
            "--platform", "manylinux2014_x86_64",
            "--platform", "manylinux_2_17_x86_64",
            "--platform", "manylinux_2_28_x86_64",
            "--platform", "linux_x86_64",
        ]

    dockerfile_content = (
        f"FROM {base_image}\n"
        "USER root\n"
        "COPY requirements.patchproof.txt /tmp/requirements.patchproof.txt\n"
        "COPY wheelhouse /tmp/wheelhouse\n"
        "RUN pip install --no-cache-dir --no-index --find-links=/tmp/wheelhouse "
        "--only-binary=:all: -r /tmp/requirements.patchproof.txt "
        "&& rm -rf /tmp/wheelhouse /tmp/requirements.patchproof.txt /root/.cache\n"
        "USER 10001:10001\n"
        "WORKDIR /workspace\n"
    )
    reqs_content = "\n".join(specs) + "\n"

    with tempfile.TemporaryDirectory(prefix="patchproof-deps-build-") as tmp_dir:
        tmp_path = pathlib.Path(tmp_dir)
        df_path = tmp_path / "Dockerfile"
        reqs_path = tmp_path / "requirements.patchproof.txt"
        wheelhouse_dir = tmp_path / "wheelhouse"
        wheelhouse_dir.mkdir(parents=True, exist_ok=True)
        df_path.write_text(dockerfile_content, encoding="utf-8")
        reqs_path.write_text(reqs_content, encoding="utf-8")

        try:
            dl_res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "download",
                    "--only-binary=:all:",
                    *platform_tags,
                    "--python-version",
                    "3.11",
                    "--implementation",
                    "cp",
                    "--abi",
                    "cp311",
                    "--dest",
                    str(wheelhouse_dir),
                    "-r",
                    str(reqs_path),
                ],
                capture_output=True,
                text=True,
                shell=False,
                timeout=timeout_seconds,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise DockerUnavailableError(
                f"Failed to download binary wheels for '{target_tag}'."
            ) from exc
        if dl_res.returncode != 0:
            err_tail = "\n".join((dl_res.stderr or dl_res.stdout or "").splitlines()[-10:])
            raise DockerUnavailableError(
                f"Failed to download binary wheels for '{target_tag}': {err_tail}"
            )

        try:
            res = subprocess.run(
                [
                    "docker",
                    "build",
                    "--network",
                    "none",
                    "-t",
                    target_tag,
                    "-f",
                    str(df_path),
                    str(tmp_path),
                ],
                capture_output=True,
                text=True,
                shell=False,
                timeout=timeout_seconds,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise DockerUnavailableError(
                f"Docker daemon timed out or failed building dependency image '{target_tag}'."
            ) from exc
        if res.returncode != 0:
            err_tail = "\n".join((res.stderr or res.stdout or "").splitlines()[-10:])
            raise DockerUnavailableError(
                f"Failed to build dependency runner image '{target_tag}': {err_tail}"
            )

    return target_tag
