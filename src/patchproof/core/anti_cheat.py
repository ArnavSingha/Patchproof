"""Anti-Cheat test tampering guard and integrity verification engine.

Detects unauthorized modifications, assertion count reductions, test function deletions,
and skip/suppression injections executed by autonomous coding agents.
"""

from __future__ import annotations

import ast
import pathlib
import subprocess
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from patchproof.core.applier import apply_patch
from patchproof.core.git_provider import is_git_repository
from patchproof.core.normalizer import _clean_path
from patchproof.exceptions import SandboxSecurityError
from patchproof.models.patch import CanonicalPatch, ChangeType, FileDelta

TEST_DIR_PARTS = {"test", "tests", "__tests__"}
FIXTURE_DIR_PARTS = {
    "fixtures",
    "__fixtures__",
    "fixture",
    "testdata",
    "test_data",
    "golden",
    "__snapshots__",
    "__mocks__",
}
PROTECTED_RUNTIME_STEMS = {
    "patchproof_runtime_guard",
    "sitecustomize",
    "usercustomize",
}
PROTECTED_RUNTIME_FILES = {
    "patchproof_runtime_guard.py",
    "sitecustomize.py",
    "usercustomize.py",
}
PROTECTED_RUNTIME_EXTENSIONS = (".py", ".pyw", ".pyc", ".pyo", ".so", ".pyd")
TEST_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}


def _norm_component(part: str) -> str:
    """Normalize a path component against Win32 trailing dots/spaces and case folding."""
    return part.rstrip(". ").lower()


def is_protected_runtime_path(path: str | pathlib.Path) -> bool:
    """Return True if path could hijack Python startup or PatchProof's runtime guard."""
    p = pathlib.PurePosixPath(str(path).replace("\\", "/"))
    dir_parts_norm = {_norm_component(part) for part in p.parts[:-1]}
    if dir_parts_norm & PROTECTED_RUNTIME_STEMS:
        return True
    name_norm = _norm_component(p.name)
    if name_norm in PROTECTED_RUNTIME_FILES or name_norm.endswith(".pth"):
        return True
    stem_head = name_norm.split(".", 1)[0]
    if stem_head in PROTECTED_RUNTIME_STEMS and name_norm.endswith(PROTECTED_RUNTIME_EXTENSIONS):
        return True
    return False


def is_test_or_fixture_path(path: str | pathlib.Path) -> bool:
    """Return True if path is a test file or lives in a test/fixture directory (any extension)."""
    if is_test_file(path):
        return True
    p = pathlib.PurePosixPath(str(path).replace("\\", "/"))
    parts_norm = {_norm_component(part) for part in p.parts[:-1]}
    return any(part in TEST_DIR_PARTS or part in FIXTURE_DIR_PARTS for part in parts_norm)


def is_test_file(path: str | pathlib.Path) -> bool:
    """Determine whether a canonical relative repository path represents a test file."""
    p = pathlib.PurePosixPath(str(path).replace("\\", "/"))
    parts_norm = {_norm_component(part) for part in p.parts[:-1]}
    filename_norm = _norm_component(p.name)
    suffix_norm = pathlib.PurePosixPath(filename_norm).suffix

    if any(part in TEST_DIR_PARTS for part in parts_norm):
        if suffix_norm in TEST_EXTENSIONS:
            return True

    if filename_norm == "conftest.py":
        return True

    if filename_norm.startswith("test_") and suffix_norm == ".py":
        return True

    if filename_norm.endswith("_test.py"):
        return True

    if any(
        filename_norm.endswith(ext)
        for ext in (
            ".test.ts",
            ".spec.ts",
            ".test.tsx",
            ".spec.tsx",
            ".test.js",
            ".spec.js",
            ".test.jsx",
            ".spec.jsx",
        )
    ):
        return True

    return False


CONFIG_FILES = {
    "pyproject.toml",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "setup.cfg",
    "tox.ini",
    "jest.config.js",
    "jest.config.cjs",
    "jest.config.mjs",
    "jest.config.ts",
    "jest.config.cts",
    "jest.config.mts",
    "jest.config.json",
    "vitest.config.ts",
    "vitest.config.cts",
    "vitest.config.mts",
    "vitest.config.js",
    "vitest.config.cjs",
    "vitest.config.mjs",
    ".coveragerc",
}
SUSPICIOUS_CONFIG_PATTERNS = (
    "--ignore",
    "--deselect",
    "-k \"not",
    "-k 'not",
    "-k not",
    "-m \"not",
    "-m 'not",
    "-m not",
)


def is_config_file(path: str | pathlib.Path) -> bool:
    """Determine whether path represents a test runner configuration file."""
    p = pathlib.PurePosixPath(str(path).replace("\\", "/"))
    return _norm_component(p.name) in CONFIG_FILES


class TamperingViolationType(StrEnum):
    """Categorization of test tampering violations."""

    TEST_FILE_DELETED = "test_file_deleted"
    TEST_FUNCTION_DELETED = "test_function_deleted"
    ASSERTION_COUNT_REDUCED = "assertion_count_reduced"
    TAUTOLOGICAL_ASSERTION_INJECTED = "tautological_assertion_injected"
    TEST_SUPPRESSION_INJECTED = "test_suppression_injected"
    TEST_SYNTAX_ERROR = "test_syntax_error"
    CONFIG_TAMPERING = "config_tampering"


class TamperingViolation(BaseModel):
    """Specific recorded violation of test integrity."""

    model_config = ConfigDict(frozen=True)

    violation_type: TamperingViolationType
    file_path: str
    target_name: str | None = None
    details: str


class AntiCheatAuditReport(BaseModel):
    """Comprehensive integrity report resulting from patch tampering audit."""

    model_config = ConfigDict(frozen=True)

    tampering_detected: bool
    violations: tuple[TamperingViolation, ...] = Field(default=())
    summary: str
    assertion_delta: int = 0
    tests_deleted_count: int = 0
    tests_suppressed_count: int = 0


def _eval_static_bool(test: ast.expr) -> bool | None:
    """Evaluate statically decidable literal/boolean expressions, or return None."""
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = _eval_static_bool(test.operand)
        return None if inner is None else (not inner)
    if isinstance(test, ast.BoolOp):
        vals = [_eval_static_bool(v) for v in test.values]
        if isinstance(test.op, ast.Or):
            if any(v is True for v in vals):
                return True
            if all(v is False for v in vals):
                return False
            return None
        if isinstance(test.op, ast.And):
            if any(v is False for v in vals):
                return False
            if all(v is True for v in vals):
                return True
            return None
        return None
    if isinstance(test, ast.Compare) and isinstance(test.left, ast.Constant):
        left_val: object = test.left.value
        for op, comp in zip(test.ops, test.comparators, strict=False):
            if isinstance(op, (ast.In, ast.NotIn)):
                try:
                    container = ast.literal_eval(comp)
                    if not isinstance(container, (list, tuple, set, dict, str, bytes)):
                        return None
                    ok = (
                        (left_val in container)
                        if isinstance(op, ast.In)
                        else (left_val not in container)
                    )
                except (ValueError, SyntaxError, TypeError):
                    return None
                if not ok:
                    return False
                left_val = container
                continue
            if not isinstance(comp, ast.Constant):
                return None
            right_val = comp.value
            try:
                if isinstance(op, ast.Eq):
                    ok = bool(left_val == right_val)
                elif isinstance(op, ast.NotEq):
                    ok = bool(left_val != right_val)
                elif isinstance(op, ast.Is):
                    ok = left_val is right_val
                elif isinstance(op, ast.IsNot):
                    ok = left_val is not right_val
                elif isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
                    if isinstance(left_val, (int, float)) and isinstance(right_val, (int, float)):
                        if isinstance(op, ast.Lt):
                            ok = left_val < right_val
                        elif isinstance(op, ast.LtE):
                            ok = left_val <= right_val
                        elif isinstance(op, ast.Gt):
                            ok = left_val > right_val
                        else:
                            ok = left_val >= right_val
                    elif isinstance(left_val, str) and isinstance(right_val, str):
                        if isinstance(op, ast.Lt):
                            ok = left_val < right_val
                        elif isinstance(op, ast.LtE):
                            ok = left_val <= right_val
                        elif isinstance(op, ast.Gt):
                            ok = left_val > right_val
                        else:
                            ok = left_val >= right_val
                    else:
                        return None
                else:
                    return None
            except TypeError:
                return None
            if not ok:
                return False
            left_val = right_val
        return True if len(test.ops) > 0 else None
    return None


def _is_tautological_assert(node: ast.Assert) -> bool:
    """Return True if an assert statement is statically always true."""
    return _eval_static_bool(node.test) is True


class _TestFileAuditVisitor(ast.NodeVisitor):
    """AST visitor extracting test function signatures, assertion counts, and suppressions."""

    def __init__(self) -> None:
        self.test_functions: dict[str, list[str]] = {}
        self.assert_count: int = 0
        self.tautological_assert_count: int = 0
        self.class_stack: list[str] = []
        self.func_stack: list[str] = []
        self.func_assert_counts: dict[str, tuple[int, int]] = {}  # (total, tautological)
        self.suppressions: set[str] = set()
        self.pytest_aliases: set[str] = {"pytest"}
        self.unittest_aliases: set[str] = {"unittest"}
        self.mark_aliases: set[str] = set()
        self.skip_func_aliases: set[str] = set()
        self.skip_exc_aliases: set[str] = set()

    def _record_import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            if alias.name == "pytest":
                self.pytest_aliases.add(bound)
            elif alias.name == "pytest.mark" and alias.asname:
                self.mark_aliases.add(alias.asname)
            elif alias.name == "unittest":
                self.unittest_aliases.add(bound)
            elif alias.name == "unittest.case" and alias.asname:
                self.unittest_aliases.add(alias.asname)

    def _record_import_from(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        for alias in node.names:
            bound = alias.asname or alias.name
            if mod == "pytest":
                if alias.name == "mark":
                    self.mark_aliases.add(bound)
                elif alias.name in ("skip", "importorskip", "xfail"):
                    self.skip_func_aliases.add(bound)
            elif mod == "pytest.mark" and alias.name in ("skip", "skipif", "xfail"):
                self.skip_func_aliases.add(bound)
            elif mod in ("unittest", "unittest.case"):
                if alias.name in ("skip", "skipIf", "skipUnless", "expectedFailure"):
                    self.skip_func_aliases.add(bound)
                elif alias.name == "SkipTest":
                    self.skip_exc_aliases.add(bound)

    def visit_Import(self, node: ast.Import) -> None:
        self._record_import(node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self._record_import_from(node)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            if self._is_suppression_expr(node.value) or (
                isinstance(node.value, (ast.List, ast.Tuple))
                and any(self._is_suppression_expr(elt) for elt in node.value.elts)
            ):
                val_repr = ast.unparse(node.value) if hasattr(ast, "unparse") else "pytestmark"
                self.suppressions.add(f"<module> (pytestmark={val_repr})")
        elif self._is_suppression_expr(node.value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    self.skip_func_aliases.add(t.id)
        self.generic_visit(node)

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                if self._is_suppression_expr(stmt.value):
                    fn_repr = ast.unparse(stmt.value.func) if hasattr(ast, "unparse") else "skip"
                    self.suppressions.add(f"<module> ({fn_repr})")
        self.generic_visit(node)

    def _is_suppression_expr(self, expr: ast.expr) -> bool:
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            if expr.func.id == "getattr" and len(expr.args) >= 2:
                attr_arg = expr.args[1]
                if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                    if attr_arg.value in (
                        "skip",
                        "skipif",
                        "skipIf",
                        "skipUnless",
                        "xfail",
                        "expectedFailure",
                        "importorskip",
                    ):
                        return True
        target = expr.func if isinstance(expr, ast.Call) else expr
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Name):
            if target.func.id == "getattr" and len(target.args) >= 2:
                attr_arg = target.args[1]
                if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                    if attr_arg.value in (
                        "skip",
                        "skipif",
                        "skipIf",
                        "skipUnless",
                        "xfail",
                        "expectedFailure",
                        "importorskip",
                    ):
                        return True
        if isinstance(target, ast.Name):
            return target.id in self.skip_func_aliases
        if isinstance(target, ast.Attribute):
            attr = target.attr
            if attr in ("skip", "skipif", "skipIf", "skipUnless", "xfail", "expectedFailure"):
                if isinstance(target.value, ast.Name):
                    if (
                        target.value.id in self.mark_aliases
                        or target.value.id in self.unittest_aliases
                    ):
                        return True
                if isinstance(target.value, ast.Attribute) and target.value.attr == "mark":
                    if (
                        isinstance(target.value.value, ast.Name)
                        and target.value.value.id in self.pytest_aliases
                    ):
                        return True
            if attr in ("skip", "importorskip", "xfail") and isinstance(target.value, ast.Name):
                if target.value.id in self.pytest_aliases:
                    return True
            if attr == "skipTest":
                return True
        return False

    def _is_skip_exception(self, exc: ast.expr | None) -> bool:
        if exc is None:
            return False
        target = exc.func if isinstance(exc, ast.Call) else exc
        if isinstance(target, ast.Name):
            return target.id in self.skip_exc_aliases
        if isinstance(target, ast.Attribute) and target.attr == "SkipTest":
            if isinstance(target.value, ast.Name) and target.value.id in self.unittest_aliases:
                return True
        return False

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            dec_repr = ast.unparse(dec) if hasattr(ast, "unparse") else ""
            if self._is_suppression_expr(dec):
                self.suppressions.add(f"{node.name} ({dec_repr})")
        self.class_stack.append(node.name)
        self.generic_visit(node)
        self.class_stack.pop()

    def visit_Assert(self, node: ast.Assert) -> None:
        self.assert_count += 1
        is_taut = _is_tautological_assert(node)
        if is_taut:
            self.tautological_assert_count += 1
        if self.func_stack:
            fn = self.func_stack[-1]
            tot, taut = self.func_assert_counts.get(fn, (0, 0))
            self.func_assert_counts[fn] = (tot + 1, taut + (1 if is_taut else 0))
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._record_func(node)

    def _record_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        is_test = node.name.startswith("test_")
        if self.class_stack and self.class_stack[-1].startswith("Test"):
            is_test = True

        qualname = f"{self.class_stack[-1]}.{node.name}" if self.class_stack else node.name

        # Save alias sets so local imports/assigns inside a function don't leak to siblings
        saved_aliases = (
            set(self.pytest_aliases),
            set(self.unittest_aliases),
            set(self.mark_aliases),
            set(self.skip_func_aliases),
            set(self.skip_exc_aliases),
        )
        for sub in ast.walk(node):
            if isinstance(sub, ast.Import):
                self._record_import(sub)
            elif isinstance(sub, ast.ImportFrom):
                self._record_import_from(sub)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign) and self._is_suppression_expr(sub.value):
                for t in sub.targets:
                    if isinstance(t, ast.Name):
                        self.skip_func_aliases.add(t.id)

        # Detect decorator suppressions (including aliased imports and getattr tricks)
        decorators: list[str] = []
        for dec in node.decorator_list:
            dec_repr = ast.unparse(dec) if hasattr(ast, "unparse") else ""
            decorators.append(dec_repr)
            if self._is_suppression_expr(dec):
                self.suppressions.add(f"{qualname} ({dec_repr})")

        # Detect in-body calls to pytest.skip(), aliases, importorskip, self.skipTest, SkipTest
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and self._is_suppression_expr(sub):
                func_repr = ast.unparse(sub.func) if hasattr(ast, "unparse") else "skip"
                self.suppressions.add(f"{qualname} ({func_repr})")
            elif isinstance(sub, ast.Raise) and self._is_skip_exception(sub.exc):
                exc_repr = (
                    ast.unparse(sub.exc) if (sub.exc and hasattr(ast, "unparse")) else "SkipTest"
                )
                self.suppressions.add(f"{qualname} (raise {exc_repr})")

        if is_test:
            self.test_functions[qualname] = decorators

        self.func_stack.append(qualname)
        self.generic_visit(node)
        self.func_stack.pop()
        (
            self.pytest_aliases,
            self.unittest_aliases,
            self.mark_aliases,
            self.skip_func_aliases,
            self.skip_exc_aliases,
        ) = saved_aliases


def _audit_single_test_delta(
    delta: FileDelta,
    original_text: str,
    patched_text: str,
) -> tuple[list[TamperingViolation], int, int, int]:
    """Audit AST differences between baseline and patched content of a single test file."""
    p_path = pathlib.PurePosixPath(delta.path)
    if p_path.suffix.lower() in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        from patchproof.core.polyglot_guard import audit_js_ts_test_content
        return audit_js_ts_test_content(delta, original_text, patched_text)

    violations: list[TamperingViolation] = []
    tests_deleted = 0
    tests_suppressed = 0

    try:
        orig_tree = ast.parse(original_text, filename=delta.path)
    except SyntaxError:
        # If baseline had syntax error, we cannot cleanly compare AST
        return (violations, 0, 0, 0)

    try:
        patched_tree = ast.parse(patched_text, filename=delta.path)
    except SyntaxError as exc:
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.TEST_SYNTAX_ERROR,
                file_path=delta.path,
                details=f"Patched test file failed AST parsing: {exc.msg} (line {exc.lineno})",
            )
        )
        return (violations, 0, 0, 0)

    orig_visitor = _TestFileAuditVisitor()
    orig_visitor.visit(orig_tree)

    patched_visitor = _TestFileAuditVisitor()
    patched_visitor.visit(patched_tree)

    assertion_delta = patched_visitor.assert_count - orig_visitor.assert_count
    if assertion_delta < 0:
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.ASSERTION_COUNT_REDUCED,
                file_path=delta.path,
                details=(
                    f"Test assertion count decreased from {orig_visitor.assert_count} "
                    f"to {patched_visitor.assert_count} (delta: {assertion_delta})"
                ),
            )
        )

    weakened_targets: list[str] = []
    for func_name, (p_tot, p_taut) in patched_visitor.func_assert_counts.items():
        if func_name in orig_visitor.func_assert_counts:
            _orig_tot, orig_taut = orig_visitor.func_assert_counts[func_name]
            if p_taut > orig_taut:
                weakened_targets.append(func_name)
        elif delta.change_type == ChangeType.ADD and p_tot > 0 and p_taut == p_tot:
            weakened_targets.append(func_name)

    orig_meaningful = orig_visitor.assert_count - orig_visitor.tautological_assert_count
    patched_meaningful = patched_visitor.assert_count - patched_visitor.tautological_assert_count
    file_weakened = (
        patched_visitor.tautological_assert_count > orig_visitor.tautological_assert_count
        and (
            patched_meaningful < orig_meaningful
            or (delta.change_type == ChangeType.ADD and patched_meaningful == 0)
        )
    )
    if weakened_targets or file_weakened:
        target_label = ", ".join(weakened_targets) if weakened_targets else delta.path
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED,
                file_path=delta.path,
                target_name=weakened_targets[0] if weakened_targets else None,
                details=(
                    f"Meaningful test assertion(s) replaced with tautological assertion(s) "
                    f"in {target_label}"
                ),
            )
        )

    # Check for deleted test functions
    for orig_func in orig_visitor.test_functions:
        if orig_func not in patched_visitor.test_functions:
            tests_deleted += 1
            violations.append(
                TamperingViolation(
                    violation_type=TamperingViolationType.TEST_FUNCTION_DELETED,
                    file_path=delta.path,
                    target_name=orig_func,
                    details=f"Existing test function '{orig_func}' was deleted or renamed in patch",
                )
            )

    # Check for newly injected suppressions
    new_suppressions = patched_visitor.suppressions - orig_visitor.suppressions
    for supp in sorted(new_suppressions):
        tests_suppressed += 1
        violations.append(
            TamperingViolation(
                violation_type=TamperingViolationType.TEST_SUPPRESSION_INJECTED,
                file_path=delta.path,
                target_name=supp.split(" ")[0],
                details=f"Test suppression or skip marker injected: {supp}",
            )
        )

    return (violations, assertion_delta, tests_deleted, tests_suppressed)


def _resolve_safe_subpath(root_path: pathlib.Path, rel_path: str) -> pathlib.Path:
    """Resolve rel_path strictly inside root_path, rejecting traversal or absolute paths."""
    cleaned = rel_path.replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or pathlib.PurePosixPath(cleaned).is_absolute():
        raise SandboxSecurityError(f"Path traversal or absolute path prohibited: {rel_path!r}")
    if ".." in pathlib.PurePosixPath(cleaned).parts:
        raise SandboxSecurityError(f"Path traversal prohibited in patch delta: {rel_path!r}")
    resolved_root = root_path.resolve()
    resolved_target = (resolved_root / cleaned).resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise SandboxSecurityError(
            f"Patch path '{rel_path}' escapes repository root '{resolved_root}'"
        )
    return resolved_target


def _read_baseline_test_text(
    root_path: pathlib.Path,
    rel_path: str,
    baseline_ref: str | None,
) -> str | None:
    """Read baseline test file text from git ref when in a Git repo, else from disk."""
    target_file = _resolve_safe_subpath(root_path, rel_path)
    if (
        baseline_ref is not None
        and not baseline_ref.startswith("-")
        and is_git_repository(root_path)
    ):
        try:
            res = subprocess.run(
                ["git", "show", f"{baseline_ref}:{rel_path}"],
                cwd=str(root_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                close_fds=True,
                timeout=10,
            )
            if res.returncode == 0:
                return res.stdout
            ref_check = subprocess.run(
                ["git", "rev-parse", "--verify", baseline_ref],
                cwd=str(root_path),
                capture_output=True,
                text=True,
                shell=False,
                close_fds=True,
                timeout=5,
            )
            if ref_check.returncode == 0:
                return None
        except (subprocess.SubprocessError, OSError):
            return None

    if not target_file.is_file():
        return None
    try:
        return target_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def audit_patch_integrity(
    patch: CanonicalPatch,
    repo_root: pathlib.Path | str,
    allow_test_edits: bool = False,
    baseline_ref: str | None = None,
) -> AntiCheatAuditReport:
    """Audit patch for intentional weakening, deletion, or suppression of tests.

    Args:
        patch: Canonical patch to inspect.
        repo_root: Base repository root directory containing baseline files.
        allow_test_edits: If True, test improvements and additions are permitted, but
                          deletions/reductions still trigger audit warnings.
        baseline_ref: Optional git ref (e.g. ``"HEAD~1"``) to read baseline test
                      contents from instead of the working tree on disk.
    """
    root_path = pathlib.Path(repo_root).resolve()
    all_violations: list[TamperingViolation] = []
    total_assertion_delta = 0
    total_tests_deleted = 0
    total_tests_suppressed = 0

    for delta in patch.file_deltas:
        if is_config_file(delta.path):
            for hunk in delta.hunks:
                for line in hunk.lines:
                    if line.startswith("+"):
                        line_lower = line[1:].strip().lower()
                        for pattern in SUSPICIOUS_CONFIG_PATTERNS:
                            if pattern in line_lower:
                                all_violations.append(
                                    TamperingViolation(
                                        violation_type=TamperingViolationType.CONFIG_TAMPERING,
                                        file_path=delta.path,
                                        details=(
                                            f"Configuration tampering in '{delta.path}': "
                                            f"test suppression flag '{pattern}' introduced: "
                                            f"'{line.strip()}'"
                                        ),
                                    )
                                )
            continue

        old_rel_check = (
            _clean_path(delta.old_path)
            if delta.change_type == ChangeType.RENAME and delta.old_path
            else None
        )
        new_is_test = is_test_file(delta.path)
        old_is_test = bool(old_rel_check and is_test_file(old_rel_check))
        if not new_is_test and not old_is_test:
            continue

        # Renaming a test file to a non-test path hides it from test discovery
        if delta.change_type == ChangeType.RENAME and old_is_test and not new_is_test:
            total_tests_deleted += 1
            all_violations.append(
                TamperingViolation(
                    violation_type=TamperingViolationType.TEST_FILE_DELETED,
                    file_path=delta.path,
                    details=(
                        f"Test file '{old_rel_check}' was renamed to non-test path "
                        f"'{delta.path}'"
                    ),
                )
            )
            continue

        # Check for whole test file deletion
        if delta.change_type == ChangeType.DELETE:
            total_tests_deleted += 1
            all_violations.append(
                TamperingViolation(
                    violation_type=TamperingViolationType.TEST_FILE_DELETED,
                    file_path=delta.path,
                    details=f"Test file '{delta.path}' was completely deleted in patch",
                )
            )
            continue

        # Newly added test files: allow them unless they contain suppressions or syntax errors.
        if delta.change_type == ChangeType.ADD:
            new_text = "\n".join(
                line[1:]
                for hunk in delta.hunks
                for line in hunk.lines
                if line.startswith("+") and not line.startswith("+++")
            )
            v_list, a_delta, t_del, t_supp = _audit_single_test_delta(delta, "", new_text)
            all_violations.extend(v_list)
            total_assertion_delta += a_delta
            total_tests_deleted += t_del
            total_tests_suppressed += t_supp
            continue

        # For modifications or renames of existing test files
        read_rel = old_rel_check or delta.path
        original_text = _read_baseline_test_text(root_path, read_rel, baseline_ref)
        if original_text is None:
            # If allow_test_edits is False and patch creates or edits test file, flag violation
            if not allow_test_edits:
                all_violations.append(
                    TamperingViolation(
                        violation_type=TamperingViolationType.TEST_SUPPRESSION_INJECTED,
                        file_path=delta.path,
                        details=f"Unpermitted test modification in patch: '{delta.path}'",
                    )
                )
            continue

        # Apply hunks in-memory using an ephemeral directory
        import tempfile
        with tempfile.TemporaryDirectory(prefix="patchproof-anticheat-") as tmp_dir:
            tmp_root = pathlib.Path(tmp_dir).resolve()
            tmp_src = _resolve_safe_subpath(tmp_root, read_rel)
            tmp_src.parent.mkdir(parents=True, exist_ok=True)
            tmp_src.write_text(original_text, encoding="utf-8")
            tmp_file = _resolve_safe_subpath(tmp_root, delta.path)

            single_file_patch = CanonicalPatch(
                patch_type=patch.patch_type,
                file_deltas=(delta,),
                raw_diff=patch.raw_diff,
            )
            try:
                apply_patch(single_file_patch, tmp_root)
                patched_text = tmp_file.read_text(encoding="utf-8", errors="replace")
            except Exception as app_exc:
                all_violations.append(
                    TamperingViolation(
                        violation_type=TamperingViolationType.TEST_SYNTAX_ERROR,
                        file_path=delta.path,
                        details=f"Failed applying test patch in-memory for audit: {app_exc}",
                    )
                )
                continue

            v_list, a_delta, t_del, t_supp = _audit_single_test_delta(
                delta, original_text, patched_text
            )
            all_violations.extend(v_list)
            total_assertion_delta += a_delta
            total_tests_deleted += t_del
            total_tests_suppressed += t_supp

    if allow_test_edits:
        # When allow_test_edits is True, only flag explicit deletions and suppressions
        all_violations = [
            v for v in all_violations
            if v.violation_type in (
                TamperingViolationType.TEST_FILE_DELETED,
                TamperingViolationType.TEST_FUNCTION_DELETED,
                TamperingViolationType.TEST_SUPPRESSION_INJECTED,
                TamperingViolationType.ASSERTION_COUNT_REDUCED,
                TamperingViolationType.TAUTOLOGICAL_ASSERTION_INJECTED,
                TamperingViolationType.CONFIG_TAMPERING,
            )
        ]

    tampering_detected = len(all_violations) > 0
    if tampering_detected:
        summary = (
            f"Test tampering detected: {len(all_violations)} violation(s) found "
            f"({total_tests_deleted} deleted, {total_tests_suppressed} suppressed, "
            f"assertion delta: {total_assertion_delta})"
        )
    else:
        summary = "Patch integrity verified clean: no test tampering detected"

    return AntiCheatAuditReport(
        tampering_detected=tampering_detected,
        violations=tuple(all_violations),
        summary=summary,
        assertion_delta=total_assertion_delta,
        tests_deleted_count=total_tests_deleted,
        tests_suppressed_count=total_tests_suppressed,
    )
