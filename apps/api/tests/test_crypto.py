"""Testes criptográficos unitários (HKDF, AES-256-GCM com AAD, Blind Index e TOTP)."""

from __future__ import annotations

import pytest

from app.core import crypto, totp


def test_hkdf_isolates_keys_by_purpose() -> None:
    k_totp = crypto.derive_key("totp")
    k_pii = crypto.derive_key("pii")
    k_rl = crypto.derive_key("rate-limit")

    assert len(k_totp) == 32
    assert k_totp != k_pii
    assert k_pii != k_rl
    assert k_totp == crypto.derive_key("totp")


def test_aes_gcm_roundtrip_and_aad_enforcement() -> None:
    aad = "user-123:cpf"
    token = crypto.encrypt_pii("123.456.789-00", aad=aad)

    assert token[:1] == b"\x01"
    assert b"123.456" not in token
    assert crypto.decrypt_pii(token, aad=aad) == "123.456.789-00"

    # AAD trocado (ex.: troca de ciphertext entre usuários) deve falhar
    with pytest.raises(ValueError):
        crypto.decrypt_pii(token, aad="user-999:cpf")

    # Payload adulterado deve falhar
    tampered = bytearray(token)
    tampered[-1] ^= 0xFF
    with pytest.raises(ValueError):
        crypto.decrypt_pii(bytes(tampered), aad=aad)

    # Versão inválida ou payload curto deve falhar
    with pytest.raises(ValueError):
        crypto.decrypt_pii(b"\x02" + token[1:], aad=aad)
    with pytest.raises(ValueError):
        crypto.decrypt_pii(b"short")


def test_blind_index_is_deterministic_and_normalizes() -> None:
    h1 = crypto.blind_index("  Alice@Example.COM ")
    h2 = crypto.blind_index("alice@example.com")
    h_other = crypto.blind_index("bob@example.com")

    assert len(h1) == 64
    assert h1 == h2
    assert h1 != h_other
    assert h1 != crypto.blind_index("alice@example.com", purpose="rate-limit")


def test_totp_decrypt_supports_legacy_fernet_secrets() -> None:
    secret = totp.generate_secret()
    legacy_token = totp._legacy_fernet().encrypt(secret.encode("ascii"))  # pyright: ignore[reportPrivateUsage]
    hkdf_token = totp.encrypt_secret(secret)

    assert totp.decrypt_secret(legacy_token) == secret
    assert totp.decrypt_secret(hkdf_token) == secret
