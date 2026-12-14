"""Unit tests for multi-algorithm SBFL scoring."""

from __future__ import annotations

import pytest

from patchproof.reporting.sbfl import (
    BarinelSBFL,
    DStarSBFL,
    EnsembleSBFL,
    OchiaiSBFL,
    TarantulaSBFL,
    ZoltarSBFL,
    get_sbfl_algorithm,
)


@pytest.mark.parametrize(
    "name",
    ["ochiai", "tarantula", "dstar", "zoltar", "barinel", "ensemble"],
)
def test_sbfl_algorithms_bounds_and_zero_ef(name: str) -> None:
    alg = get_sbfl_algorithm(name)
    assert alg.name == name
    assert alg.score(ef=0, ep=5, nf=2, np=5) == 0.0
    perfect = alg.score(ef=3, ep=0, nf=0, np=5)
    assert 0.9 <= perfect <= 1.0
    mixed = alg.score(ef=2, ep=3, nf=1, np=4)
    assert 0.0 < mixed < 1.0


def test_sbfl_ensemble_averages_component_scores() -> None:
    ef, ep, nf, np = 2, 2, 1, 5
    components = [
        OchiaiSBFL().score(ef, ep, nf, np),
        TarantulaSBFL().score(ef, ep, nf, np),
        DStarSBFL().score(ef, ep, nf, np),
        ZoltarSBFL().score(ef, ep, nf, np),
        BarinelSBFL().score(ef, ep, nf, np),
    ]
    expected = sum(components) / len(components)
    assert EnsembleSBFL().score(ef, ep, nf, np) == pytest.approx(expected)


def test_get_sbfl_algorithm_invalid_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported SBFL algorithm"):
        get_sbfl_algorithm("unknown_algo")
