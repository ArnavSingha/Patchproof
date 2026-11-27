"""Reporting and visualization subsystem for PatchProof."""

from patchproof.reporting.html_report import generate_html_report
from patchproof.reporting.in_toto import (
    build_dsse_envelope,
    build_in_toto_statement,
    build_slsa_provenance_predicate,
    verify_dsse_envelope,
)
from patchproof.reporting.sbom import diff_declared_dependencies

__all__ = [
    "build_dsse_envelope",
    "build_in_toto_statement",
    "build_slsa_provenance_predicate",
    "diff_declared_dependencies",
    "generate_html_report",
    "verify_dsse_envelope",
]
