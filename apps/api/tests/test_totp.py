"""Tests do TOTP (sem DB: puro)."""

import asyncio
import hashlib
import time
from typing import Any
from urllib.parse import quote

import pytest
from pyotp.totp import TOTP

from app.core import totp as totp_mod
from app.core.config import settings


def test_generate_secret_has_correct_length():
    secret = totp_mod.generate_secret()
    # pyotp default: 32 chars base32 de 20 bytes
    assert len(secret) == 32
    # base32 é uppercase A-Z 2-7
    assert all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in secret)


def test_encrypt_decrypt_roundtrip():
    secret = totp_mod.generate_secret()
    encrypted = totp_mod.encrypt_secret(secret)
    # encrypted é bytes e diferente do original
    assert isinstance(encrypted, bytes)
    assert encrypted != secret.encode()
    # roundtrip
    assert totp_mod.decrypt_secret(encrypted) == secret


def test_provisioning_uri_is_otpauth():
    uri = totp_mod.provisioning_uri(totp_mod.generate_secret(), "user@example.com")
    assert uri.startswith("otpauth://totp/")
    assert "user%40example.com" in uri or "user@example.com" in uri
    assert quote(settings.app_name) in uri


def test_verify_totp_accepts_current_code():
    secret = totp_mod.generate_secret()
    code = TOTP(secret).now()
    assert totp_mod.verify_totp(secret, code) is True


def test_verify_totp_rejects_wrong_code():
    secret = totp_mod.generate_secret()
    # código claramente errado
    assert totp_mod.verify_totp(secret, "000000") is False


def test_verify_totp_rejects_old_code_outside_window():
    secret = totp_mod.generate_secret()
    # Gera código de 2 minutos atrás (fora da janela ±1 step)
    old_code = TOTP(secret).at(int(time.time()) - 120)
    assert totp_mod.verify_totp(secret, old_code, valid_window=0) is False


def test_recovery_codes_count_and_alphabet():
    codes = totp_mod.generate_recovery_codes(n=10)
    assert len(codes) == 10
    # alfabeto: a-z + 0-9
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789")
    for c in codes:
        assert len(c) == 10
        assert all(ch in allowed for ch in c)


def test_recovery_codes_are_unique():
    codes = totp_mod.generate_recovery_codes(n=100)
    assert len(set(codes)) == 100


def test_hash_recovery_code_is_deterministic_and_safe():
    h1 = totp_mod.hash_recovery_code("abc123")
    h2 = totp_mod.hash_recovery_code("abc123")
    assert h1 == h2
    assert len(h1) == 64
    assert h1 != "abc123"  # não é plain text


def test_store_and_consume_pending_hashes_token_key(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, dict[str, Any]] = {}

    async def fake_put(
        key: str,
        kind: str,
        payload: dict[str, Any],
        *,
        ttl_s: int,
        secret_hash: str | None = None,
    ) -> None:
        del kind, ttl_s, secret_hash
        store[key] = payload

    async def fake_pop(key: str, kind: str) -> dict[str, Any] | None:
        del kind
        return store.pop(key, None)

    monkeypatch.setattr(totp_mod.auth_tokens, "put", fake_put)
    monkeypatch.setattr(totp_mod.auth_tokens, "pop", fake_pop)

    raw_token = asyncio.run(totp_mod.store_pending("user-1", ip="127.0.0.1", ua="pytest"))
    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expected_key = f"2fa:pending:{expected_hash}"

    assert list(store.keys()) == [expected_key]
    assert raw_token not in next(iter(store.keys()))

    consumed = asyncio.run(totp_mod.consume_pending(raw_token))
    assert consumed == {"user_id": "user-1", "ip": "127.0.0.1", "ua": "pytest"}
    assert store == {}


def test_rotate_secret_upgrades_legacy_and_previous_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_key = "old-secret-key-at-least-32-bytes-long"
    new_key = "new-secret-key-at-least-32-bytes-long"
    monkeypatch.setattr(totp_mod.settings, "secret_key", old_key)
    monkeypatch.setattr(totp_mod.settings, "secret_key_previous", None)

    secret = totp_mod.generate_secret()
    legacy_token = totp_mod._legacy_fernet().encrypt(secret.encode("ascii"))  # pyright: ignore[reportPrivateUsage]
    previous_token = totp_mod.encrypt_secret(secret)

    monkeypatch.setattr(totp_mod.settings, "secret_key", new_key)
    monkeypatch.setattr(totp_mod.settings, "secret_key_previous", old_key)

    assert totp_mod.is_encrypted_with_current_key(legacy_token) is False
    assert totp_mod.is_encrypted_with_current_key(previous_token) is False

    rotated_legacy = totp_mod.rotate_secret(legacy_token)
    rotated_prev = totp_mod.rotate_secret(previous_token)

    assert totp_mod.is_encrypted_with_current_key(rotated_legacy) is True
    assert totp_mod.is_encrypted_with_current_key(rotated_prev) is True
    assert totp_mod.decrypt_secret(rotated_legacy) == secret
    assert totp_mod.decrypt_secret(rotated_prev) == secret
