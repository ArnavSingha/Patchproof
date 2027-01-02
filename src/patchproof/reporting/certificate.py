"""Cryptographic Proof-of-Patch Attestation Engine.

Generates and validates tamper-proof signed verification certificates proving
that code patches were evaluated in an isolated zero-network sandbox without regressions.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import pathlib
from enum import StrEnum
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from pydantic import BaseModel, ConfigDict

from patchproof.core.runtime_guard import extract_runtime_profile
from patchproof.models.sandbox import ComparativeExecutionResult
from patchproof.reporting.asymmetric import verify_payload_ed25519


class CertificateAlgorithm(StrEnum):
    """Supported signing algorithms for Proof-of-Patch certificates."""

    HMAC_SHA256 = "HMAC-SHA256"
    ED25519 = "Ed25519"


class CertificateVersion(StrEnum):
    """Supported Proof-of-Patch certificate schema versions."""

    V1_0 = "1.0"
    V1_1 = "1.1"
    V2_0 = "2.0"
    V2_1 = "2.1"


_VALID_ALGORITHMS = frozenset({CertificateAlgorithm.ED25519, CertificateAlgorithm.HMAC_SHA256})
_ED25519_VERSIONS = frozenset({CertificateVersion.V2_0, CertificateVersion.V2_1})
_HMAC_VERSIONS = frozenset({CertificateVersion.V1_0, CertificateVersion.V1_1})
_CANONICAL_JSON_VERSIONS = frozenset({CertificateVersion.V1_1, CertificateVersion.V2_1})
_LEGACY_VERSIONS = frozenset({CertificateVersion.V1_0, CertificateVersion.V2_0})


class ProofCertificate(BaseModel):
    """Tamper-evident certificate of sandboxed patch verification."""

    model_config = ConfigDict(frozen=True, strict=True)

    version: str
    patch_sha256: str
    base_commit: str | None
    verdict: str
    total_tests: int
    passed_tests: int
    introduced_regressions: int
    sandbox_isolated: bool
    created_at_iso: str
    signature: str
    anti_cheat_passed: bool = True
    algorithm: str = CertificateAlgorithm.HMAC_SHA256.value
    public_key_pem: str | None = None
    signer_identity: str | None = None
    assertion_baseline_count: int | None = None
    assertion_patched_count: int | None = None
    key_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert certificate to serializable dictionary."""
        return self.model_dump()


def _compute_canonical_json_payload(
    version: str,
    patch_sha256: str,
    base_commit: str | None,
    verdict: str,
    total_tests: int,
    passed_tests: int,
    introduced_regressions: int,
    sandbox_isolated: bool,
    anti_cheat_passed: bool,
    algorithm: str,
    signer_identity: str | None,
    key_id: str | None,
    assertion_baseline_count: int | None,
    assertion_patched_count: int | None,
    created_at_iso: str,
) -> bytes:
    """Generate canonical JSON byte string for signature computation (versions 1.1 and 2.1)."""
    data = {
        "version": version,
        "patch_sha256": patch_sha256,
        "base_commit": base_commit,
        "verdict": verdict,
        "total_tests": total_tests,
        "passed_tests": passed_tests,
        "introduced_regressions": introduced_regressions,
        "sandbox_isolated": sandbox_isolated,
        "anti_cheat_passed": anti_cheat_passed,
        "algorithm": algorithm,
        "signer_identity": signer_identity,
        "key_id": key_id,
        "assertion_baseline_count": assertion_baseline_count,
        "assertion_patched_count": assertion_patched_count,
        "created_at_iso": created_at_iso,
    }
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _compute_digest_payload(
    version: str,
    patch_sha256: str,
    base_commit: str | None,
    verdict: str,
    total_tests: int,
    passed_tests: int,
    introduced_regressions: int,
    sandbox_isolated: bool,
    anti_cheat_passed: bool,
    created_at_iso: str,
    algorithm: str = "HMAC-SHA256",
    signer_identity: str | None = None,
    assertion_baseline_count: int | None = None,
    assertion_patched_count: int | None = None,
) -> bytes:
    """Generate canonical byte string for legacy pipe-delimited certs (v1.0 and v2.0)."""
    canonical_str = (
        f"v={version}|patch={patch_sha256}|commit={base_commit or ''}|"
        f"verdict={verdict}|total={total_tests}|passed={passed_tests}|"
        f"regressions={introduced_regressions}|isolated={sandbox_isolated}|"
        f"anticheat={anti_cheat_passed}|algo={algorithm}|"
        f"signer={signer_identity or ''}|"
        f"base_asserts={assertion_baseline_count or ''}|"
        f"patch_asserts={assertion_patched_count or ''}|"
        f"created={created_at_iso}"
    )
    return canonical_str.encode("utf-8")


def _compute_signature(payload: bytes, secret_key: str) -> str:
    """Compute HMAC-SHA256 signature for the given payload."""
    return hmac.new(secret_key.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def generate_certificate(
    result: ComparativeExecutionResult,
    patch_content: str,
    base_commit: str | None = None,
    secret_key: str | None = None,
    private_key_pem: str | None = None,
    signer_identity: str | None = None,
    created_at: datetime.datetime | None = None,
    key_id: str | None = None,
    runtime_guard_nonce: str | None = None,
    allow_unnonced_profile: bool = True,
) -> ProofCertificate:
    """Generate signed Proof-of-Patch certificate for a comparative execution result."""
    if not private_key_pem and not secret_key and not os.environ.get("PATCHPROOF_HMAC_SECRET"):
        raise ValueError(
            "Signing credentials required: provide private_key_pem, "
            "secret_key, or set PATCHPROOF_HMAC_SECRET"
        )

    now = created_at or datetime.datetime.now(datetime.UTC)
    created_iso = now.isoformat()

    patch_hash = hashlib.sha256(patch_content.encode("utf-8")).hexdigest()
    total_tests = len(result.test_comparisons)
    passed_tests = (
        result.patched_result.test_report.passed_count if result.patched_result.test_report else 0
    )
    anti_cheat_passed = (
        not result.test_tampering_detected
        and result.removed_tests_count == 0
    )

    base_count = getattr(result, "baseline_assertions_count", None)
    patch_count = getattr(result, "patched_assertions_count", None)
    base_is_int = isinstance(base_count, int) and not isinstance(base_count, bool)
    patch_is_int = isinstance(patch_count, int) and not isinstance(patch_count, bool)
    if base_is_int or patch_is_int:
        assert_base = base_count if base_is_int else None
        assert_patch = patch_count if patch_is_int else None
    elif runtime_guard_nonce or allow_unnonced_profile:
        base_prof = extract_runtime_profile(
            result.baseline_result.stdout,
            nonce=runtime_guard_nonce,
        )
        patch_prof = extract_runtime_profile(
            result.patched_result.stdout,
            nonce=runtime_guard_nonce,
        )
        assert_base = base_prof.executed_assertions if base_prof else None
        assert_patch = patch_prof.executed_assertions if patch_prof else None
    else:
        assert_base = None
        assert_patch = None

    pub_pem: str | None = None
    if private_key_pem:
        algorithm = CertificateAlgorithm.ED25519.value
        version = CertificateVersion.V2_1.value

        priv_key = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"),
            password=None,
        )
        if not isinstance(priv_key, ed25519.Ed25519PrivateKey):
            raise ValueError("Provided key is not an Ed25519 private key")

        public_key = priv_key.public_key()
        # Derive key_id from SPKI DER SHA-256 hex digest[:16] if not provided
        if key_id is None:
            der_bytes = public_key.public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            key_id = hashlib.sha256(der_bytes).hexdigest()[:16]

        pub_pem = public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")

        payload = _compute_canonical_json_payload(
            version=version,
            patch_sha256=patch_hash,
            base_commit=base_commit,
            verdict=result.verdict.value,
            total_tests=total_tests,
            passed_tests=passed_tests,
            introduced_regressions=result.introduced_regressions_count,
            sandbox_isolated=True,
            anti_cheat_passed=anti_cheat_passed,
            algorithm=algorithm,
            signer_identity=signer_identity,
            key_id=key_id,
            assertion_baseline_count=assert_base,
            assertion_patched_count=assert_patch,
            created_at_iso=created_iso,
        )
        sig = base64.b64encode(priv_key.sign(payload)).decode("ascii")

    else:
        algorithm = CertificateAlgorithm.HMAC_SHA256.value
        version = CertificateVersion.V1_1.value
        secret = secret_key or os.environ.get("PATCHPROOF_HMAC_SECRET")

        if not secret:
            raise ValueError(
                "secret_key or PATCHPROOF_HMAC_SECRET must be set for HMAC-SHA256 signing"
            )

        payload = _compute_canonical_json_payload(
            version=version,
            patch_sha256=patch_hash,
            base_commit=base_commit,
            verdict=result.verdict.value,
            total_tests=total_tests,
            passed_tests=passed_tests,
            introduced_regressions=result.introduced_regressions_count,
            sandbox_isolated=True,
            anti_cheat_passed=anti_cheat_passed,
            algorithm=algorithm,
            signer_identity=signer_identity,
            key_id=key_id,
            assertion_baseline_count=assert_base,
            assertion_patched_count=assert_patch,
            created_at_iso=created_iso,
        )
        sig = _compute_signature(payload, secret)

    return ProofCertificate(
        version=version,
        patch_sha256=patch_hash,
        base_commit=base_commit,
        verdict=result.verdict.value,
        total_tests=total_tests,
        passed_tests=passed_tests,
        introduced_regressions=result.introduced_regressions_count,
        sandbox_isolated=True,
        anti_cheat_passed=anti_cheat_passed,
        created_at_iso=created_iso,
        signature=sig,
        algorithm=algorithm,
        public_key_pem=pub_pem,
        signer_identity=signer_identity,
        assertion_baseline_count=assert_base,
        assertion_patched_count=assert_patch,
        key_id=key_id,
    )


def verify_certificate(
    cert: ProofCertificate,
    secret_key: str | None = None,
    public_key_pem: str | None = None,
    *,
    allow_embedded_key: bool = False,
) -> bool:
    """Verify that the certificate signature matches its payload and was not tampered with.

    Uses canonical JSON payload for versions 1.1 and 2.1, and legacy
    pipe-delimited payload for versions 1.0 and 2.0.

    Algorithm must match version family:
      - "Ed25519" is only valid with ("2.0", "2.1")
      - "HMAC-SHA256" is only valid with ("1.0", "1.1")
    Any mismatched version/algorithm pair -> return False immediately.
    """
    if cert.algorithm not in _VALID_ALGORITHMS:
        return False

    # Algorithm must match version family
    if cert.algorithm == CertificateAlgorithm.ED25519 and cert.version not in _ED25519_VERSIONS:
        return False
    if cert.algorithm == CertificateAlgorithm.HMAC_SHA256 and cert.version not in _HMAC_VERSIONS:
        return False

    if cert.version in _CANONICAL_JSON_VERSIONS:
        payload = _compute_canonical_json_payload(
            version=cert.version,
            patch_sha256=cert.patch_sha256,
            base_commit=cert.base_commit,
            verdict=cert.verdict,
            total_tests=cert.total_tests,
            passed_tests=cert.passed_tests,
            introduced_regressions=cert.introduced_regressions,
            sandbox_isolated=cert.sandbox_isolated,
            anti_cheat_passed=cert.anti_cheat_passed,
            algorithm=cert.algorithm,
            signer_identity=cert.signer_identity,
            key_id=cert.key_id,
            assertion_baseline_count=cert.assertion_baseline_count,
            assertion_patched_count=cert.assertion_patched_count,
            created_at_iso=cert.created_at_iso,
        )
    elif cert.version in _LEGACY_VERSIONS:
        # Legacy versions 1.0 and 2.0 use pipe-delimited payload
        payload = _compute_digest_payload(
            version=cert.version,
            patch_sha256=cert.patch_sha256,
            base_commit=cert.base_commit,
            verdict=cert.verdict,
            total_tests=cert.total_tests,
            passed_tests=cert.passed_tests,
            introduced_regressions=cert.introduced_regressions,
            sandbox_isolated=cert.sandbox_isolated,
            anti_cheat_passed=cert.anti_cheat_passed,
            created_at_iso=cert.created_at_iso,
            algorithm=cert.algorithm,
            signer_identity=cert.signer_identity,
            assertion_baseline_count=cert.assertion_baseline_count,
            assertion_patched_count=cert.assertion_patched_count,
        )
    else:
        return False

    if cert.algorithm == CertificateAlgorithm.ED25519:
        target_pub = (
            public_key_pem
            if public_key_pem is not None
            else (cert.public_key_pem if allow_embedded_key else None)
        )
        if not target_pub:
            return False
        return verify_payload_ed25519(payload, cert.signature, target_pub)

    # HMAC-SHA256 path
    # Prevent algorithm-confusion downgrade when an asymmetric public key was requested.
    if public_key_pem is not None:
        return False

    if not secret_key:
        return False
    expected_sig = _compute_signature(payload, secret_key)
    return hmac.compare_digest(cert.signature, expected_sig)


def export_certificate(cert: ProofCertificate, output_path: pathlib.Path) -> None:
    """Write ProofCertificate to disk in pretty-printed JSON format."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(cert.to_dict(), indent=2) + "\n", encoding="utf-8")


def explain_certificate(cert_data: dict[str, Any]) -> str:
    """Render a plain-English explanation of a Proof-of-Patch certificate."""
    verdict = str(cert_data.get("verdict", "unknown"))
    verdict_desc = {
        "accepted": "ACCEPTED — patch passed verification without regressions or tampering.",
        "rejected": "REJECTED — patch introduced regressions or failed setup.",
        "suspicious": "SUSPICIOUS — test tampering or unresolved pre-existing failures detected.",
        "inconclusive": "INCONCLUSIVE — insufficient test signal to verify patch safety.",
        "infrastructure_failure": (
            "INFRASTRUCTURE FAILURE — sandbox execution timed out or errored."
        ),
    }.get(verdict.lower(), f"{verdict.upper()} — unrecognized verdict.")

    total_tests = cert_data.get("total_tests", 0)
    passed_tests = cert_data.get("passed_tests", 0)
    regressions = cert_data.get("introduced_regressions", 0)
    isolated = bool(cert_data.get("sandbox_isolated", False))
    anti_cheat = bool(cert_data.get("anti_cheat_passed", True))
    algo = str(cert_data.get("algorithm", "HMAC-SHA256"))
    signer = cert_data.get("signer_identity") or "unsigned/default"
    sig = str(cert_data.get("signature", ""))
    sig_preview = f"{sig[:16]}..." if len(sig) > 16 else sig
    sandbox_label = "Isolated (--network none, UID 10001)" if isolated else "Not isolated"
    anticheat_label = (
        "Passed (no test tampering)" if anti_cheat else "FAILED (tampering detected)"
    )

    lines = [
        "=== Proof-of-Patch Certificate Explanation ===",
        f"Verdict:         {verdict_desc}",
        f"Schema Version:  {cert_data.get('version', 'unknown')}",
        f"Created At:      {cert_data.get('created_at_iso', 'unknown')}",
        f"Base Commit:     {cert_data.get('base_commit') or 'none'}",
        f"Patch SHA-256:   {cert_data.get('patch_sha256', 'unknown')}",
        (
            f"Tests:           {passed_tests}/{total_tests} passed "
            f"({regressions} introduced regressions)"
        ),
        f"Sandbox:         {sandbox_label}",
        f"Anti-Cheat:      {anticheat_label}",
    ]

    base_asserts = cert_data.get("assertion_baseline_count")
    patch_asserts = cert_data.get("assertion_patched_count")
    if base_asserts is not None or patch_asserts is not None:
        lines.append(
            f"Assertions:      baseline={base_asserts}, patched={patch_asserts} "
            "(best-effort advisory telemetry)"
        )

    # Display key_id when present
    key_id = cert_data.get("key_id")
    if key_id:
        lines.append(f"Key ID:          {key_id}")

    lines.extend([
        f"Attestation:     {algo} (signer: {signer})",
        f"Signature:       {sig_preview}",
    ])
    return "\n".join(lines)
