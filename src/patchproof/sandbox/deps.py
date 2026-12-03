"""Python dependency manifest extraction, PEP 508 validation, and cache-key computation."""

from __future__ import annotations

import configparser
import hashlib
import pathlib
import re
import subprocess
import tomllib

from patchproof.core.git_provider import is_git_repository
from patchproof.exceptions import SandboxSecurityError

RECOGNIZED_TEST_GROUPS = ("dev", "test", "tests", "testing")
REQUIREMENT_FILES = ("requirements.txt", "requirements-dev.txt")

# Strict PEP 508 subset: name[extras] (version_spec)? (; env_marker)?
# Deliberately excludes direct URLs (@ https://...), VCS (git+...), local paths, and pip flags.
_PEP508_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_PEP508_EXTRAS = rf"(?:\[\s*{_PEP508_NAME}(?:\s*,\s*{_PEP508_NAME})*\s*\])?"
_PEP508_VER = (
    r"(?:\s*(?:\(\s*)?(?:===|==|!=|<=|>=|~=|<|>)\s*[A-Za-z0-9.*+_!-]+"
    r"(?:\s*,\s*(?:===|==|!=|<=|>=|~=|<|>)\s*[A-Za-z0-9.*+_!-]+)*\s*(?:\))?)?"
)
_PEP508_MARKER = r"(?:\s*;\s*[A-Za-z0-9_.\s<>=!~()'\"-]+)?"
_SAFE_PEP508_RE = re.compile(rf"^{_PEP508_NAME}{_PEP508_EXTRAS}{_PEP508_VER}{_PEP508_MARKER}$")

_PROHIBITED_FRAGMENTS = ("@", "://", "git+", "hg+", "svn+", "bzr+", ";rm", "&&", "||", "`", "$(")


def validate_pep508_requirement(raw_spec: str) -> str:
    """Validate that a requirement string is a safe PyPI PEP 508 specifier.

    Rejects pip flags, direct URLs, VCS references, editable/local paths, and shell metacharacters.
    """
    spec = raw_spec.strip()
    if not spec:
        raise SandboxSecurityError("Empty dependency specifier is not permitted")

    lowered = spec.lower()
    if spec.startswith("-") or spec.startswith(".") or spec.startswith("/") or "\\" in spec:
        raise SandboxSecurityError(
            f"Unsupported local path or pip flag in dependency manifest: '{spec}'"
        )

    if any(frag in lowered for frag in _PROHIBITED_FRAGMENTS):
        raise SandboxSecurityError(
            f"Prohibited URL, VCS, or shell construct in dependency manifest: '{spec}'"
        )

    if not _SAFE_PEP508_RE.match(spec):
        raise SandboxSecurityError(
            f"Dependency specifier outside supported safe PEP 508 grammar: '{spec}'"
        )

    return spec


def _read_manifest_from_repo(repo_root: pathlib.Path, rel_path: str, use_git: bool) -> str | None:
    """Read manifest content from git HEAD when available, otherwise from working tree."""
    if use_git:
        try:
            res = subprocess.run(
                ["git", "show", f"HEAD:{rel_path}"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                shell=False,
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0:
                return res.stdout
            return None
        except (subprocess.TimeoutExpired, OSError):
            return None

    target = repo_root / rel_path
    if target.is_file():
        return target.read_text(encoding="utf-8")
    return None


def _parse_pyproject_deps(content: str) -> list[str]:
    """Extract core and test/dev dependency specifiers from pyproject.toml using tomllib."""
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as err:
        raise SandboxSecurityError(f"Invalid pyproject.toml in baseline repository: {err}") from err

    collected: list[str] = []
    project = data.get("project")
    if isinstance(project, dict):
        core_deps = project.get("dependencies", [])
        if isinstance(core_deps, list):
            collected.extend(str(d) for d in core_deps)

        opt_deps = project.get("optional-dependencies", {})
        if isinstance(opt_deps, dict):
            for group in RECOGNIZED_TEST_GROUPS:
                grp_list = opt_deps.get(group, [])
                if isinstance(grp_list, list):
                    collected.extend(str(d) for d in grp_list)

    dep_groups = data.get("dependency-groups", {})
    if isinstance(dep_groups, dict):
        for group in RECOGNIZED_TEST_GROUPS:
            grp_list = dep_groups.get(group, [])
            if isinstance(grp_list, list):
                for item in grp_list:
                    if isinstance(item, str):
                        collected.append(item)

    return collected


_SELF_EDITABLE_RE = re.compile(
    rf"^(?:(?:-e|--editable)\s+)?\.{_PEP508_EXTRAS}$"
)


def _parse_requirements_lines(content: str) -> list[str]:
    """Extract requirement lines from a requirements*.txt manifest, stripping comments."""
    collected: list[str] = []
    for raw_line in content.splitlines():
        # Strip inline comments preceded by whitespace
        line = re.sub(r"\s+#.*$", "", raw_line).strip()
        if not line or line.startswith("#"):
            continue
        # Self-referential editable/local installs (e.g. `-e .` or `-e .[dev]`)
        # are already mounted at /workspace in the sandbox container.
        if _SELF_EDITABLE_RE.match(line):
            continue
        collected.append(line)
    return collected


def _parse_setup_cfg_deps(content: str) -> list[str]:
    """Extract install_requires and test/dev extras_require from setup.cfg."""
    parser = configparser.ConfigParser()
    try:
        parser.read_string(content)
    except configparser.Error as err:
        raise SandboxSecurityError(f"Invalid setup.cfg in baseline repository: {err}") from err

    collected: list[str] = []
    if parser.has_option("options", "install_requires"):
        collected.extend(_parse_requirements_lines(parser.get("options", "install_requires")))

    if parser.has_section("options.extras_require"):
        for group in RECOGNIZED_TEST_GROUPS:
            if parser.has_option("options.extras_require", group):
                collected.extend(
                    _parse_requirements_lines(parser.get("options.extras_require", group))
                )
    return collected


def extract_python_dependencies(repo_path: pathlib.Path | str) -> tuple[str, ...]:
    """Extract and validate baseline Python dependencies from repository manifests.

    Reads from git HEAD when inside a Git repository so untrusted working-tree
    or patch edits cannot inject unapproved packages into the runner image.
    """
    root = pathlib.Path(repo_path).resolve()
    use_git = is_git_repository(root)
    if use_git:
        # Confirm HEAD exists; an empty git init without commits falls back to worktree
        head_check = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            shell=False,
            timeout=5.0,
            check=False,
        )
        if head_check.returncode != 0:
            use_git = False

    raw_specs: list[str] = []

    pyproject_content = _read_manifest_from_repo(root, "pyproject.toml", use_git)
    if pyproject_content is not None:
        raw_specs.extend(_parse_pyproject_deps(pyproject_content))

    for req_file in REQUIREMENT_FILES:
        req_content = _read_manifest_from_repo(root, req_file, use_git)
        if req_content is not None:
            raw_specs.extend(_parse_requirements_lines(req_content))

    setup_cfg_content = _read_manifest_from_repo(root, "setup.cfg", use_git)
    if setup_cfg_content is not None:
        raw_specs.extend(_parse_setup_cfg_deps(setup_cfg_content))

    setup_py_content = _read_manifest_from_repo(root, "setup.py", use_git)
    if setup_py_content is not None and "install_requires" in setup_py_content:
        raise SandboxSecurityError(
            "Repository declares dependencies in setup.py which cannot be statically "
            "extracted safely. Pass --image <prebuilt-runner-image> or declare "
            "dependencies in pyproject.toml / requirements.txt."
        )

    validated = {validate_pep508_requirement(s) for s in raw_specs}
    return tuple(sorted(validated))


def compute_deps_cache_key(base_image_id: str, specs: tuple[str, ...]) -> str:
    """Compute a deterministic 16-char cache key for a dependency runner image."""
    h = hashlib.sha256()
    h.update(f"base:{base_image_id}\n".encode())
    h.update(b"policy:only-binary=:all:\n")
    for spec in sorted(set(specs)):
        h.update(f"{spec}\n".encode())
    return h.hexdigest()[:16]
