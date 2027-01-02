"""AST Differential Mutation Testing Subsystem.

Synthesizes targeted code mutations on touched source lines to evaluate
whether candidate test suites actually exercise and verify logic rather than
asserting tautologies or using empty mocks.
"""

from __future__ import annotations

import ast
import copy
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class MutantStatus(StrEnum):
    """Evaluation status of a synthesized mutant."""

    KILLED = "killed"
    SURVIVED = "survived"
    PENDING = "pending"


@dataclass(frozen=True)
class Mutant:
    """Represents a single-site intentional synthetic code mutation."""

    id: str
    file_path: str
    line_number: int
    description: str
    mutated_source: str
    killed: bool | None = None

    @property
    def status(self) -> MutantStatus:
        """Return tri-state evaluation status derived from ``killed``."""
        if self.killed is True:
            return MutantStatus.KILLED
        if self.killed is False:
            return MutantStatus.SURVIVED
        return MutantStatus.PENDING


@dataclass(frozen=True)
class DifferentialMutationReport:
    """Summary of differential mutation evaluation."""

    total_mutants: int
    killed_mutants: int
    survived_mutants: int
    mutation_score: float
    mutants: tuple[Mutant, ...] = ()
    pending_mutants: int = 0

    def is_sufficiently_killed(self, threshold_pct: float = 70.0) -> bool:
        """True if evaluated mutants meet threshold and none remain unevaluated."""
        if self.total_mutants == 0:
            return True
        evaluated = self.killed_mutants + self.survived_mutants
        if evaluated == 0 or self.pending_mutants > 0:
            return False
        return self.mutation_score >= threshold_pct

    def to_dict(self) -> dict[str, Any]:
        """Convert report to serializable dictionary."""
        return {
            "total_mutants": self.total_mutants,
            "killed_mutants": self.killed_mutants,
            "survived_mutants": self.survived_mutants,
            "pending_mutants": self.pending_mutants,
            "mutation_score": self.mutation_score,
            "mutants": [asdict(m) for m in self.mutants],
        }


class _SingleSiteMutator(ast.NodeTransformer):
    """Applies a mutation to a single designated node index."""

    def __init__(self, target_index: int) -> None:
        super().__init__()
        self.target_index = target_index
        self.current_index = 0
        self.description: str | None = None
        self.line_number: int = 1

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        new_ops: list[ast.cmpop] = []
        modified = False
        for op in node.ops:
            if self.current_index == self.target_index:
                self.line_number = getattr(node, "lineno", 1)
                if isinstance(op, ast.Gt):
                    new_ops.append(ast.LtE())
                    self.description = f"Line {self.line_number}: Replaced > with <="
                    modified = True
                elif isinstance(op, ast.Lt):
                    new_ops.append(ast.GtE())
                    self.description = f"Line {self.line_number}: Replaced < with >="
                    modified = True
                elif isinstance(op, ast.Eq):
                    new_ops.append(ast.NotEq())
                    self.description = f"Line {self.line_number}: Replaced == with !="
                    modified = True
                elif isinstance(op, ast.NotEq):
                    new_ops.append(ast.Eq())
                    self.description = f"Line {self.line_number}: Replaced != with =="
                    modified = True
                else:
                    new_ops.append(op)
            else:
                new_ops.append(op)
            self.current_index += 1

        if modified:
            return ast.Compare(
                left=self.visit(node.left),
                ops=new_ops,
                comparators=[self.visit(c) for c in node.comparators],
            )
        return self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        if self.current_index == self.target_index:
            self.line_number = getattr(node, "lineno", 1)
            if isinstance(node.op, ast.And):
                self.current_index += 1
                self.description = f"Line {self.line_number}: Replaced 'and' with 'or'"
                return ast.BoolOp(
                    op=ast.Or(),
                    values=[self.visit(v) for v in node.values],
                )
            elif isinstance(node.op, ast.Or):
                self.current_index += 1
                self.description = f"Line {self.line_number}: Replaced 'or' with 'and'"
                return ast.BoolOp(
                    op=ast.And(),
                    values=[self.visit(v) for v in node.values],
                )
        self.current_index += 1
        return self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        if self.current_index == self.target_index:
            self.line_number = getattr(node, "lineno", 1)
            if isinstance(node.op, ast.Add):
                self.current_index += 1
                self.description = f"Line {self.line_number}: Replaced + with -"
                return ast.BinOp(
                    left=self.visit(node.left), op=ast.Sub(), right=self.visit(node.right)
                )
            elif isinstance(node.op, ast.Sub):
                self.current_index += 1
                self.description = f"Line {self.line_number}: Replaced - with +"
                return ast.BinOp(
                    left=self.visit(node.left), op=ast.Add(), right=self.visit(node.right)
                )
            elif isinstance(node.op, ast.Mult):
                self.current_index += 1
                self.description = f"Line {self.line_number}: Replaced * with /"
                return ast.BinOp(
                    left=self.visit(node.left), op=ast.Div(), right=self.visit(node.right)
                )
        self.current_index += 1
        return self.generic_visit(node)


def _count_mutation_sites(tree: ast.AST) -> int:
    """Count total potential mutation targets in AST."""
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            count += len(node.ops)
        elif isinstance(node, ast.BoolOp):
            count += 1
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
            count += 1
    return count


def generate_mutants_for_source(
    source_code: str,
    file_path: str = "module.py",
    max_mutants: int = 15,
) -> list[Mutant]:
    """Generate isolated AST mutants from Python source code.

    Args:
        source_code: Source code string to mutate.
        file_path: Path of the source file.
        max_mutants: Maximum number of mutants to generate.

    Returns:
        list[Mutant]: Generated mutants.
    """
    try:
        base_tree = ast.parse(source_code, filename=file_path)
    except SyntaxError:
        return []

    total_sites = _count_mutation_sites(base_tree)
    mutants: list[Mutant] = []

    for site_idx in range(min(total_sites, max_mutants)):
        mutated_tree = copy.deepcopy(base_tree)
        mutator = _SingleSiteMutator(target_index=site_idx)
        transformed = mutator.visit(mutated_tree)
        ast.fix_missing_locations(transformed)

        if mutator.description:
            mutated_src = ast.unparse(transformed)
            mutants.append(
                Mutant(
                    id=f"mutant_{site_idx + 1}",
                    file_path=file_path,
                    line_number=mutator.line_number,
                    description=mutator.description,
                    mutated_source=mutated_src,
                )
            )

    return mutants


def score_mutation_results(mutants: list[Mutant]) -> DifferentialMutationReport:
    """Calculate aggregate mutation survival metrics from evaluated mutants."""
    total = len(mutants)
    if total == 0:
        return DifferentialMutationReport(
            total_mutants=0,
            killed_mutants=0,
            survived_mutants=0,
            mutation_score=100.0,
            mutants=(),
            pending_mutants=0,
        )

    killed = sum(1 for m in mutants if m.killed is True)
    survived = sum(1 for m in mutants if m.killed is False)
    pending = sum(1 for m in mutants if m.killed is None)
    evaluated = killed + survived
    score = (killed / evaluated) * 100.0 if evaluated > 0 else 0.0

    return DifferentialMutationReport(
        total_mutants=total,
        killed_mutants=killed,
        survived_mutants=survived,
        mutation_score=score,
        mutants=tuple(mutants),
        pending_mutants=pending,
    )
