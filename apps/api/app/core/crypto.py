"""Utilitários criptográficos centrais: HKDF, AES-256-GCM com AAD, Fernet e Blind Index.

Decisões:
- Derivação por finalidade via HKDF-SHA256 a partir de `settings.secret_key`,
  isolando chaves entre TOTP, cifragem de PII, blind index e rate limit.
- Cifragem autenticada de PII com AES-256-GCM (versão `0x01` + nonce 12 bytes +
  ciphertext+tag) e suporte a AAD (`user_id:coluna`) para impedir troca de
  ciphertext entre registros.
- Blind index determinístico via HMAC-SHA256 para busca exata/unicidade em
  colunas cifradas sem expor o valor em claro.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

_HKDF_SALT = b"python-postgres-template-hkdf-v1"
_PII_FORMAT_VERSION = b"\x01"
_NONCE_BYTES = 12


def derive_key(purpose: str, *, length: int = 32) -> bytes:
    """Deriva chave de `length` bytes via HKDF-SHA256 isolada por `purpose`."""
    if not purpose:
        raise ValueError("purpose must not be empty")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=_HKDF_SALT,
        info=f"purpose:{purpose}".encode(),
    )
    return hkdf.derive(settings.secret_key.encode("utf-8"))


def fernet_for(purpose: str) -> Fernet:
    """Instancia `Fernet` com chave derivada exclusivamente para `purpose`."""
    raw = derive_key(purpose, length=32)
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt_pii(plaintext: str, *, aad: str = "", purpose: str = "pii") -> bytes:
    """Cifra `plaintext` com AES-256-GCM e AAD opcional.

    Formato retornado: `b"\\x01" || nonce (12 bytes) || ciphertext || tag (16 bytes)`.
    """
    key = derive_key(purpose, length=32)
    nonce = os.urandom(_NONCE_BYTES)
    aad_bytes = aad.encode("utf-8") if aad else None
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad_bytes)
    return _PII_FORMAT_VERSION + nonce + ct


def decrypt_pii(token: bytes, *, aad: str = "", purpose: str = "pii") -> str:
    """Decifra token produzido por `encrypt_pii`, validando versão e AAD."""
    min_len = 1 + _NONCE_BYTES + 16
    if len(token) < min_len:
        raise ValueError("invalid encrypted PII payload")
    if token[:1] != _PII_FORMAT_VERSION:
        raise ValueError("unsupported encrypted PII version")

    nonce = token[1 : 1 + _NONCE_BYTES]
    ct = token[1 + _NONCE_BYTES :]
    key = derive_key(purpose, length=32)
    aad_bytes = aad.encode("utf-8") if aad else None
    try:
        plain = AESGCM(key).decrypt(nonce, ct, aad_bytes)
    except Exception as exc:  # noqa: BLE001 — normaliza erro criptográfico em ValueError
        raise ValueError("failed to decrypt PII payload") from exc
    return plain.decode("utf-8")


def blind_index(value: str, *, purpose: str = "blind-index", normalize: bool = True) -> str:
    """Gera índice cego determinístico (HMAC-SHA256 hex, 64 chars) para `value`."""
    normalized = value.strip().lower() if normalize else value
    key = derive_key(purpose, length=32)
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()
