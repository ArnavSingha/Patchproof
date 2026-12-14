"""Multi-algorithm Spectrum-Based Fault Localization (SBFL) scoring."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod


class SBFLAlgorithm(ABC):
    """Abstract base class for Spectrum-Based Fault Localization formulas."""

    name: str

    @abstractmethod
    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        """Compute suspicion score in [0.0, 1.0] from spectrum counts.

        Args:
            ef: Failed tests executing the entity.
            ep: Passed tests executing the entity.
            nf: Failed tests not executing the entity.
            np: Passed tests not executing the entity.
        """


class OchiaiSBFL(SBFLAlgorithm):
    """Ochiai similarity coefficient."""

    name = "ochiai"

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        if ef <= 0:
            return 0.0
        denom = math.sqrt((ef + nf) * (ef + ep))
        return min(1.0, ef / denom) if denom > 0 else 0.0


class TarantulaSBFL(SBFLAlgorithm):
    """Tarantula suspicion formula."""

    name = "tarantula"

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        if ef <= 0:
            return 0.0
        fail_ratio = ef / (ef + nf) if (ef + nf) > 0 else 0.0
        pass_ratio = ep / (ep + np) if (ep + np) > 0 else 0.0
        denom = fail_ratio + pass_ratio
        return min(1.0, fail_ratio / denom) if denom > 0 else 0.0


class DStarSBFL(SBFLAlgorithm):
    """D* (D-Star) suspicion formula, normalized to [0.0, 1.0]."""

    name = "dstar"

    def __init__(self, star: int = 2) -> None:
        self.star = star

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        if ef <= 0:
            return 0.0
        denom = ep + nf
        if denom == 0:
            return 1.0
        raw = float(ef**self.star) / denom
        return raw / (raw + 1.0)


class ZoltarSBFL(SBFLAlgorithm):
    """Zoltar suspicion formula."""

    name = "zoltar"

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        if ef <= 0:
            return 0.0
        penalty = (10000.0 * nf * ep) / ef
        denom = ef + nf + ep + penalty
        return min(1.0, ef / denom) if denom > 0 else 0.0


class BarinelSBFL(SBFLAlgorithm):
    """Barinel suspicion formula."""

    name = "barinel"

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        if ef <= 0:
            return 0.0
        denom = ep + ef
        return max(0.0, min(1.0, 1.0 - (ep / denom))) if denom > 0 else 0.0


class EnsembleSBFL(SBFLAlgorithm):
    """Ensemble averaging normalized scores across all five SBFL algorithms."""

    name = "ensemble"

    def __init__(self) -> None:
        self._algorithms: tuple[SBFLAlgorithm, ...] = (
            OchiaiSBFL(),
            TarantulaSBFL(),
            DStarSBFL(),
            ZoltarSBFL(),
            BarinelSBFL(),
        )

    def score(self, ef: int, ep: int, nf: int, np: int) -> float:
        total = sum(alg.score(ef, ep, nf, np) for alg in self._algorithms)
        return total / len(self._algorithms)


_ALGORITHMS: dict[str, type[SBFLAlgorithm]] = {
    "ochiai": OchiaiSBFL,
    "tarantula": TarantulaSBFL,
    "dstar": DStarSBFL,
    "zoltar": ZoltarSBFL,
    "barinel": BarinelSBFL,
    "ensemble": EnsembleSBFL,
}


def get_sbfl_algorithm(name: str) -> SBFLAlgorithm:
    """Return an SBFLAlgorithm instance by name."""
    cls = _ALGORITHMS.get(name.strip().lower())
    if cls is None:
        supported = ", ".join(sorted(_ALGORITHMS))
        raise ValueError(f"Unsupported SBFL algorithm '{name}'. Supported: {supported}")
    return cls()
