"""Cryptographic utilities: HKDF-SHA256 dual subkeys, Fernet encryption, card HMAC, and secret masking."""
from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterable
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

ENDPOINT_FERNET_INFO = b"taskdeck-endpoint-fernet-v1"
SMTP_FERNET_INFO = b"taskdeck-smtp-fernet-v1"
CARD_HMAC_INFO = b"taskdeck-card-hmac-v1"
EMAIL_OTP_HMAC_INFO = b"taskdeck-email-otp-v1"
REBIND_LINK_HMAC_INFO = b"taskdeck-rebind-link-hmac-v1"


@dataclass(frozen=True)
class DecryptResult:
    value: str | None
    degraded: bool


def _resolve_master_secret(secret_key: str | None = None) -> str:
    if secret_key is not None:
        return secret_key
    return get_settings().resolved_secret_key()


def _derive_subkey(master_secret: str, info: bytes) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=info,
    )
    return hkdf.derive(master_secret.encode("utf-8"))


def get_endpoint_fernet(secret_key: str | None = None) -> Fernet:
    raw = _derive_subkey(_resolve_master_secret(secret_key), ENDPOINT_FERNET_INFO)
    return Fernet(base64.urlsafe_b64encode(raw))


def get_smtp_fernet(secret_key: str | None = None) -> Fernet:
    raw = _derive_subkey(_resolve_master_secret(secret_key), SMTP_FERNET_INFO)
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt_smtp_secret(plaintext: str | None, *, secret_key: str | None = None) -> str | None:
    if plaintext is None or plaintext == "":
        return None
    token = get_smtp_fernet(secret_key).encrypt(plaintext.encode("utf-8"))
    return token.decode("ascii")


def decrypt_smtp_secret(ciphertext: str | None, *, secret_key: str | None = None) -> DecryptResult:
    if not ciphertext:
        return DecryptResult(value=None, degraded=False)
    try:
        plain = get_smtp_fernet(secret_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
        return DecryptResult(value=plain, degraded=False)
    except (InvalidToken, ValueError, TypeError):
        return DecryptResult(value=None, degraded=True)


def get_card_hmac_key(secret_key: str | None = None) -> bytes:
    return _derive_subkey(_resolve_master_secret(secret_key), CARD_HMAC_INFO)


def get_email_otp_hmac_key(secret_key: str | None = None) -> bytes:
    return _derive_subkey(_resolve_master_secret(secret_key), EMAIL_OTP_HMAC_INFO)


def get_rebind_link_hmac_key(secret_key: str | None = None) -> bytes:
    return _derive_subkey(_resolve_master_secret(secret_key), REBIND_LINK_HMAC_INFO)


def hash_rebind_token(token: str, *, secret_key: str | None = None) -> str:
    key = get_rebind_link_hmac_key(secret_key)
    normalized = token.strip()
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def encrypt_secret(plaintext: str | None, *, secret_key: str | None = None) -> str | None:
    if plaintext is None or plaintext == "":
        return None
    token = get_endpoint_fernet(secret_key).encrypt(plaintext.encode("utf-8"))
    return token.decode("ascii")


def decrypt_secret(ciphertext: str | None, *, secret_key: str | None = None) -> DecryptResult:
    if not ciphertext:
        return DecryptResult(value=None, degraded=False)
    try:
        plain = get_endpoint_fernet(secret_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
        return DecryptResult(value=plain, degraded=False)
    except (InvalidToken, ValueError, TypeError):
        return DecryptResult(value=None, degraded=True)


def decrypt_endpoint_fields(
    encrypted_map: dict[str, str | None],
    *,
    secret_key: str | None = None,
) -> tuple[dict[str, str | None], bool]:
    decrypted: dict[str, str | None] = {}
    any_degraded = False
    for key, ciphertext in encrypted_map.items():
        if not ciphertext:
            decrypted[key] = None
            continue
        res = decrypt_secret(ciphertext, secret_key=secret_key)
        decrypted[key] = res.value
        if res.degraded:
            any_degraded = True
    return decrypted, any_degraded


def normalize_card_code(code: str) -> str:
    return code.strip().upper()


def hash_card_code(code: str, *, secret_key: str | None = None) -> str:
    key = get_card_hmac_key(secret_key)
    normalized = normalize_card_code(code)
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_card_code(code: str, expected_hash: str, *, secret_key: str | None = None) -> bool:
    computed = hash_card_code(code, secret_key=secret_key)
    return hmac.compare_digest(computed, expected_hash)


def mask_secret(value: str | None, *, keep_start: int = 2, keep_end: int = 2) -> str:
    if not value:
        return ""
    if len(value) <= keep_start + keep_end:
        return "****"
    return f"{value[:keep_start]}****{value[-keep_end:]}"


def mask_card_code(code: str) -> str:
    normalized = normalize_card_code(code)
    if not normalized:
        return ""
    if len(normalized) <= 4:
        return "****"
    if len(normalized) <= 8:
        return f"{normalized[:2]}****{normalized[-2:]}"
    return f"{normalized[:4]}****{normalized[-4:]}"


def resolve_secret_update(
    field_name: str,
    incoming: str | None,
    existing_enc: str | None,
    clear_fields: Iterable[str] | None,
    *,
    secret_key: str | None = None,
) -> str | None:
    if clear_fields and field_name in set(clear_fields):
        return None
    if incoming is not None and incoming.strip() != "":
        return encrypt_secret(incoming.strip(), secret_key=secret_key)
    return existing_enc
