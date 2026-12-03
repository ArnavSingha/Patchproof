"""Property-based tests using Hypothesis for parser, dependency validation, and Ed25519."""

from __future__ import annotations

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from hypothesis import given, settings
from hypothesis import strategies as st

from patchproof.core.normalizer import parse_patch
from patchproof.exceptions import InvalidPatchFormatError, SandboxSecurityError
from patchproof.reporting.asymmetric import sign_payload_ed25519, verify_payload_ed25519
from patchproof.sandbox.deps import validate_pep508_requirement

_PRIV_KEY = ed25519.Ed25519PrivateKey.generate()
_PRIV_PEM = _PRIV_KEY.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
).decode("utf-8")
_PUB_PEM = _PRIV_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
).decode("utf-8")


@given(raw_text=st.text(max_size=500))
@settings(max_examples=100)
def test_parse_patch_never_crashes_on_arbitrary_text(raw_text: str) -> None:
    """parse_patch must either return a CanonicalPatch or raise InvalidPatchFormatError."""
    try:
        patch = parse_patch(raw_text)
        assert patch.file_deltas is not None
    except InvalidPatchFormatError:
        pass


@given(raw_spec=st.text(max_size=200))
@settings(max_examples=100)
def test_validate_pep508_requirement_never_crashes(raw_spec: str) -> None:
    """validate_pep508_requirement must only return a clean string or raise SandboxSecurityError."""
    try:
        cleaned = validate_pep508_requirement(raw_spec)
        assert isinstance(cleaned, str)
        assert cleaned == cleaned.strip()
        assert not cleaned.startswith("-")
    except SandboxSecurityError:
        pass


@given(payload=st.binary(min_size=1, max_size=512))
@settings(max_examples=50)
def test_ed25519_sign_verify_roundtrip_and_tamper_detection(payload: bytes) -> None:
    """Valid Ed25519 signatures verify, and any 1-byte payload mutation is rejected."""
    sig = sign_payload_ed25519(payload, _PRIV_PEM)
    assert verify_payload_ed25519(payload, sig, _PUB_PEM) is True

    tampered = bytes([payload[0] ^ 0xFF]) + payload[1:]
    assert verify_payload_ed25519(tampered, sig, _PUB_PEM) is False
