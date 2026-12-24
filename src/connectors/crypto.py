"""
Vetted Authenticated Encryption at Rest (AES-256-GCM) & Key-Rotation Helpers.

Uses `cryptography.hazmat.primitives.ciphers.aead.AESGCM` with:
- 256-bit derived keys (PBKDF2-HMAC-SHA256)
- 96-bit (`os.urandom(12)`) unique nonces
- Associated Authenticated Data (AAD) binding `key_version` and optional `aad_context`
  (e.g., `owner_id:connector_id`)
- Explicit `CryptoConfigError` for missing keys in strict/production mode or invalid keys
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_DEV_FALLBACK_KEY = "tattva-dev-connector-key-change-me"


class CryptoConfigError(RuntimeError):
    """Raised when encryption key configuration is missing, invalid, or unavailable."""


def _get_master_key(
    key_version: int = 1,
    override_secret: str | None = None,
    require_configured_key: bool | None = None,
) -> bytes:
    if int(key_version) < 1:
        raise CryptoConfigError(f"Invalid key_version: {key_version}")

    env_name = f"TATTVA_CONNECTOR_KEY_V{key_version}"
    raw = override_secret if override_secret is not None else (os.getenv(env_name) or os.getenv("TATTVA_SECRET_KEY"))
    env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()
    strict = (
        require_configured_key
        if require_configured_key is not None
        else env_mode not in ("development", "test")
    )

    if not raw:
        if strict:
            raise CryptoConfigError(
                f"Missing encryption key: configure {env_name} or TATTVA_SECRET_KEY "
                "(dev fallback is only permitted when TATTVA_ENV is 'development' or 'test')."
            )
        raw = _DEV_FALLBACK_KEY

    if len(raw) < 12:
        raise CryptoConfigError("Configured encryption key is too short (minimum 12 characters).")

    return hashlib.sha256(f"tattva:gcm:v{key_version}:{raw}".encode("utf-8")).digest()


def _build_aad(key_version: int, aad_context: str = "") -> bytes:
    return f"v{key_version}|{aad_context}".encode("utf-8")


def encrypt_secret(
    plaintext: str,
    key_version: int = 1,
    override_secret: str | None = None,
    aad_context: str = "",
    require_configured_key: bool | None = None,
) -> str:
    if not plaintext:
        raise ValueError("Secret cannot be empty")
    master = _get_master_key(
        key_version=key_version,
        override_secret=override_secret,
        require_configured_key=require_configured_key,
    )
    salt = os.urandom(16)
    nonce = os.urandom(12)
    enc_key = hashlib.pbkdf2_hmac("sha256", master, salt, 100_000, dklen=32)
    aad = _build_aad(key_version, aad_context)
    ct = AESGCM(enc_key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    blob = base64.urlsafe_b64encode(salt + nonce + ct).decode("ascii")
    return f"gcm:v{key_version}:{blob}"


def decrypt_secret(
    token: str,
    override_secret: str | None = None,
    aad_context: str = "",
    require_configured_key: bool | None = None,
) -> str:
    parts = (token or "").split(":", 2)
    if len(parts) != 3 or parts[0] != "gcm" or not parts[1].startswith("v"):
        raise ValueError("Invalid encrypted secret format (expected gcm:v<N>:<payload>)")
    try:
        key_version = int(parts[1][1:])
    except ValueError as exc:
        raise ValueError("Invalid key version prefix") from exc

    try:
        raw = base64.urlsafe_b64decode(parts[2].encode("ascii"))
    except Exception as exc:
        raise ValueError("Corrupted base64 secret payload") from exc

    # 16-byte salt + 12-byte nonce + >=16-byte GCM tag
    if len(raw) < 44:
        raise ValueError("Corrupted encrypted secret payload")

    salt, nonce, ct = raw[:16], raw[16:28], raw[28:]
    master = _get_master_key(
        key_version=key_version,
        override_secret=override_secret,
        require_configured_key=require_configured_key,
    )
    enc_key = hashlib.pbkdf2_hmac("sha256", master, salt, 100_000, dklen=32)
    aad = _build_aad(key_version, aad_context)
    try:
        pt = AESGCM(enc_key).decrypt(nonce, ct, aad)
    except InvalidTag as exc:
        raise ValueError("Encrypted secret authentication tag mismatch") from exc
    return pt.decode("utf-8")


def rotate_encrypted_secret(
    token: str,
    new_key_version: int,
    old_override_secret: str | None = None,
    new_override_secret: str | None = None,
    aad_context: str = "",
    require_configured_key: bool | None = None,
) -> str:
    plaintext = decrypt_secret(
        token,
        override_secret=old_override_secret,
        aad_context=aad_context,
        require_configured_key=require_configured_key,
    )
    return encrypt_secret(
        plaintext,
        key_version=new_key_version,
        override_secret=new_override_secret,
        aad_context=aad_context,
        require_configured_key=require_configured_key,
    )
