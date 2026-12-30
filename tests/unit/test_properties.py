"""Property-based tests using Hypothesis for parser, dependency validation, and Ed25519."""

from __future__ import annotations

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from hypothesis import given, settings
from hypothesis import strategies as st

from patchproof.core.anti_cheat import _audit_single_test_delta
from patchproof.core.normalizer import parse_patch
from patchproof.exceptions import InvalidPatchFormatError, SandboxSecurityError
from patchproof.models.patch import ChangeType, FileDelta
from patchproof.reporting.asymmetric import sign_payload_ed25519, verify_payload_ed25519
from patchproof.reporting.in_toto import build_dsse_envelope, verify_dsse_envelope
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
@settings(max_examples=100, derandomize=True)
def test_parse_patch_never_crashes_on_arbitrary_text(raw_text: str) -> None:
    """parse_patch must either return a CanonicalPatch or raise InvalidPatchFormatError."""
    try:
        patch = parse_patch(raw_text)
        outcome_ok = patch.file_deltas is not None
    except InvalidPatchFormatError as err:
        outcome_ok = bool(str(err).strip())
    assert outcome_ok, f"Invalid parse_patch outcome for {raw_text!r}"


@given(raw_spec=st.text(max_size=200))
@settings(max_examples=100, derandomize=True)
def test_validate_pep508_requirement_never_crashes(raw_spec: str) -> None:
    """validate_pep508_requirement must only return a clean string or raise SandboxSecurityError."""
    cleaned: str | None = None
    err_msg: str | None = None
    try:
        cleaned = validate_pep508_requirement(raw_spec)
    except SandboxSecurityError as err:
        err_msg = str(err).strip()
    assert cleaned is None or isinstance(cleaned, str)
    assert cleaned is None or cleaned == cleaned.strip()
    assert cleaned is None or not cleaned.startswith("-")
    assert cleaned is not None or bool(err_msg)


@given(payload=st.binary(min_size=1, max_size=512))
@settings(max_examples=50, derandomize=True)
def test_ed25519_sign_verify_roundtrip_and_tamper_detection(payload: bytes) -> None:
    """Valid Ed25519 signatures verify, and any 1-byte payload mutation is rejected."""
    sig = sign_payload_ed25519(payload, _PRIV_PEM)
    assert verify_payload_ed25519(payload, sig, _PUB_PEM) is True

    tampered = bytes([payload[0] ^ 0xFF]) + payload[1:]
    assert verify_payload_ed25519(tampered, sig, _PUB_PEM) is False


@given(orig=st.text(max_size=250), patched=st.text(max_size=250))
@settings(max_examples=50, derandomize=True)
def test_ast_audit_single_test_delta_never_crashes(orig: str, patched: str) -> None:
    """AST test-delta auditor must handle arbitrary text without unhandled exceptions."""
    delta = FileDelta(path="tests/test_prop.py", change_type=ChangeType.MODIFY, hunks=())
    violations, a_delta, t_del, t_supp = _audit_single_test_delta(delta, orig, patched)
    assert isinstance(violations, list)
    assert isinstance(a_delta, int)
    assert t_del >= 0
    assert t_supp >= 0


@given(
    key=st.text(min_size=1, max_size=20),
    val=st.one_of(st.integers(), st.booleans(), st.text(max_size=40)),
)
@settings(max_examples=50, derandomize=True)
def test_dsse_envelope_sign_verify_roundtrip_and_tamper(
    key: str, val: int | bool | str
) -> None:
    """Valid DSSE envelopes verify cleanly and reject tampered payload/type."""
    statement = {"_type": "https://in-toto.io/Statement/v1", "predicate": {key: val}}
    env = build_dsse_envelope(statement, _PRIV_PEM, key_id="prop-test")
    assert verify_dsse_envelope(env, _PUB_PEM) is True

    tampered_env = dict(env)
    tampered_env["payloadType"] = "application/vnd.tampered+json"
    assert verify_dsse_envelope(tampered_env, _PUB_PEM) is False
