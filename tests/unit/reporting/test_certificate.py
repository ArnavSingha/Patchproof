"""Unit tests for the Cryptographic Proof-of-Patch Certificate Engine."""

from __future__ import annotations

import json
import pathlib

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
from patchproof.reporting.certificate import (
    ProofCertificate,
    generate_certificate,
    verify_certificate,
)


def create_mock_result(verdict: PatchVerdict = PatchVerdict.ACCEPTED) -> ComparativeExecutionResult:
    """Helper to create dummy comparative result."""
    t_case = TestCaseResult(name="test_1", outcome=TestOutcome.PASS, duration_seconds=0.01)
    report = TestRunReport(
        test_cases=(t_case,), exit_code=0, duration_seconds=0.01, total_collected=1
    )
    exec_res = ExecutionResult(exit_code=0, duration_seconds=0.01, test_report=report)
    comparison = ComparativeTestCase(
        test_name="test_1",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    return ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=verdict,
        test_comparisons=(comparison,),
        introduced_regressions_count=0,
        summary="Verified clean",
    )


def test_generate_and_verify_valid_certificate() -> None:
    """Test generating a certificate and validating its cryptographic HMAC signature."""
    result = create_mock_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"

    cert = generate_certificate(result, patch_text, secret_key="my-secret-key")

    assert cert.verdict == "accepted"
    assert cert.total_tests == 1
    assert cert.passed_tests == 1
    assert cert.introduced_regressions == 0
    assert cert.sandbox_isolated is True
    assert cert.anti_cheat_passed is True
    assert len(cert.signature) == 64  # SHA-256 hex string

    # Verification must pass with matching secret key
    assert verify_certificate(cert, secret_key="my-secret-key") is True

    # Verification must fail with wrong secret key
    assert verify_certificate(cert, secret_key="wrong-secret-key") is False


def test_tampered_certificate_fails_verification() -> None:
    """Tampering with any field in the certificate must cause signature verification failure."""
    result = create_mock_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"

    cert = generate_certificate(result, patch_text, secret_key="my-secret-key")

    # Tamper with total_tests
    tampered_dict = cert.to_dict()
    tampered_dict["total_tests"] = 999
    tampered_cert = ProofCertificate(**tampered_dict)

    assert verify_certificate(tampered_cert, secret_key="my-secret-key") is False


def test_export_and_import_certificate(tmp_path: pathlib.Path) -> None:
    """Test serializing to JSON and deserializing certificate."""
    result = create_mock_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"
    cert = generate_certificate(result, patch_text, secret_key="test-key")

    out_file = tmp_path / "patchproof.cert.json"
    out_file.write_text(json.dumps(cert.to_dict(), indent=2), encoding="utf-8")

    loaded_dict = json.loads(out_file.read_text(encoding="utf-8"))
    loaded_cert = ProofCertificate(**loaded_dict)

    assert loaded_cert.signature == cert.signature
    assert verify_certificate(loaded_cert, secret_key="test-key") is True


def test_certificate_reflects_tampering_audit_failure() -> None:
    """When test tampering is detected, certificate must reflect anti_cheat_passed=False."""
    t_case = TestCaseResult(name="test_1", outcome=TestOutcome.PASS, duration_seconds=0.01)
    report = TestRunReport(
        test_cases=(t_case,), exit_code=0, duration_seconds=0.01, total_collected=1
    )
    exec_res = ExecutionResult(exit_code=0, duration_seconds=0.01, test_report=report)
    comparison = ComparativeTestCase(
        test_name="test_1",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    result = ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=PatchVerdict.SUSPICIOUS,
        test_comparisons=(comparison,),
        introduced_regressions_count=0,
        test_tampering_detected=True,
        tampering_details=("Test assertion count reduced",),
        summary="Tampering alert",
    )
    patch_text = "--- a/tests/test_x.py\n+++ b/tests/test_x.py\n"
    cert = generate_certificate(result, patch_text, secret_key="test-key")

    assert cert.anti_cheat_passed is False
    assert cert.verdict == "suspicious"
    assert verify_certificate(cert, secret_key="test-key") is True


def test_verify_certificate_rejects_omitted_secret_and_unknown_algorithm() -> None:
    """generate_certificate requires credentials; verify_certificate rejects unknown algorithms."""
    import pytest

    result = create_mock_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"

    # Keyless generation must raise ValueError instead of using an ephemeral secret
    with pytest.raises(ValueError, match="Signing credentials required"):
        generate_certificate(result, patch_text)

    # Valid cert cannot verify with omitted or empty secret_key
    hmac_cert = generate_certificate(result, patch_text, secret_key="my-secret-key")
    assert verify_certificate(hmac_cert) is False
    assert verify_certificate(hmac_cert, secret_key="") is False

    # Unknown algorithm must never fall through to HMAC verification
    unknown_algo_dict = hmac_cert.to_dict()
    unknown_algo_dict["algorithm"] = "none"
    unknown_algo_cert = ProofCertificate(**unknown_algo_dict)
    assert verify_certificate(unknown_algo_cert, secret_key="my-secret-key") is False


def test_canonical_json_distinguishes_zero_from_none_and_pipe_chars() -> None:
    """Canonical JSON v1.1/v2.1 must prevent 0 vs None and '|' delimiter collisions."""
    from patchproof.reporting.asymmetric import generate_ed25519_keypair

    priv_pem, pub_pem = generate_ed25519_keypair()
    t_case = TestCaseResult(name="test_1", outcome=TestOutcome.PASS, duration_seconds=0.01)
    report = TestRunReport(
        test_cases=(t_case,), exit_code=0, duration_seconds=0.01, total_collected=1
    )
    exec_res = ExecutionResult(exit_code=0, duration_seconds=0.01, test_report=report)
    comparison = ComparativeTestCase(
        test_name="test_1",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    result = ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=PatchVerdict.ACCEPTED,
        test_comparisons=(comparison,),
        baseline_assertions_count=0,
        patched_assertions_count=0,
        summary="Zero assertions",
    )
    cert = generate_certificate(
        result,
        "patch",
        private_key_pem=priv_pem,
        signer_identity="ci|prod@patchproof.dev",
    )
    assert cert.version == "2.1"
    assert cert.key_id is not None
    assert verify_certificate(cert, public_key_pem=pub_pem) is True

    # Mutating 0 -> None must invalidate signature
    tampered = cert.to_dict()
    tampered["assertion_baseline_count"] = None
    assert verify_certificate(ProofCertificate(**tampered), public_key_pem=pub_pem) is False


def test_cross_process_ed25519_sign_and_verify(tmp_path: pathlib.Path) -> None:
    """Certificate signed in one process must verify in a separate process using TrustStore."""
    import subprocess
    import sys

    from patchproof.reporting.asymmetric import generate_ed25519_keypair
    from patchproof.reporting.trust_store import TrustStore

    priv_pem, pub_pem = generate_ed25519_keypair()
    store_path = tmp_path / "trust.json"
    store = TrustStore(store_path)
    store.add_key("ci@patchproof.dev", pub_pem, key_id="ci-cross-1")

    cert = generate_certificate(
        create_mock_result(PatchVerdict.ACCEPTED),
        "cross-process-patch",
        private_key_pem=priv_pem,
        signer_identity="ci@patchproof.dev",
        key_id="ci-cross-1",
    )
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(json.dumps(cert.to_dict(), indent=2), encoding="utf-8")

    # Verify in a completely separate Python subprocess with only public TrustStore
    verify_code = (
        "import json, pathlib; "
        "from patchproof.reporting.certificate import ProofCertificate; "
        "from patchproof.reporting.trust_store import TrustStore; "
        f"cert = ProofCertificate(**json.loads(pathlib.Path(r'{cert_path}').read_text())); "
        f"key = TrustStore(r'{store_path}').verify_certificate(cert); "
        "assert key is not None and key.key_id == 'ci-cross-1'"
    )
    import os

    env = os.environ.copy()
    src_dir = str(pathlib.Path(__file__).resolve().parents[3] / "src")
    env["PYTHONPATH"] = (
        f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
    )
    proc = subprocess.run(
        [sys.executable, "-c", verify_code],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_verify_certificate_rejects_unknown_versions() -> None:
    """verify_certificate must reject any cert.version outside ('1.0', '2.0', '1.1', '2.1')."""
    result = create_mock_result(PatchVerdict.ACCEPTED)
    base_cert = generate_certificate(result, "patch", secret_key="ver-test-secret")
    for bad_version in ("0.9", "3.0", "", "2.1 ", "1.0\n", "legacy"):
        data = base_cert.to_dict()
        data["version"] = bad_version
        assert verify_certificate(ProofCertificate(**data), secret_key="ver-test-secret") is False


def test_verify_certificate_rejects_unknown_version_and_version_algo_mismatch() -> None:
    """verify_certificate must reject unknown versions and version/algorithm mismatches."""

    from patchproof.reporting.asymmetric import generate_ed25519_keypair

    result = create_mock_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"

    # Sign valid Ed25519 (version="2.1") and HMAC (version="1.1") certs
    priv_pem, pub_pem = generate_ed25519_keypair()
    ed25519_cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    hmac_cert = generate_certificate(result, patch_text, secret_key="test-key")

    # Mutate cert.version to invalid values -> must return False
    for bad_version in ("9.9", "", "3.0", "2.1 "):
        data = ed25519_cert.to_dict()
        data["version"] = bad_version
        assert verify_certificate(ProofCertificate(**data), public_key_pem=pub_pem) is False, (
            f"Ed25519 cert with version={bad_version!r} should reject"
        )

        data = hmac_cert.to_dict()
        data["version"] = bad_version
        assert verify_certificate(ProofCertificate(**data), secret_key="test-key") is False, (
            f"HMAC cert with version={bad_version!r} should reject"
        )

    # Verify mismatched version/algorithm pairs return False
    # Ed25519 with version "1.1"
    data = ed25519_cert.to_dict()
    data["version"] = "1.1"
    data["algorithm"] = "Ed25519"
    assert verify_certificate(ProofCertificate(**data), public_key_pem=pub_pem) is False, (
        "Ed25519 with version 1.1 should reject"
    )

    # HMAC-SHA256 with version "2.1"
    data = hmac_cert.to_dict()
    data["version"] = "2.1"
    data["algorithm"] = "HMAC-SHA256"
    assert verify_certificate(ProofCertificate(**data), secret_key="test-key") is False, (
        "HMAC-SHA256 with version 2.1 should reject"
    )


def test_canonical_json_payload_injectivity() -> None:
    """Distinct certificate fields must produce distinct canonical JSON byte sequences."""
    from patchproof.reporting.certificate import _compute_canonical_json_payload

    def _payload(**overrides: object) -> bytes:
        defaults: dict[str, object] = {
            "version": "2.1",
            "patch_sha256": "abc123",
            "base_commit": "deadbeef",
            "verdict": "accepted",
            "total_tests": 1,
            "passed_tests": 1,
            "introduced_regressions": 0,
            "sandbox_isolated": True,
            "anti_cheat_passed": True,
            "algorithm": "Ed25519",
            "signer_identity": "ci@patchproof.dev",
            "key_id": "k1",
            "assertion_baseline_count": 0,
            "assertion_patched_count": 0,
            "created_at_iso": "2026-12-20T00:00:00+00:00",
        }
        defaults.update(overrides)
        return _compute_canonical_json_payload(**defaults)  # type: ignore[arg-type]

    assert _payload(assertion_baseline_count=0) != _payload(assertion_baseline_count=None)
    assert _payload(assertion_patched_count=0) != _payload(assertion_patched_count=None)
    assert _payload(base_commit="") != _payload(base_commit=None)
    assert _payload(signer_identity="") != _payload(signer_identity=None)
    assert _payload(key_id="") != _payload(key_id=None)
    assert _payload(signer_identity="a|b", key_id="") != _payload(signer_identity="a", key_id="b")
    assert _payload(signer_identity='ci"ü') != _payload(signer_identity="ci\\u00fc")
    assert _payload(sandbox_isolated=True) != _payload(sandbox_isolated=False)
    assert _payload(anti_cheat_passed=True) != _payload(anti_cheat_passed=False)
    # total_tests and passed_tests are distinct fields; setting one differently
    # from the other must produce different byte sequences
    assert _payload(total_tests=2) != _payload(passed_tests=1)


def test_generate_certificate_uses_nonced_assertion_telemetry() -> None:
    """Certificate must record nonced assertion telemetry from ComparativeExecutionResult."""
    t_case = TestCaseResult(name="test_1", outcome=TestOutcome.PASS, duration_seconds=0.01)
    report = TestRunReport(
        test_cases=(t_case,), exit_code=0, duration_seconds=0.01, total_collected=1
    )
    nonced_stdout = (
        'PATCHPROOF_RUNTIME_PROFILE_deadbeef:{"collected_count": 1, '
        '"executed_count": 1, "executed_assertions": 5, '
        '"assertions_by_test": {"test_1": 5}, "skipped_count": 0}\n'
    )
    exec_res = ExecutionResult(
        exit_code=0, stdout=nonced_stdout, duration_seconds=0.01, test_report=report
    )
    comparison = ComparativeTestCase(
        test_name="test_1",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    result = ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=PatchVerdict.ACCEPTED,
        test_comparisons=(comparison,),
        baseline_assertions_count=5,
        patched_assertions_count=6,
        summary="Verified clean",
    )
    cert = generate_certificate(result, "patch", secret_key="test-key")
    assert cert.assertion_baseline_count == 5
    assert cert.assertion_patched_count == 6
