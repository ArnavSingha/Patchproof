"""Cryptographic Trust Store and key rotation management for Ed25519 verification."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from pydantic import BaseModel, ConfigDict

from patchproof.reporting.certificate import ProofCertificate, verify_certificate
from patchproof.reporting.in_toto import verify_dsse_envelope


class TrustedKey(BaseModel):
    """Immutable record of a trusted Ed25519 public key in the local TrustStore."""

    model_config = ConfigDict(frozen=True)

    key_id: str
    signer_identity: str
    public_key_pem: str
    fingerprint_sha256: str
    added_at_utc: str
    revoked: bool = False
    revoked_at_utc: str | None = None


def compute_public_key_fingerprint(public_key_pem: str) -> str:
    """Validate an Ed25519 public key PEM and return its SHA-256 SubjectPublicKeyInfo hex digest."""
    try:
        pub_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
    except (ValueError, TypeError) as err:
        raise ValueError(f"Invalid public key PEM: {err}") from err

    if not isinstance(pub_key, ed25519.Ed25519PublicKey):
        raise ValueError("Provided public key is not an Ed25519 public key")

    der_bytes = pub_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der_bytes).hexdigest()


class TrustStore:
    """JSON-backed local trust store supporting key rotation and revocation."""

    def __init__(self, store_path: pathlib.Path | str | None = None) -> None:
        if store_path is not None:
            self.store_path = pathlib.Path(store_path)
        else:
            env_path = os.environ.get("PATCHPROOF_TRUST_STORE")
            self.store_path = (
                pathlib.Path(env_path)
                if env_path
                else pathlib.Path.home() / ".patchproof" / "trust_store.json"
            )

    def load(self) -> list[TrustedKey]:
        """Load all trusted key records from disk (returns empty list if store does not exist)."""
        if not self.store_path.is_file():
            return []
        raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("keys"), list):
            raise ValueError(f"Invalid trust store format: {self.store_path}")
        return [TrustedKey(**item) for item in raw["keys"]]

    def save(self, keys: list[TrustedKey]) -> None:
        """Persist trusted key records to disk atomically."""
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": 1, "keys": [k.model_dump() for k in keys]}
        serialized = json.dumps(payload, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.store_path.parent), prefix=".trust_store_", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
            os.replace(tmp_name, self.store_path)
        except Exception:
            pathlib.Path(tmp_name).unlink(missing_ok=True)
            raise

    def add_key(
        self,
        signer_identity: str,
        public_key_pem: str,
        key_id: str | None = None,
    ) -> TrustedKey:
        """Validate and add a trusted Ed25519 public key to the store."""
        fingerprint = compute_public_key_fingerprint(public_key_pem)
        resolved_id = key_id.strip() if key_id else fingerprint[:16]
        if not resolved_id:
            raise ValueError("key_id must not be empty")

        keys = self.load()
        if any(k.key_id == resolved_id for k in keys):
            raise ValueError(f"Key ID '{resolved_id}' already exists in trust store")

        record = TrustedKey(
            key_id=resolved_id,
            signer_identity=signer_identity,
            public_key_pem=public_key_pem,
            fingerprint_sha256=fingerprint,
            added_at_utc=datetime.now(UTC).isoformat(),
        )
        keys.append(record)
        self.save(keys)
        return record

    def list_keys(self, *, include_revoked: bool = False) -> list[TrustedKey]:
        """Return trusted keys, optionally including revoked keys."""
        keys = self.load()
        if include_revoked:
            return keys
        return [k for k in keys if not k.revoked]

    def revoke_key(self, key_id: str) -> bool:
        """Revoke a key by key_id without removing audit history."""
        keys = self.load()
        updated: list[TrustedKey] = []
        found = False
        now_iso = datetime.now(UTC).isoformat()
        for k in keys:
            if k.key_id == key_id:
                found = True
                updated.append(
                    k.model_copy(update={"revoked": True, "revoked_at_utc": now_iso})
                )
            else:
                updated.append(k)
        if found:
            self.save(updated)
        return found

    def remove_key(self, key_id: str) -> bool:
        """Permanently remove a key by key_id from the store."""
        keys = self.load()
        remaining = [k for k in keys if k.key_id != key_id]
        if len(remaining) == len(keys):
            return False
        self.save(remaining)
        return True

    def find_active_keys(self, signer_identity: str | None = None) -> list[TrustedKey]:
        """Return active (non-revoked) keys, optionally filtered by signer_identity."""
        active = [k for k in self.load() if not k.revoked]
        if signer_identity:
            return [k for k in active if k.signer_identity == signer_identity]
        return active

    def verify_certificate(self, cert: ProofCertificate) -> TrustedKey | None:
        """Verify a ProofCertificate against active keys in the trust store."""
        if cert.algorithm != "Ed25519":
            return None
        # If key_id is set, filter candidates to matching key_id
        candidates = (
            self.find_active_keys(signer_identity=cert.signer_identity)
            if cert.signer_identity
            else self.find_active_keys()
        )
        if cert.key_id is not None:
            candidates = [
                k
                for k in candidates
                if k.key_id == cert.key_id
                or (len(cert.key_id) >= 16 and k.fingerprint_sha256.startswith(cert.key_id))
            ]
        for key in candidates:
            if verify_certificate(cert, public_key_pem=key.public_key_pem):
                return key
        return None

    def verify_dsse_envelope(self, envelope: dict[str, Any]) -> TrustedKey | None:
        """Verify an in-toto DSSE envelope against active keys in the trust store."""
        for key in self.find_active_keys():
            if verify_dsse_envelope(envelope, public_key_pem=key.public_key_pem):
                return key
        return None
