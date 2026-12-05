"""Performance regression benchmarks for core PatchProof parsing and anti-cheat paths."""

from __future__ import annotations

import pathlib
from typing import Any

from patchproof.core.anti_cheat import audit_patch_integrity
from patchproof.core.normalizer import parse_patch

_SAMPLE_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,2 +1,3 @@\n"
    " def add(a: int, b: int) -> int:\n"
    "-    return a + b\n"
    "+    # fast path\n"
    "+    return a + b\n"
)


def test_benchmark_parse_patch(benchmark: Any) -> None:
    """Benchmark unified diff parsing throughput."""
    result = benchmark(parse_patch, _SAMPLE_DIFF)
    assert len(result.file_deltas) == 1


def test_benchmark_audit_patch_integrity(benchmark: Any, tmp_path: pathlib.Path) -> None:
    """Benchmark anti-cheat AST integrity auditing on a clean patch."""
    patch = parse_patch(_SAMPLE_DIFF)
    report = benchmark(audit_patch_integrity, patch, tmp_path)
    assert report.tampering_detected is False
