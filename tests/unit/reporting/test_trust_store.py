"""Unit and CLI tests for Cryptographic TrustStore and key rotation."""

from __future__ import annotations

import json
import pathlib

import pytest

from patchproof.cli import ExitCode, main
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ExecutionResult,
    PatchVerdict,
)
from patchproof.reporting.asymmetric import generate_ed25519_keypair
from patchproof.reporting.certificate import (
    export_certificate,
    generate_certificate,
    verify_certificate,
)
from patchproof.reporting.in_toto import build_dsse_envelope, build_in_toto_statement
from patchproof.reporting.trust_store import TrustStore, compute_public_key_fingerprint


def _dummy_comp_result() -> ComparativeExecutionResult:
    exec_res = ExecutionResult(exit_code=0, duration_seconds=0.1)
    return ComparativeExecutionResult(
        baseline_result=exec_res,
        patched_result=exec_res,
        verdict=PatchVerdict.ACCEPTED,
        summary="Clean",
    )


def test_trust_store_add_list_remove_and_invalid_pem(tmp_path: pathlib.Path) -> None:
    """TrustStore validates Ed25519 PEMs, adds, lists, and removes keys."""
    store = TrustStore(tmp_path / "trust.json")
    _, pub1 = generate_ed25519_keypair()

    fp = compute_public_key_fingerprint(pub1)
    assert len(fp) == 64

    rec = store.add_key(signer_identity="ci@patchproof.dev", public_key_pem=pub1)
    assert rec.key_id == fp[:16]
    assert len(store.list_keys()) == 1

    with pytest.raises(ValueError, match="already exists"):
        store.add_key(signer_identity="ci@patchproof.dev", public_key_pem=pub1)

    with pytest.raises(ValueError, match="Invalid public key PEM"):
        store.add_key(signer_identity="ci@patchproof.dev", public_key_pem="not-a-pem")

    assert store.remove_key(rec.key_id) is True
    assert store.remove_key(rec.key_id) is False
    assert store.list_keys() == []


def test_trust_store_key_rotation_and_revocation_for_certs(tmp_path: pathlib.Path) -> None:
    """Two active keys support seamless rotation; revoking old key immediately rejects old certs."""
    store = TrustStore(tmp_path / "trust.json")
    priv_v1, pub_v1 = generate_ed25519_keypair()
    priv_v2, pub_v2 = generate_ed25519_keypair()

    store.add_key("ci@patchproof.dev", pub_v1, key_id="ci-v1")
    store.add_key("ci@patchproof.dev", pub_v2, key_id="ci-v2")

    res = _dummy_comp_result()
    cert_v1 = generate_certificate(
        res, patch_content="diff-1", private_key_pem=priv_v1, signer_identity="ci@patchproof.dev"
    )
    cert_v2 = generate_certificate(
        res, patch_content="diff-2", private_key_pem=priv_v2, signer_identity="ci@patchproof.dev"
    )

    matched_v1 = store.verify_certificate(cert_v1)
    assert matched_v1 is not None
    assert matched_v1.key_id == "ci-v1"
    assert store.verify_certificate(cert_v2) is not None

    # Revoke v1 after rotation completes
    assert store.revoke_key("ci-v1") is True
    assert store.verify_certificate(cert_v1) is None
    matched_v2 = store.verify_certificate(cert_v2)
    assert matched_v2 is not None
    assert matched_v2.key_id == "ci-v2"


def test_trust_store_verifies_and_revokes_dsse_envelopes(tmp_path: pathlib.Path) -> None:
    """TrustStore verifies in-toto DSSE envelopes and rejects revoked signers."""
    store = TrustStore(tmp_path / "trust.json")
    priv_pem, pub_pem = generate_ed25519_keypair()
    store.add_key("ci@patchproof.dev", pub_pem, key_id="ci-dsse-1")

    comp_res = _dummy_comp_result()
    cert = generate_certificate(
        comp_res,
        patch_content="diff",
        private_key_pem=priv_pem,
        signer_identity="ci@patchproof.dev",
    )
    stmt = build_in_toto_statement(cert, comp_res, patch_content="diff")
    env = build_dsse_envelope(stmt, priv_pem, key_id="ci-dsse-1")

    matched = store.verify_dsse_envelope(env)
    assert matched is not None
    assert matched.key_id == "ci-dsse-1"

    store.revoke_key("ci-dsse-1")
    assert store.verify_dsse_envelope(env) is None


def test_cli_trust_store_workflow(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI trust add/list/revoke/remove and verify-cert/verify-attestation --trust-store."""
    store_file = tmp_path / "store.json"
    priv_pem, pub_pem = generate_ed25519_keypair()
    pub_file = tmp_path / "ci.pub"
    pub_file.write_text(pub_pem, encoding="utf-8")

    assert main(
        [
            "trust",
            "add",
            str(pub_file),
            "--identity",
            "ci@patchproof.dev",
            "--key-id",
            "k1",
            "--store",
            str(store_file),
        ]
    ) == ExitCode.ACCEPTED

    capsys.readouterr()
    assert main(["trust", "list", "--json", "--store", str(store_file)]) == ExitCode.ACCEPTED
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert listed[0]["key_id"] == "k1"

    comp_res = _dummy_comp_result()
    cert = generate_certificate(
        comp_res,
        patch_content="diff",
        private_key_pem=priv_pem,
        signer_identity="ci@patchproof.dev",
    )
    cert_file = tmp_path / "cert.json"
    export_certificate(cert, cert_file)

    attest_file = tmp_path / "attest.json"
    env = build_dsse_envelope(
        build_in_toto_statement(cert, comp_res, patch_content="diff"),
        priv_pem,
        key_id="k1",
    )
    attest_file.write_text(json.dumps(env), encoding="utf-8")

    assert (
        main(["verify-cert", str(cert_file), "--trust-store", str(store_file)])
        == ExitCode.ACCEPTED
    )
    assert (
        main(["verify-attestation", str(attest_file), "--trust-store", str(store_file)])
        == ExitCode.ACCEPTED
    )

    assert main(["trust", "revoke", "k1", "--store", str(store_file)]) == ExitCode.ACCEPTED
    assert (
        main(["verify-cert", str(cert_file), "--trust-store", str(store_file)])
        == ExitCode.REJECTED
    )
    assert (
        main(["verify-attestation", str(attest_file), "--trust-store", str(store_file)])
        == ExitCode.REJECTED
    )
    assert main(["trust", "remove", "k1", "--store", str(store_file)]) == ExitCode.ACCEPTED
    assert TrustStore(store_file).list_keys() == []


def test_algorithm_confusion_hmac_rejected_with_trust_store_and_public_key(
    tmp_path: pathlib.Path,
) -> None:
    """HMAC-signed certs must never pass Ed25519 public-key or TrustStore verification."""
    store_file = tmp_path / "store.json"
    store = TrustStore(store_file)
    _, pub_pem = generate_ed25519_keypair()
    store.add_key("ci@patchproof.dev", pub_pem, key_id="k1")

    res = _dummy_comp_result()
    hmac_cert = generate_certificate(
        res,
        patch_content="forged",
        secret_key="hmac-test-secret",
        signer_identity="ci@patchproof.dev",
    )
    assert hmac_cert.algorithm == "HMAC-SHA256"

    assert verify_certificate(hmac_cert, public_key_pem=pub_pem) is False
    assert store.verify_certificate(hmac_cert) is None

    cert_file = tmp_path / "hmac_cert.json"
    export_certificate(hmac_cert, cert_file)
    assert (
        main(["verify-cert", str(cert_file), "--trust-store", str(store_file)])
        == ExitCode.REJECTED
    )


def test_cli_trust_store_error_handling_and_keygen_traversal(tmp_path: pathlib.Path) -> None:
    """Corrupt stores, unknown key IDs, and path-traversal keygen names return CLI_ERROR."""
    bad_store = tmp_path / "corrupt.json"
    bad_store.write_text("{not valid json", encoding="utf-8")

    assert main(["trust", "list", "--store", str(bad_store)]) == ExitCode.CLI_ERROR
    assert main(["trust", "revoke", "missing", "--store", str(bad_store)]) == ExitCode.CLI_ERROR
    assert main(["trust", "remove", "missing", "--store", str(bad_store)]) == ExitCode.CLI_ERROR

    empty_store = tmp_path / "empty.json"
    assert main(["trust", "revoke", "nope", "--store", str(empty_store)]) == ExitCode.CLI_ERROR
    assert main(["trust", "remove", "nope", "--store", str(empty_store)]) == ExitCode.CLI_ERROR

    assert (
        main(["keygen", "--out-dir", str(tmp_path), "--name", "../evil"])
        == ExitCode.CLI_ERROR
    )
