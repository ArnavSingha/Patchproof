"""Blast Radius Assessment Gate for PatchProof AI Software Factory.

Categorizes incoming patches into:
- Lineage A (Contained / Level 4): Low risk, verified autonomously.
- Lineage B (Breaking / Level 3): High risk, executed in ephemeral sandbox with human operator gate.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from patchproof.core.normalizer import parse_patch
from patchproof.factory.models import BlastRadiusReport, FactoryLineage, RiskLevel
from patchproof.models.patch import FileDelta

CORE_SENSITIVE_PREFIXES: tuple[str, ...] = (
    "src/patchproof/core/",
    "src/patchproof/sandbox/",
    "src/patchproof/reporting/",
    "src/patchproof/models/",
    ".github/workflows/",
)

CRITICAL_ROOT_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "AGENTS.md",
    "CLAUDE.md",
    "dockerfile",
    "docker-compose.yml",
)


class BlastRadiusClassifier:
    """Evaluates patch diffs to compute blast radius and route to Lineage A or B."""

    def __init__(
        self,
        sensitive_prefixes: tuple[str, ...] = CORE_SENSITIVE_PREFIXES,
        critical_files: tuple[str, ...] = CRITICAL_ROOT_FILES,
    ) -> None:
        self.sensitive_prefixes = sensitive_prefixes
        self.critical_files = tuple(f.lower() for f in critical_files)

    def assess_patch(self, patch_str: str) -> BlastRadiusReport:
        """Parse unified diff and assess blast radius risk."""
        if not patch_str.strip():
            return BlastRadiusReport(
                risk_level=RiskLevel.LOW,
                lineage=FactoryLineage.LINEAGE_A,
                is_contained=True,
                touched_files=(),
                core_files_touched=(),
                rationale="Empty patch contains no modifications.",
            )

        canonical = parse_patch(patch_str)
        return self.assess_deltas(canonical.file_deltas)

    def assess_deltas(self, deltas: tuple[FileDelta, ...]) -> BlastRadiusReport:
        """Assess parsed file deltas against security boundaries."""
        touched: list[str] = []
        core_touched: list[str] = []
        reasons: list[str] = []

        for delta in deltas:
            candidate_paths = [delta.path]
            if (
                delta.old_path
                and delta.old_path != delta.path
                and delta.old_path != "/dev/null"
            ):
                candidate_paths.append(delta.old_path)

            normalized_path = posixpath.normpath(delta.path.replace("\\", "/"))
            touched.append(normalized_path)

            delta_flagged = False
            for raw_p in candidate_paths:
                norm_p = posixpath.normpath(raw_p.replace("\\", "/"))
                lower_p = norm_p.lower()
                basename = PurePosixPath(lower_p).name

                if lower_p.startswith("../") or lower_p == ".." or lower_p.startswith("/"):
                    core_touched.append(norm_p)
                    reasons.append(f"Path traversal or absolute path outside repo: {norm_p}")
                    delta_flagged = True
                    continue

                if basename in self.critical_files or lower_p in self.critical_files:
                    core_touched.append(norm_p)
                    reasons.append(
                        f"Modifies critical configuration/governance file: {norm_p}"
                    )
                    delta_flagged = True
                    continue

                is_sensitive_path = any(
                    lower_p.startswith(prefix.lower()) for prefix in self.sensitive_prefixes
                )
                if is_sensitive_path:
                    always_sensitive = lower_p.startswith(
                        ("src/patchproof/core/", "src/patchproof/sandbox/")
                    )
                    if always_sensitive or delta_flagged or not self._is_comment_only_delta(delta):
                        core_touched.append(norm_p)
                        reasons.append(f"Modifies sensitive core path: {norm_p}")
                        delta_flagged = True

        if core_touched:
            return BlastRadiusReport(
                risk_level=RiskLevel.HIGH,
                lineage=FactoryLineage.LINEAGE_B,
                is_contained=False,
                touched_files=tuple(touched),
                core_files_touched=tuple(core_touched),
                rationale="; ".join(reasons),
                confidence_score=0.95,
            )

        return BlastRadiusReport(
            risk_level=RiskLevel.LOW,
            lineage=FactoryLineage.LINEAGE_A,
            is_contained=True,
            touched_files=tuple(touched),
            core_files_touched=(),
            rationale=(
                "All modifications are contained within safe documentation or non-core boundaries."
            ),
            confidence_score=0.98,
        )

    _DIRECTIVE_RE = re.compile(
        r"(?i)(?:type\s*:\s*ignore|noqa|mypy\s*:|pragma\s*:|pylint\s*:|"
        r"bandit\s*:|nosec|pyright\s*:|fmt\s*:|isort\s*:|ty\s*:|"
        r"-\*-\s*coding|coding\s*[:=])"
    )

    def _is_comment_only_delta(self, delta: FileDelta) -> bool:
        """Check if delta contains only non-directive comments or blank lines."""
        if not delta.hunks:
            return False
        for hunk in delta.hunks:
            for line in hunk.lines:
                if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
                    content = line[1:].strip()
                    if not content:
                        continue
                    if not content.startswith("#"):
                        return False
                    if self._DIRECTIVE_RE.search(content):
                        return False
        return True
