"""Pure helpers for rebuilding bytes and decrypting decoded video payloads."""

from __future__ import annotations

from collections.abc import Sequence

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config.settings import BITS_PER_BYTE, KEY_SIZE, MIN_PAYLOAD_SIZE, NONCE_SIZE, TAG_SIZE


class AuthenticationError(ValueError):
    """Raised when AES-GCM rejects a key or encrypted payload."""


def bits_to_bytes(bits: Sequence[int]) -> bytes:
    """Convert MSB-first bits to bytes, rejecting incomplete or invalid input."""
    if len(bits) % BITS_PER_BYTE:
        raise ValueError(
            f"Bit count must be a multiple of {BITS_PER_BYTE}; received {len(bits)} bits."
        )
    if any(bit not in (0, 1) for bit in bits):
        raise ValueError("Binary input may contain only 0 and 1.")

    decoded = bytearray()
    for offset in range(0, len(bits), BITS_PER_BYTE):
        value = 0
        for bit in bits[offset : offset + BITS_PER_BYTE]:
            value = (value << 1) | bit
        decoded.append(value)
    return bytes(decoded)


def split_payload(payload: bytes) -> tuple[bytes, bytes]:
    """Split the saved payload into its nonce and ciphertext-plus-tag parts."""
    if len(payload) < MIN_PAYLOAD_SIZE:
        raise ValueError(
            f"Encrypted payload must contain at least {NONCE_SIZE} nonce bytes and "
            f"{TAG_SIZE} authentication-tag bytes."
        )
    return payload[:NONCE_SIZE], payload[NONCE_SIZE:]


def decrypt_payload(key: bytes, payload: bytes) -> bytes:
    """Authenticate and decrypt a nonce-prefixed AES-256-GCM payload."""
    if len(key) != KEY_SIZE:
        raise ValueError(f"AES-256-GCM key must be exactly {KEY_SIZE} bytes; received {len(key)}.")
    nonce, ciphertext_and_tag = split_payload(payload)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext_and_tag, None)
    except InvalidTag as error:
        raise AuthenticationError(
            "AES-GCM authentication failed. The key may be wrong or the video payload may be corrupted."
        ) from error


def decode_text(key: bytes, payload: bytes) -> str:
    """Decrypt a payload and decode the original UTF-8 text."""
    plaintext = decrypt_payload(key, payload)
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Decrypted data is not valid UTF-8 text.") from error


def count_payload_mismatches(actual: bytes, expected: bytes) -> int:
    """Count differing byte positions, including any unmatched trailing bytes."""
    shared_length = min(len(actual), len(expected))
    differing_bytes = sum(actual[index] != expected[index] for index in range(shared_length))
    return differing_bytes + abs(len(actual) - len(expected))