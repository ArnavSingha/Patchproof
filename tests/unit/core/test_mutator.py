"""Unit tests for AST Differential Mutation Testing Engine."""

from __future__ import annotations

from patchproof.core.mutator import (
    Mutant,
    generate_mutants_for_source,
    score_mutation_results,
)

SAMPLE_SOURCE = """
def calculate_discount(price: float, is_vip: bool) -> float:
    if is_vip and price > 100.0:
        return price * 0.8
    return price
"""


def test_generate_mutants_for_source() -> None:
    """Test generating AST mutants from sample Python source."""
    mutants = generate_mutants_for_source(SAMPLE_SOURCE, file_path="pricing.py")
    assert len(mutants) > 0

    descriptions = [m.description for m in mutants]
    # Check that comparison or boolean or arithmetic mutants were generated
    assert any(">" in desc or "and" in desc or "*" in desc for desc in descriptions)

    for m in mutants:
        assert m.file_path == "pricing.py"
        assert m.line_number > 0
        assert m.mutated_source != SAMPLE_SOURCE


def test_score_mutation_results() -> None:
    """Test calculating mutation score and survival report."""
    mutants = [
        Mutant(
            id="m1",
            file_path="a.py",
            line_number=2,
            description="Replaced > with <=",
            mutated_source="",
            killed=True,
        ),
        Mutant(
            id="m2",
            file_path="a.py",
            line_number=3,
            description="Replaced * with /",
            mutated_source="",
            killed=True,
        ),
        Mutant(
            id="m3",
            file_path="a.py",
            line_number=4,
            description="Replaced return price with return None",
            mutated_source="",
            killed=False,
        ),
    ]

    report = score_mutation_results(mutants)
    assert report.total_mutants == 3
    assert report.killed_mutants == 2
    assert report.survived_mutants == 1
    assert round(report.mutation_score, 1) == 66.7
    assert report.is_sufficiently_killed(threshold_pct=60.0) is True
    assert report.is_sufficiently_killed(threshold_pct=80.0) is False
