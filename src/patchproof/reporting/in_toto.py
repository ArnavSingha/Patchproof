"""in-toto v1.0 Attestation and SLSA Provenance generation for PatchProof.

Implements Dead Simple Signing Envelope (DSSE) and in-toto Statement v1
cryptographic attestations for enterprise software supply chain integrity.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
from typing import Any

from patchproof import __version__
from patchproof.models.sandbox import ComparativeExecutionResult
from patchproof.reporting.asymmetric import sign_payload_ed25519, verify_payload_ed25519
from patchproof.reporting.certificate import ProofCertificate


def PAE(payload_type: str, payload_bytes: bytes) -> bytes:
    """Compute Pre-Authentication Encoding (PAE) for DSSE v1 spec.

    Formula:
        PAE(type, body) = "DSSEv1" + " " + len(type) + " " + type + " " + len(body) + " " + body
    """
    type_bytes = payload_type.encode("utf-8")
    return (
        b"DSSEv1 "
        + str(len(type_bytes)).encode("ascii")
        + b" "
        + type_bytes
        + b" "
        + str(len(payload_bytes)).encode("ascii")
        + b" "
        + payload_bytes
    )


def build_slsa_provenance_predicate(
    cert: ProofCertificate,
    result: ComparativeExecutionResult,
    builder_id: str = "https://patchproof.dev/engine/docker-sandbox",
    dependencies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Generate SLSA Provenance v1.0 predicate dictionary."""
    resolved_deps = [
        {"uri": f"pkg:pypi/{pkg}@{ver}" if ver != "*" else f"pkg:pypi/{pkg}"}
        for pkg, ver in sorted((dependencies or {}).items())
    ]
    duration = max(result.patched_result.duration_seconds, 0.001)
    finish_time = datetime.datetime.fromisoformat(cert.created_at_iso)
    start_time = finish_time - datetime.timedelta(seconds=duration)

    return {
        "buildDefinition": {
            "buildType": f"https://patchproof.dev/verifier/v{__version__}",
            "externalParameters": {
                "base_commit": cert.base_commit,
                "patch_sha256": cert.patch_sha256,
                "signer_identity": cert.signer_identity or "unspecified",
                "signer_identity_is_placeholder": not bool(cert.signer_identity),
            },
            "internalParameters": {
                "sandbox_isolated": cert.sandbox_isolated,
                "anti_cheat_passed": cert.anti_cheat_passed,
                "algorithm": cert.algorithm,
            },
            "resolvedDependencies": resolved_deps,
        },
        "runDetails": {
            "builder": {
                "id": builder_id,
                "version": {"patchproof": __version__},
            },
            "metadata": {
                "invocationId": f"patchproof-{cert.patch_sha256[:16]}",
                "startedOn": start_time.isoformat(),
                "finishedOn": finish_time.isoformat(),
            },
            "byproducts": [
                {
                    "name": "verification_verdict",
                    "verdict": cert.verdict,
                    "total_tests": cert.total_tests,
                    "passed_tests": cert.passed_tests,
                    "regressions": cert.introduced_regressions,
                    "assertion_baseline_count": cert.assertion_baseline_count,
                    "assertion_patched_count": cert.assertion_patched_count,
                }
            ],
        },
    }


def build_in_toto_statement(
    cert: ProofCertificate,
    result: ComparativeExecutionResult,
    patch_content: str,
    builder_id: str = "https://patchproof.dev/engine/docker-sandbox",
    predicate_type: str = "https://slsa.dev/provenance/v1",
    dependencies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build in-toto v1.0 Statement structure."""
    patch_digest = hashlib.sha256(patch_content.encode("utf-8")).hexdigest()
    predicate = build_slsa_provenance_predicate(
        cert, result, builder_id=builder_id, dependencies=dependencies
    )

    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [
            {
                "name": "patch.diff",
                "digest": {
                    "sha256": patch_digest,
                },
            }
        ],
        "predicateType": predicate_type,
        "predicate": predicate,
    }


def build_dsse_envelope(
    statement: dict[str, Any],
    private_key_pem: str,
    key_id: str | None = None,
    payload_type: str = "application/vnd.in-toto+json",
) -> dict[str, Any]:
    """Create and sign a Dead Simple Signing Envelope (DSSE) for an in-toto statement."""
    statement_bytes = json.dumps(statement, separators=(",", ":"), sort_keys=True).encode("utf-8")
    pae_bytes = PAE(payload_type, statement_bytes)
    sig_b64 = sign_payload_ed25519(pae_bytes, private_key_pem)

    envelope = {
        "payloadType": payload_type,
        "payload": base64.b64encode(statement_bytes).decode("ascii"),
        "signatures": [
            {
                "keyid": key_id or "default",
                "sig": sig_b64,
            }
        ],
    }
    return envelope


def verify_dsse_envelope(
    envelope: dict[str, Any],
    public_key_pem: str,
) -> bool:
    """Verify DSSE envelope signature against Ed25519 public key."""
    try:
        payload_type = envelope.get("payloadType", "")
        payload_b64 = envelope.get("payload", "")
        signatures = envelope.get("signatures", [])
        if not payload_type or not payload_b64 or not signatures:
            return False

        payload_bytes = base64.b64decode(payload_b64.encode("ascii"))
        pae_bytes = PAE(payload_type, payload_bytes)
        sig_b64 = signatures[0].get("sig", "")
        if not isinstance(sig_b64, str) or not sig_b64:
            return False
        return verify_payload_ed25519(pae_bytes, sig_b64, public_key_pem)
    except Exception:
        return False
