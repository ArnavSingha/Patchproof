"""Focused unit tests for Slice B hardening across certificate, factory, SBOM, and mutator."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from pydantic import BaseModel, ValidationError

from patchproof.core.mutator import (
    DifferentialMutationReport,
    Mutant,
    MutantStatus,
    score_mutation_results,
)
from patchproof.factory.engine import FactoryEngine
from patchproof.factory.models import (
    BlastRadiusReport,
    FactoryLineage,
    FactoryRunResult,
    HybridLoopState,
    RiskLevel,
)
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ComparativeTestCase,
    ExecutionResult,
    PatchVerdict,
    RegressionClassification,
    TestCaseResult,
    TestOutcome,
    TestRunReport,
)
from patchproof.reporting.asymmetric import generate_ed25519_keypair
from patchproof.reporting.certificate import (
    CertificateAlgorithm,
    CertificateVersion,
    ProofCertificate,
    generate_certificate,
    verify_certificate,
)
from patchproof.reporting.sbom import _parse_pyproject_toml


def _make_comparative_result(
    *,
    baseline_stdout: str = "",
    patched_stdout: str = "",
    baseline_assertions_count: int | None = None,
    patched_assertions_count: int | None = None,
) -> ComparativeExecutionResult:
    test_case = TestCaseResult(name="test_1", outcome=TestOutcome.PASS, duration_seconds=0.01)
    report = TestRunReport(
        test_cases=(test_case,),
        exit_code=0,
        duration_seconds=0.01,
        total_collected=1,
    )
    baseline_exec = ExecutionResult(
        exit_code=0,
        stdout=baseline_stdout,
        duration_seconds=0.01,
        test_report=report,
    )
    patched_exec = ExecutionResult(
        exit_code=0,
        stdout=patched_stdout,
        duration_seconds=0.01,
        test_report=report,
    )
    comparison = ComparativeTestCase(
        test_name="test_1",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    return ComparativeExecutionResult(
        baseline_result=baseline_exec,
        patched_result=patched_exec,
        verdict=PatchVerdict.ACCEPTED,
        test_comparisons=(comparison,),
        introduced_regressions_count=0,
        baseline_assertions_count=baseline_assertions_count,
        patched_assertions_count=patched_assertions_count,
        summary="Verified clean",
    )


def _make_factory_result(
    *,
    lineage: FactoryLineage = FactoryLineage.LINEAGE_B,
    status: HybridLoopState = HybridLoopState.PASSED,
    shipped_to_production: bool = False,
    operator_approval_required: bool = True,
    provenance_signature: str | None = "sig-ed25519-test",
    provenance_key: str | None = "pub-ed25519-test",
    blast_radius_lineage: FactoryLineage | None = None,
) -> FactoryRunResult:
    report = BlastRadiusReport(
        risk_level=RiskLevel.HIGH if lineage == FactoryLineage.LINEAGE_B else RiskLevel.LOW,
        lineage=blast_radius_lineage or lineage,
        is_contained=lineage == FactoryLineage.LINEAGE_A,
        rationale="Test blast radius report",
    )
    return FactoryRunResult(
        run_id="run-hardening-1",
        lineage=lineage,
        status=status,
        iterations=1,
        blast_radius=report,
        provenance_signature=provenance_signature,
        provenance_key=provenance_key,
        shipped_to_production=shipped_to_production,
        operator_approval_required=operator_approval_required,
    )


# ---------------------------------------------------------------------------
# 1. Certificate hardening tests
# ---------------------------------------------------------------------------


def test_certificate_enums_and_frozen_pydantic_model() -> None:
    """Certificate enums are StrEnums and ProofCertificate is a frozen Pydantic BaseModel."""
    assert issubclass(CertificateAlgorithm, StrEnum)
    assert issubclass(CertificateVersion, StrEnum)
    assert CertificateAlgorithm.HMAC_SHA256.value == "HMAC-SHA256"
    assert CertificateAlgorithm.ED25519.value == "Ed25519"
    assert CertificateVersion.V1_0.value == "1.0"
    assert CertificateVersion.V1_1.value == "1.1"
    assert CertificateVersion.V2_0.value == "2.0"
    assert CertificateVersion.V2_1.value == "2.1"

    cert = generate_certificate(_make_comparative_result(), "patch", secret_key="secret-1")
    assert isinstance(cert, BaseModel)
    data = cert.to_dict()
    assert data["version"] == CertificateVersion.V1_1
    assert data["algorithm"] == CertificateAlgorithm.HMAC_SHA256

    attr_name = "verdict"
    with pytest.raises(ValidationError):
        setattr(cert, attr_name, "rejected")


def test_generate_certificate_passes_runtime_guard_nonce() -> None:
    """generate_certificate forwards runtime_guard_nonce when falling back to stdout parsing."""
    nonce = "deadbeef42"
    spoofed = (
        '__PATCHPROOF_RUNTIME_PROFILE__={"collected_count": 1, "executed_count": 1, '
        '"executed_assertions": 999, "assertions_by_test": {"test_1": 999}}\n'
    )
    base_nonced = (
        f'__PATCHPROOF_RUNTIME_PROFILE_{nonce}__={{"collected_count": 1, "executed_count": 1, '
        '"executed_assertions": 4, "assertions_by_test": {"test_1": 4}}\n'
    )
    patch_nonced = (
        f'__PATCHPROOF_RUNTIME_PROFILE_{nonce}__={{"collected_count": 1, "executed_count": 1, '
        '"executed_assertions": 7, "assertions_by_test": {"test_1": 7}}\n'
    )
    result = _make_comparative_result(
        baseline_stdout=spoofed + base_nonced,
        patched_stdout=spoofed + patch_nonced,
    )

    cert = generate_certificate(
        result,
        "patch",
        secret_key="secret-1",
        runtime_guard_nonce=nonce,
    )
    assert cert.assertion_baseline_count == 4
    assert cert.assertion_patched_count == 7

    wrong_nonce_cert = generate_certificate(
        result,
        "patch",
        secret_key="secret-1",
        runtime_guard_nonce="wrong-nonce",
    )
    assert wrong_nonce_cert.assertion_baseline_count is None
    assert wrong_nonce_cert.assertion_patched_count is None

    unnonced_cert = generate_certificate(
        result,
        "patch",
        secret_key="secret-1",
        runtime_guard_nonce=None,
        allow_unnonced_profile=False,
    )
    assert unnonced_cert.assertion_baseline_count is None
    assert unnonced_cert.assertion_patched_count is None


def test_generate_certificate_loads_private_key_once_when_key_id_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ed25519 private_key_pem is deserialized only once even when deriving key_id."""
    priv_pem, pub_pem = generate_ed25519_keypair()
    orig_loader = serialization.load_pem_private_key
    call_count = 0

    def counting_loader(*args: Any, **kwargs: Any) -> Any:
        nonlocal call_count
        call_count += 1
        return orig_loader(*args, **kwargs)

    monkeypatch.setattr(serialization, "load_pem_private_key", counting_loader)

    cert = generate_certificate(
        _make_comparative_result(),
        "patch",
        private_key_pem=priv_pem,
        key_id=None,
    )
    assert call_count == 1
    assert cert.key_id is not None
    assert len(cert.key_id) == 16
    assert verify_certificate(cert, public_key_pem=pub_pem) is True


def test_verify_certificate_returns_false_for_unknown_and_mismatched_pairs() -> None:
    """ProofCertificate accepts tampered metadata; verify_certificate returns False cleanly."""
    priv_pem, pub_pem = generate_ed25519_keypair()
    ed_cert = generate_certificate(_make_comparative_result(), "patch", private_key_pem=priv_pem)
    hmac_cert = generate_certificate(_make_comparative_result(), "patch", secret_key="secret-1")

    unknown_algo = ed_cert.to_dict()
    unknown_algo["algorithm"] = "RSA-PSS"
    assert verify_certificate(ProofCertificate(**unknown_algo), public_key_pem=pub_pem) is False

    unknown_ver = hmac_cert.to_dict()
    unknown_ver["version"] = "9.9"
    assert verify_certificate(ProofCertificate(**unknown_ver), secret_key="secret-1") is False

    mismatch_ed = ed_cert.to_dict()
    mismatch_ed["version"] = CertificateVersion.V1_1
    assert verify_certificate(ProofCertificate(**mismatch_ed), public_key_pem=pub_pem) is False

    mismatch_hmac = hmac_cert.to_dict()
    mismatch_hmac["version"] = CertificateVersion.V2_1
    assert verify_certificate(ProofCertificate(**mismatch_hmac), secret_key="secret-1") is False

    coerced_total = hmac_cert.to_dict()
    coerced_total["total_tests"] = str(coerced_total["total_tests"])
    with pytest.raises(ValidationError):
        ProofCertificate(**coerced_total)


# ---------------------------------------------------------------------------
# 2. FactoryEngine.operator_approve hardening tests
# ---------------------------------------------------------------------------


def test_operator_approve_valid_lineage_b_passed_run() -> None:
    """operator_approve promotes an unshipped Lineage B PASSED run requiring approval."""
    engine = FactoryEngine()
    pending_result = _make_factory_result()

    approved = engine.operator_approve(pending_result)
    assert approved.shipped_to_production is True
    assert approved.operator_approval_required is False
    assert approved.lineage == FactoryLineage.LINEAGE_B
    assert approved.status == HybridLoopState.PASSED


def test_operator_approve_rejects_non_lineage_b() -> None:
    """operator_approve raises ValueError for non-Lineage B runs."""
    engine = FactoryEngine()
    lineage_a_res = _make_factory_result(lineage=FactoryLineage.LINEAGE_A)

    with pytest.raises(ValueError, match="lineage"):
        engine.operator_approve(lineage_a_res)


@pytest.mark.parametrize(
    "bad_status",
    [
        HybridLoopState.INIT,
        HybridLoopState.EVALUATING,
        HybridLoopState.RETRYING,
        HybridLoopState.FAILED,
        HybridLoopState.EXCEPTION_QUEUED,
    ],
)
def test_operator_approve_rejects_non_passed_status(bad_status: HybridLoopState) -> None:
    """operator_approve raises ValueError when status is not PASSED."""
    engine = FactoryEngine()
    failed_res = _make_factory_result(status=bad_status)

    with pytest.raises(ValueError, match="status"):
        engine.operator_approve(failed_res)


def test_operator_approve_rejects_already_shipped() -> None:
    """operator_approve raises ValueError if run is already shipped to production."""
    engine = FactoryEngine()
    shipped_res = _make_factory_result(shipped_to_production=True)

    with pytest.raises(ValueError, match="shipped"):
        engine.operator_approve(shipped_res)

    approved = engine.operator_approve(_make_factory_result())
    with pytest.raises(ValueError, match="shipped"):
        engine.operator_approve(approved)


def test_operator_approve_rejects_when_approval_not_required() -> None:
    """operator_approve raises ValueError when operator_approval_required is False."""
    engine = FactoryEngine()
    no_approval_res = _make_factory_result(
        shipped_to_production=False,
        operator_approval_required=False,
    )

    with pytest.raises(ValueError, match="operator approval"):
        engine.operator_approve(no_approval_res)


def test_operator_approve_rejects_missing_provenance_or_mismatched_blast_radius() -> None:
    """operator_approve rejects unsigned runs and mismatched blast_radius lineage."""
    engine = FactoryEngine()
    with pytest.raises(ValueError, match="provenance"):
        engine.operator_approve(_make_factory_result(provenance_signature=None))
    with pytest.raises(ValueError, match="provenance"):
        engine.operator_approve(_make_factory_result(provenance_key=None))
    with pytest.raises(ValueError, match="blast radius"):
        engine.operator_approve(_make_factory_result(blast_radius_lineage=FactoryLineage.LINEAGE_A))


# ---------------------------------------------------------------------------
# 3. SBOM pyproject.toml tomllib parsing tests
# ---------------------------------------------------------------------------


def test_parse_pyproject_toml_pep508_and_ignores_classifiers_keywords() -> None:
    """_parse_pyproject_toml strips extras/markers and ignores classifiers/keywords."""
    content = """
[project]
name = "demo-pkg"
keywords = [
    "testing",
    "verification",
    "sandbox",
]
classifiers = [
    "Development Status :: 4 - Beta",
    "Programming Language :: Python :: 3.11",
]
dependencies = [
    "requests[security,socks]>=2.28.0,<3.0; python_version >= '3.11'",
    "uvicorn[standard]>=0.20.0",
    "importlib_metadata==7.0.0 ; python_version < '3.12'",
    "flask",
    "pydantic[email]",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0.0",
]

[tool.ruff]
line-length = 100
"""
    deps = _parse_pyproject_toml(content)
    assert deps == {
        "requests": "[security,socks]>=2.28.0,<3.0",
        "uvicorn": "[standard]>=0.20.0",
        "importlib-metadata": "==7.0.0",
        "flask": "*",
        "pydantic": "[email]",
    }
    assert "testing" not in deps
    assert "verification" not in deps
    assert "pytest" not in deps


def test_parse_pyproject_toml_pep503_normalization() -> None:
    """_parse_pyproject_toml collapses dots, underscores, and repeated separators."""
    content = """
[project]
name = "demo"
dependencies = [
    "Zope.Interface>=6.0",
    "foo__bar..baz==1.0",
]
"""
    assert _parse_pyproject_toml(content) == {
        "zope-interface": ">=6.0",
        "foo-bar-baz": "==1.0",
    }


def test_parse_pyproject_toml_malformed_and_missing_sections() -> None:
    """_parse_pyproject_toml returns empty dict on invalid TOML or missing dependencies."""
    assert _parse_pyproject_toml("[project\ndependencies = ['broken") == {}
    assert _parse_pyproject_toml("[tool.ruff]\nline-length = 100\n") == {}
    assert _parse_pyproject_toml('[project]\nname = "demo"\ndependencies = "bad"\n') == {}


# ---------------------------------------------------------------------------
# 4. Mutator MutantStatus and pending_mutants tests
# ---------------------------------------------------------------------------


def test_mutant_status_property_maps_tri_state_killed() -> None:
    """Mutant.status maps True->KILLED, False->SURVIVED, None->PENDING."""
    assert issubclass(MutantStatus, StrEnum)

    m_killed = Mutant("m1", "a.py", 1, "d1", "x", killed=True)
    m_survived = Mutant("m2", "a.py", 2, "d2", "y", killed=False)
    m_pending = Mutant("m3", "a.py", 3, "d3", "z", killed=None)

    assert m_killed.status is MutantStatus.KILLED
    assert m_survived.status is MutantStatus.SURVIVED
    assert m_pending.status is MutantStatus.PENDING


def test_score_mutation_results_counts_pending_and_scores_evaluated() -> None:
    """score_mutation_results excludes pending mutants from the score denominator."""
    mutants = [
        Mutant("m1", "a.py", 1, "d1", "x", killed=True),
        Mutant("m2", "a.py", 2, "d2", "y", killed=True),
        Mutant("m3", "a.py", 3, "d3", "z", killed=False),
        Mutant("m4", "a.py", 4, "d4", "w", killed=None),
        Mutant("m5", "a.py", 5, "d5", "v", killed=None),
    ]

    report = score_mutation_results(mutants)
    assert report.total_mutants == 5
    assert report.killed_mutants == 2
    assert report.survived_mutants == 1
    assert report.pending_mutants == 2
    assert report.mutation_score == pytest.approx(200.0 / 3.0)
    assert report.to_dict()["pending_mutants"] == 2


def test_score_mutation_results_all_pending_and_default_pending_compat() -> None:
    """Zero evaluated mutants scores 0.0 and fails threshold; pending defaults to 0."""
    pending_only = [
        Mutant("m1", "a.py", 1, "d1", "x", killed=None),
        Mutant("m2", "a.py", 2, "d2", "y", killed=None),
    ]
    report = score_mutation_results(pending_only)
    assert report.total_mutants == 2
    assert report.killed_mutants == 0
    assert report.survived_mutants == 0
    assert report.pending_mutants == 2
    assert report.mutation_score == 0.0
    assert report.is_sufficiently_killed(70.0) is False

    partial = score_mutation_results([
        Mutant("m1", "a.py", 1, "d1", "x", killed=True),
        Mutant("m2", "a.py", 2, "d2", "y", killed=None),
    ])
    assert partial.is_sufficiently_killed(70.0) is False

    legacy_report = DifferentialMutationReport(
        total_mutants=1,
        killed_mutants=1,
        survived_mutants=0,
        mutation_score=100.0,
    )
    assert legacy_report.pending_mutants == 0
    assert legacy_report.is_sufficiently_killed(70.0) is True
