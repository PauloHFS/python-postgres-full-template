"""TOTP (RFC 6238) para 2FA.

Fluxo:
1. setup()    — gera secret, criptografa com Fernet, persiste (mas NÃO ativa).
2. confirm()  — valida primeiro código. Se OK, marca enabled, retorna 10 recovery codes.
3. verify()   — valida código durante login. Aceita também recovery code.

O secret NUNCA é devolvido após confirm() — é criptografado em repouso.
A criptografia usa `cryptography.fernet.Fernet` com chave derivada do SECRET_KEY.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import string
from typing import Any

from pyotp.totp import TOTP
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core import auth_tokens
from app.core.config import settings
from app.core.crypto import derive_key

_SECRET_BYTES = 20  # 160 bits, padrão RFC 6238
_RECOVERY_CODE_COUNT = 10


def _hkdf_fernet(secret: str | None = None) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive_key("totp", length=32, secret=secret)))


def _legacy_fernet(secret: str | None = None) -> Fernet:
    master = settings.secret_key if secret is None else secret
    digest = hashlib.sha256(master.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _fernet() -> MultiFernet:
    fernets: list[Fernet] = [_hkdf_fernet()]
    if settings.secret_key_previous:
        fernets.append(_hkdf_fernet(settings.secret_key_previous))
    fernets.append(_legacy_fernet())
    if settings.secret_key_previous:
        fernets.append(_legacy_fernet(settings.secret_key_previous))
    return MultiFernet(fernets)


def generate_secret() -> str:
    """Secret TOTP em base32 (pronto pra QR / Google Authenticator)."""
    # pyotp.random_base32 exige len >= 32 (160 bits codificados), então codificamos
    # diretamente os bytes secretos em base32.
    return base64.b32encode(secrets.token_bytes(_SECRET_BYTES)).decode("ascii").rstrip("=")


def encrypt_secret(plain: str) -> bytes:
    return _fernet().encrypt(plain.encode("ascii"))


def decrypt_secret(token: bytes) -> str:
    return _fernet().decrypt(token).decode("ascii")


def is_encrypted_with_current_key(token: bytes) -> bool:
    """True se o token já estiver cifrado com a chave HKDF atual."""
    try:
        _hkdf_fernet().decrypt(token)
        return True
    except InvalidToken:
        return False


def rotate_secret(token: bytes) -> bytes:
    """Re-cifra o segredo TOTP (de chave anterior ou legada) para a chave HKDF atual."""
    return _fernet().rotate(token)


def provisioning_uri(secret: str, account: str) -> str:
    """URI `otpauth://` que o cliente converte em QR."""
    # pyotp 2.10 tipa `**kwargs` sem anotação (Unknown), e o pyright strict
    # reprova o retorno por isso; a assinatura real continua devolvendo str.
    return TOTP(secret).provisioning_uri(  # pyright: ignore[reportUnknownMemberType]
        name=account, issuer_name=settings.effective_totp_issuer
    )


def verify_totp(secret: str, code: str, valid_window: int = 1) -> bool:
    """Compara `code` contra o TOTP atual. `valid_window=1` aceita ±30s."""
    return TOTP(secret).verify(code, valid_window=valid_window)


# --- Recovery codes ----------------------------------------------------------
_RECOVERY_ALPHABET = string.ascii_lowercase + string.digits
_RECOVERY_LENGTH = 10


def generate_recovery_codes(n: int = _RECOVERY_CODE_COUNT) -> list[str]:
    """Códigos de 10 chars alfanuméricos. Uso único."""
    return [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LENGTH))
        for _ in range(n)
    ]


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


# --- 2FA pending state -------------------------------------------------------
# O usuário loga com senha OK; se tem 2FA, devolvemos requires_2fa=true
# e gravamos um "pending" no cache com TTL curto. O próximo /2fa/verify
# consome esse pending e completa o login.
_PENDING_TTL_S = 300  # 5 min para completar o 2FA


def _pending_key(token: str) -> str:
    """Hasheia o pending token antes de gravar/buscar na chave de `auth_tokens`."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"2fa:pending:{digest}"


async def store_pending(
    user_id: str, *, ip: str | None, ua: str | None, challenge: str | None = None
) -> str:
    token = secrets.token_urlsafe(24)
    payload: dict[str, Any] = {"user_id": user_id, "ip": ip, "ua": ua}
    if challenge is not None:
        payload["challenge"] = challenge
    await auth_tokens.put(
        _pending_key(token),
        "2fa_pending",
        payload,
        ttl_s=_PENDING_TTL_S,
    )
    return token


async def consume_pending(token: str) -> dict[str, Any] | None:
    return await auth_tokens.pop(_pending_key(token), "2fa_pending")


# --- 2FA setup pendente (evita sobrescrever segredo ativo antes de /confirm) ---
_TOTP_SETUP_TTL_S = 900  # 15 min para confirmar QR code


def _setup_key(user_id: str) -> str:
    return f"totp_setup:{user_id}"


async def store_setup_secret(user_id: str, encrypted_secret: bytes) -> None:
    """Persiste segredo TOTP cifrado em `auth_tokens` até `/totp/confirm`."""
    await auth_tokens.put(
        _setup_key(user_id),
        "totp_setup",
        {"secret_enc_b64": base64.b64encode(encrypted_secret).decode("ascii")},
        ttl_s=_TOTP_SETUP_TTL_S,
        user_id=user_id,
    )


async def get_setup_secret(user_id: str) -> bytes | None:
    """Recupera segredo TOTP pendente (sem consumi-lo, permitindo corrigir erro de digitação)."""
    data = await auth_tokens.peek(_setup_key(user_id), "totp_setup")
    if not isinstance(data, dict):
        return None
    raw_b64 = data.get("secret_enc_b64")
    if not isinstance(raw_b64, str) or not raw_b64:
        return None
    return base64.b64decode(raw_b64.encode("ascii"))


async def delete_setup_secret(user_id: str) -> None:
    """Remove segredo TOTP pendente após confirmação."""
    await auth_tokens.delete(_setup_key(user_id), "totp_setup")
