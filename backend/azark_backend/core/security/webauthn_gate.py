"""Single-use step-up challenges and WebAuthn/TOTP assertion verification."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature


CHALLENGE_TTL_SECONDS = 60
ALLOWED_STEP_UP_METHODS = ("webauthn", "totp_typed")


@dataclass(frozen=True)
class StepUpChallenge:
    challenge_id: str
    challenge: str
    request_id: str
    action_fingerprint: str
    created_at: float
    expires_at: float


class StepUpChallengeStore:
    """Thread-safe in-memory store; every consume attempt removes the challenge."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._challenges: dict[str, StepUpChallenge] = {}

    def create(self, request_id: str, action_fingerprint: str) -> StepUpChallenge:
        now = self._clock()
        challenge = StepUpChallenge(
            challenge_id=base64.urlsafe_b64encode(secrets.token_bytes(24)).decode("ascii").rstrip("="),
            challenge=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("="),
            request_id=str(request_id),
            action_fingerprint=action_fingerprint,
            created_at=now,
            expires_at=now + CHALLENGE_TTL_SECONDS,
        )
        with self._lock:
            self._challenges = {
                key: value for key, value in self._challenges.items()
                if now < value.expires_at
            }
            self._challenges[challenge.challenge_id] = challenge
        return challenge

    def consume(self, challenge_id: str) -> StepUpChallenge | None:
        with self._lock:
            challenge = self._challenges.pop(str(challenge_id), None)
        if challenge is None or self._clock() >= challenge.expires_at:
            return None
        return challenge


def _decode_base64url(value: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Expected base64url text.")
    encoded = value.encode("ascii")
    return base64.b64decode(
        encoded + b"=" * (-len(encoded) % 4),
        altchars=b"-_",
        validate=True,
    )


def _read_cbor_length(data: bytes, offset: int, additional: int) -> tuple[int, int]:
    if additional < 24:
        return additional, offset
    lengths = {24: 1, 25: 2, 26: 4, 27: 8}
    size = lengths.get(additional)
    if size is None or offset + size > len(data):
        raise ValueError("Invalid CBOR length.")
    return int.from_bytes(data[offset:offset + size], "big"), offset + size


def _decode_cbor_item(data: bytes, offset: int = 0) -> tuple[Any, int]:
    if offset >= len(data):
        raise ValueError("Incomplete CBOR value.")
    initial = data[offset]
    major, additional = initial >> 5, initial & 31
    length, cursor = _read_cbor_length(data, offset + 1, additional)
    if major == 0:
        return length, cursor
    if major == 1:
        return -1 - length, cursor
    if major == 2:
        end = cursor + length
        if end > len(data):
            raise ValueError("Incomplete CBOR byte string.")
        return data[cursor:end], end
    if major == 5:
        result = {}
        for _ in range(length):
            key, cursor = _decode_cbor_item(data, cursor)
            value, cursor = _decode_cbor_item(data, cursor)
            result[key] = value
        return result, cursor
    raise ValueError("Unsupported COSE CBOR value.")


def load_webauthn_public_key(public_key: str | bytes):
    """Load PEM, COSE P-256, or raw P-256/Ed25519 public key material."""
    key_bytes = public_key.encode("utf-8") if isinstance(public_key, str) else public_key
    if not isinstance(key_bytes, bytes):
        raise ValueError("Public key must be PEM or bytes.")
    if key_bytes.startswith(b"-----BEGIN"):
        key = serialization.load_pem_public_key(key_bytes)
    elif len(key_bytes) == 65 and key_bytes[0] == 4:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), key_bytes)
    elif len(key_bytes) == 32:
        key = ed25519.Ed25519PublicKey.from_public_bytes(key_bytes)
    else:
        cose, consumed = _decode_cbor_item(key_bytes)
        if consumed != len(key_bytes) or not isinstance(cose, dict):
            raise ValueError("Unsupported public key encoding.")
        if cose.get(1) == 1 and cose.get(-1) == 6:
            public_bytes = cose.get(-2)
            if not isinstance(public_bytes, bytes) or len(public_bytes) != 32:
                raise ValueError("Invalid COSE Ed25519 public key.")
            key = ed25519.Ed25519PublicKey.from_public_bytes(public_bytes)
        elif cose.get(1) == 2 and cose.get(-1) == 1:
            x, y = cose.get(-2), cose.get(-3)
            if not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32:
                raise ValueError("Invalid COSE P-256 coordinates.")
            key = ec.EllipticCurvePublicNumbers(
                int.from_bytes(x, "big"),
                int.from_bytes(y, "big"),
                ec.SECP256R1(),
            ).public_key()
        else:
            raise ValueError("Only COSE P-256 and Ed25519 public keys are supported.")

    if isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1):
        return key
    if isinstance(key, ed25519.Ed25519PublicKey):
        return key
    raise ValueError("Only ECDSA P-256 and Ed25519 keys are supported.")


def verify_webauthn_assertion(
    *,
    expected_challenge: str,
    expected_action_fingerprint: str,
    submitted_action_fingerprint: str,
    client_data_json: str,
    authenticator_data: str,
    signature: str,
    public_key: str | bytes,
) -> bool:
    """Verify a WebAuthn get assertion bound to a single action challenge."""
    if not hmac.compare_digest(
        str(submitted_action_fingerprint),
        str(expected_action_fingerprint),
    ):
        return False
    try:
        client_bytes = _decode_base64url(client_data_json)
        authenticator_bytes = _decode_base64url(authenticator_data)
        signature_bytes = _decode_base64url(signature)
        client_data = json.loads(client_bytes.decode("utf-8"))
        if not isinstance(client_data, dict):
            return False
        if client_data.get("type") != "webauthn.get":
            return False
        if not isinstance(client_data.get("challenge"), str) or not hmac.compare_digest(
            client_data["challenge"], expected_challenge
        ):
            return False
        if len(authenticator_bytes) < 37 or not authenticator_bytes[32] & 0x01:
            return False
        signed_data = authenticator_bytes + hashlib.sha256(client_bytes).digest()
        key = load_webauthn_public_key(public_key)
        if isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(signature_bytes, signed_data, ec.ECDSA(hashes.SHA256()))
        else:
            key.verify(signature_bytes, signed_data)
        return True
    except (
        InvalidSignature,
        UnsupportedAlgorithm,
        binascii.Error,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        TypeError,
    ):
        return False


def verify_totp_typed(
    *,
    code: str,
    typed_confirmation: str,
    short_fingerprint: str,
    secret: str | None = None,
    now: float | None = None,
) -> bool:
    """Verify RFC 6238 SHA-1 TOTP with a typed action confirmation."""
    configured_secret = secret if secret is not None else os.environ.get("AZARK_STEP_UP_TOTP_SECRET", "")
    configured_secret = configured_secret.strip().upper()
    if not configured_secret:
        return False
    if not hmac.compare_digest(
        str(typed_confirmation),
        f"CONFIRM {short_fingerprint}",
    ):
        return False
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    try:
        secret_bytes = base64.b32decode(
            configured_secret + "=" * (-len(configured_secret) % 8),
            casefold=False,
        )
    except (ValueError, base64.binascii.Error):
        return False

    timestamp = time.time() if now is None else now
    counter = int(timestamp // 30)
    for offset in (-1, 0, 1):
        digest = hmac.new(secret_bytes, struct.pack(">Q", counter + offset), hashlib.sha1).digest()
        index = digest[-1] & 0x0F
        binary = struct.unpack(">I", digest[index:index + 4])[0] & 0x7FFFFFFF
        expected = f"{binary % 1_000_000:06d}"
        if hmac.compare_digest(code, expected):
            return True
    return False
