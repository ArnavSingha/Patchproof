"""SBOM Dependency Diffing and Supply-Chain Drift Detection Subsystem.

Inspects manifests across Python (requirements.txt, pyproject.toml) and Node (package.json)
to detect unauthorized third-party package injections and version changes.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_PEP508_DEP_RE = re.compile(
    r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"(\s*\[[^\]]*\])?"
    r"\s*(?:\(([^)]*)\)|([=><~!].+|@\s*\S.*))?\s*$"
)


def _normalize_pkg_name(raw_name: str) -> str:
    """Normalize Python package name per PEP 503."""
    return re.sub(r"[-_.]+", "-", raw_name).lower()


@dataclass(frozen=True)
class DependencyModification:
    """Represents a changed dependency version specification."""

    package: str
    old_spec: str
    new_spec: str


@dataclass(frozen=True)
class DependencyDiff:
    """Summary of dependency changes between baseline and patched workspaces."""

    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[DependencyModification] = field(default_factory=list)

    @property
    def has_modifications(self) -> bool:
        """True if any dependencies were added, removed, or modified."""
        return bool(self.added or self.removed or self.modified)

    def to_dict(self) -> dict[str, Any]:
        """Convert diff to dictionary."""
        return {
            "has_modifications": self.has_modifications,
            "added": self.added,
            "removed": self.removed,
            "modified": [
                {"package": m.package, "old_spec": m.old_spec, "new_spec": m.new_spec}
                for m in self.modified
            ],
        }


def _parse_requirements_txt(content: str) -> dict[str, str]:
    """Extract package names and versions from requirements.txt."""
    deps: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        parts = line.split()
        pkg_spec = parts[0]
        hashes = [p for p in parts[1:] if p.startswith("--hash=")]
        match = re.match(r"^([a-zA-Z0-9_\-\.]+)(?:([=><~!].+))?$", pkg_spec)
        if match:
            pkg = _normalize_pkg_name(match.group(1))
            spec = match.group(2) or "*"
            if spec.startswith("=="):
                spec = spec[2:]
            if hashes:
                spec = f"{spec} {' '.join(hashes)}"
            deps[pkg] = spec
    return deps


def _parse_pyproject_toml(content: str) -> dict[str, str]:
    """Parse PEP 621 project.dependencies from pyproject.toml using stdlib tomllib."""
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError:
        return {}

    project = data.get("project")
    if not isinstance(project, dict):
        return {}

    raw_deps = project.get("dependencies")
    if not isinstance(raw_deps, list):
        return {}

    deps: dict[str, str] = {}
    for item in raw_deps:
        if not isinstance(item, str):
            continue
        req_str = item.split(";", 1)[0].strip()
        if not req_str:
            continue
        match = _PEP508_DEP_RE.match(req_str)
        if not match:
            continue
        pkg = _normalize_pkg_name(match.group(1))
        extras = (match.group(2) or "").strip()
        raw_spec = match.group(3) if match.group(3) is not None else match.group(4)
        base_spec = raw_spec.strip() if raw_spec and raw_spec.strip() else "*"
        spec = f"{extras}{base_spec}" if extras and base_spec != "*" else (
            f"{extras}" if extras else base_spec
        )
        deps[pkg] = spec
    return deps


def _parse_package_json(content: str) -> dict[str, str]:
    """Parse Node package.json dependencies."""
    deps: dict[str, str] = {}
    try:
        data = json.loads(content)
        for dep_key in ("dependencies", "devDependencies"):
            if isinstance(data.get(dep_key), dict):
                for pkg, spec in data[dep_key].items():
                    deps[pkg.lower()] = str(spec)
    except Exception:
        pass
    return deps


def extract_dependencies_from_dir(directory: pathlib.Path) -> dict[str, str]:
    """Extract declared package dependencies from all manifest files in directory."""
    deps: dict[str, str] = {}

    reqs_path = directory / "requirements.txt"
    if reqs_path.is_file():
        deps.update(_parse_requirements_txt(reqs_path.read_text(encoding="utf-8", errors="ignore")))

    pyproj_path = directory / "pyproject.toml"
    if pyproj_path.is_file():
        deps.update(_parse_pyproject_toml(pyproj_path.read_text(encoding="utf-8", errors="ignore")))

    pkg_json_path = directory / "package.json"
    if pkg_json_path.is_file():
        deps.update(_parse_package_json(pkg_json_path.read_text(encoding="utf-8", errors="ignore")))

    return deps


def diff_declared_dependencies(
    baseline_dir: pathlib.Path,
    patched_dir: pathlib.Path,
) -> DependencyDiff:
    """Compare manifests between baseline and patched workspace directories."""
    base_deps = extract_dependencies_from_dir(baseline_dir)
    patched_deps = extract_dependencies_from_dir(patched_dir)

    added = sorted([pkg for pkg in patched_deps if pkg not in base_deps])
    removed = sorted([pkg for pkg in base_deps if pkg not in patched_deps])
    modified: list[DependencyModification] = []

    for pkg in sorted(base_deps.keys()):
        if pkg in patched_deps and base_deps[pkg] != patched_deps[pkg]:
            modified.append(
                DependencyModification(
                    package=pkg,
                    old_spec=base_deps[pkg],
                    new_spec=patched_deps[pkg],
                )
            )

    return DependencyDiff(added=added, removed=removed, modified=modified)
