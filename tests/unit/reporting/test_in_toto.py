"""Unit tests for in-toto v1.0 Attestation and SLSA Provenance generation."""

from __future__ import annotations

import base64
import datetime

import pytest

from patchproof import __version__
from patchproof.exceptions import SandboxSecurityError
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
from patchproof.reporting.certificate import generate_certificate
from patchproof.reporting.in_toto import (
    PAE,
    build_dsse_envelope,
    build_in_toto_statement,
    verify_dsse_envelope,
)


def create_mock_comp_result(
    verdict: PatchVerdict = PatchVerdict.ACCEPTED,
) -> ComparativeExecutionResult:
    """Helper to create dummy ComparativeExecutionResult."""
    stdout_profile = (
        '__PATCHPROOF_RUNTIME_PROFILE__={"collected_count": 1, "executed_count": 1, '
        '"executed_assertions": 4, "assertions_by_test": {}}'
    )
    test_case = TestCaseResult(
        name="test_math",
        outcome=TestOutcome.PASS,
        duration_seconds=0.15,
    )
    exec_res = ExecutionResult(
        exit_code=0,
        stdout=stdout_profile,
        duration_seconds=0.15,
        test_report=TestRunReport(
            test_cases=(test_case,), exit_code=0, duration_seconds=0.15, total_collected=1
        ),
    )
    comp_case = ComparativeTestCase(
        test_name="test_math",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    return ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=verdict,
        test_comparisons=(comp_case,),
        introduced_regressions_count=0,
        summary="Verified zero regression",
    )


def test_pae_encoding() -> None:
    """Verify Pre-Authentication Encoding conforms to DSSE v1 spec."""
    payload_type = "application/vnd.in-toto+json"
    body = b'{"hello": "world"}'
    encoded = PAE(payload_type, body)
    expected_header = f"DSSEv1 {len(payload_type)} {payload_type} {len(body)} ".encode("ascii")
    assert encoded == expected_header + body


def test_build_in_toto_statement_structure() -> None:
    """Verify in-toto Statement v1 structure conforms to the specification."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-a\n+b\n"
    priv_pem, _pub_pem = generate_ed25519_keypair()
    cert = generate_certificate(
        result,
        patch_text,
        base_commit="abc123commit",
        private_key_pem=priv_pem,
        signer_identity="ci@patchproof.dev",
    )

    statement = build_in_toto_statement(
        cert=cert,
        result=result,
        patch_content=patch_text,
        builder_id="https://patchproof.dev/docker-sandbox",
    )

    assert statement["_type"] == "https://in-toto.io/Statement/v1"
    assert len(statement["subject"]) == 1
    assert statement["subject"][0]["name"] == "patch.diff"
    assert "sha256" in statement["subject"][0]["digest"]
    assert statement["predicateType"] == "https://slsa.dev/provenance/v1"

    from patchproof import __version__

    predicate = statement["predicate"]
    assert "buildDefinition" in predicate
    assert "runDetails" in predicate
    assert predicate["buildDefinition"]["buildType"] == (
        f"https://patchproof.dev/verifier/v{__version__}"
    )
    ext_params = predicate["buildDefinition"]["externalParameters"]
    assert ext_params["signer_identity_is_placeholder"] is False
    assert predicate["runDetails"]["builder"]["id"] == "https://patchproof.dev/docker-sandbox"
    assert predicate["runDetails"]["byproducts"][0]["verdict"] == "accepted"


def test_dsse_envelope_sign_and_verify() -> None:
    """Test DSSE envelope creation, signing, and verification with Ed25519."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, pub_pem = generate_ed25519_keypair()
    cert = generate_certificate(
        result,
        patch_text,
        private_key_pem=priv_pem,
        signer_identity="key-1",
    )

    statement = build_in_toto_statement(
        cert=cert,
        result=result,
        patch_content=patch_text,
    )

    envelope = build_dsse_envelope(
        statement=statement,
        private_key_pem=priv_pem,
        key_id="key-1",
    )

    assert envelope["payloadType"] == "application/vnd.in-toto+json"
    assert "payload" in envelope
    assert len(envelope["signatures"]) == 1
    assert envelope["signatures"][0]["keyid"] == "key-1"
    assert verify_dsse_envelope(envelope, public_key_pem=pub_pem) is True


def test_dsse_tampered_payload_rejected() -> None:
    """Verify that tampering with any payload byte breaks cryptographic verification."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, pub_pem = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    statement = build_in_toto_statement(cert, result, patch_text)
    envelope = build_dsse_envelope(statement, priv_pem, key_id="key-1")

    # Decode payload, flip a character, re-encode
    raw_payload = base64.b64decode(envelope["payload"].encode("ascii"))
    tampered_bytes = raw_payload.replace(b"accepted", b"rejected")
    tampered_envelope = {
        "payloadType": envelope["payloadType"],
        "payload": base64.b64encode(tampered_bytes).decode("ascii"),
        "signatures": envelope["signatures"],
    }
    assert verify_dsse_envelope(tampered_envelope, public_key_pem=pub_pem) is False


def test_dsse_wrong_key_rejected() -> None:
    """Verify that validating against an unrelated Ed25519 public key fails."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, _pub_pem = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    statement = build_in_toto_statement(cert, result, patch_text)
    envelope = build_dsse_envelope(statement, priv_pem, key_id="key-1")

    _, unrelated_pub_pem = generate_ed25519_keypair()
    assert verify_dsse_envelope(envelope, public_key_pem=unrelated_pub_pem) is False


def test_pae_edge_cases_empty_and_unicode() -> None:
    """Verify PAE encoding handles empty inputs and non-ASCII unicode safely."""
    # Empty type and body
    encoded_empty = PAE("", b"")
    assert encoded_empty == b"DSSEv1 0  0 "

    # Unicode payload type and UTF-8 multibyte body
    unicode_type = "application/vnd.in-toto+json;charset=utf-8"
    unicode_body = "Provenance attestation: \u2714 verified \U0001f512".encode("utf-8")
    encoded_unicode = PAE(unicode_type, unicode_body)
    assert encoded_unicode.startswith(b"DSSEv1 ")
    assert str(len(unicode_type.encode("utf-8"))).encode("ascii") in encoded_unicode
    assert str(len(unicode_body)).encode("ascii") in encoded_unicode


def test_dsse_round_trip_json_serialization() -> None:
    """Verify envelope survives JSON serialization/deserialization with signature intact."""
    import json

    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, pub_pem = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    statement = build_in_toto_statement(cert, result, patch_text)
    original_envelope = build_dsse_envelope(statement, priv_pem, key_id="key-roundtrip")

    serialized = json.dumps(original_envelope)
    deserialized = json.loads(serialized)

    assert verify_dsse_envelope(deserialized, public_key_pem=pub_pem) is True


def test_dsse_envelope_multi_signature_support() -> None:
    """Verify DSSE envelope supports appending secondary Ed25519 signatures."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem1, pub_pem1 = generate_ed25519_keypair()
    priv_pem2, pub_pem2 = generate_ed25519_keypair()

    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem1)
    statement = build_in_toto_statement(cert, result, patch_text)

    # Primary envelope
    envelope = build_dsse_envelope(statement, priv_pem1, key_id="key-primary")

    # Secondary signer signs exact same PAE bytes
    statement_bytes = base64.b64decode(envelope["payload"].encode("ascii"))
    pae_bytes = PAE(envelope["payloadType"], statement_bytes)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key2 = serialization.load_pem_private_key(priv_pem2.encode("utf-8"), password=None)
    assert isinstance(key2, ed25519.Ed25519PrivateKey)
    sig2_b64 = base64.b64encode(key2.sign(pae_bytes)).decode("ascii")

    envelope["signatures"].append({"keyid": "key-secondary", "sig": sig2_b64})

    assert len(envelope["signatures"]) == 2
    assert verify_dsse_envelope(envelope, public_key_pem=pub_pem1) is True
    # Verify second signature directly
    from patchproof.reporting.asymmetric import verify_payload_ed25519
    assert verify_payload_ed25519(pae_bytes, sig2_b64, pub_pem2) is True


def test_in_toto_statement_builder_version_matches_package() -> None:
    """Verify builder version accurately tracks patchproof.__version__."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, _ = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    statement = build_in_toto_statement(cert, result, patch_text)

    builder_info = statement["predicate"]["runDetails"]["builder"]
    assert builder_info["version"]["patchproof"] == __version__


def test_in_toto_statement_execution_timestamps_duration() -> None:
    """Verify that finishedOn is strictly greater than startedOn by execution duration."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, _ = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    statement = build_in_toto_statement(cert, result, patch_text)

    metadata = statement["predicate"]["runDetails"]["metadata"]
    start = datetime.datetime.fromisoformat(metadata["startedOn"])
    finish = datetime.datetime.fromisoformat(metadata["finishedOn"])
    assert finish > start
    assert (finish - start).total_seconds() >= 0.15


def test_in_toto_statement_populated_dependencies() -> None:
    """Verify resolvedDependencies array is populated when dependencies are provided."""
    result = create_mock_comp_result(PatchVerdict.ACCEPTED)
    patch_text = "--- a/bar.py\n+++ b/bar.py\n@@ -1 +1 @@\n-old\n+new\n"
    priv_pem, _ = generate_ed25519_keypair()
    cert = generate_certificate(result, patch_text, private_key_pem=priv_pem)
    deps = {"cryptography": "42.0.0", "pydantic": "2.8.0"}
    statement = build_in_toto_statement(cert, result, patch_text, dependencies=deps)

    resolved = statement["predicate"]["buildDefinition"]["resolvedDependencies"]
    assert len(resolved) == 2
    assert {"uri": "pkg:pypi/cryptography@42.0.0"} in resolved
    assert {"uri": "pkg:pypi/pydantic@2.8.0"} in resolved


def test_verdict_accepted_requires_non_zero_passed_tests() -> None:
    """Verify that ACCEPTED verdict is rejected if 0 tests passed while tests exist."""
    stdout_profile = (
        '__PATCHPROOF_RUNTIME_PROFILE__={"collected_count": 1, "executed_count": 1, '
        '"executed_assertions": 4, "assertions_by_test": {}}'
    )
    # Patched result has 0 passed tests
    exec_res = ExecutionResult(
        exit_code=0,
        stdout=stdout_profile,
        duration_seconds=0.15,
        test_report=TestRunReport(
            test_cases=(), exit_code=0, duration_seconds=0.15, total_collected=1
        ),
    )
    comp_case = ComparativeTestCase(
        test_name="test_math",
        baseline_outcome=TestOutcome.PASS,
        patched_outcome=TestOutcome.PASS,
        classification=RegressionClassification.CLEAN_PRESERVATION,
    )
    with pytest.raises(SandboxSecurityError, match="zero tests passed"):
        ComparativeExecutionResult(
            baseline_result=exec_res,
            patched_result=exec_res,
            verdict=PatchVerdict.ACCEPTED,
            test_comparisons=(comp_case,),
            introduced_regressions_count=0,
            summary="Invalid accepted verdict",
        )
