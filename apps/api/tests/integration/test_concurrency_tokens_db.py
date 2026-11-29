"""Testes de concorrência para consumo atômico de tokens (zero TOCTOU)."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from app.core import auth_tokens

pytestmark = pytest.mark.integration


async def test_concurrent_token_pop_allows_exactly_one_consumer() -> None:
    await auth_tokens.put(
        "pwd_reset:race",
        "pwd_reset",
        {"user_id": "u1"},
        ttl_s=300,
    )

    results = await asyncio.gather(
        *(auth_tokens.pop("pwd_reset:race", "pwd_reset") for _ in range(10))
    )
    successes = [r for r in results if r is not None]
    assert len(successes) == 1
    assert successes[0]["user_id"] == "u1"


async def test_concurrent_otp_match_allows_exactly_one_consumer() -> None:
    code_hash = hashlib.sha256(b"123456").hexdigest()
    await auth_tokens.put(
        "email_otp:race",
        "email_otp",
        {"user_id": "u2"},
        ttl_s=300,
        secret_hash=code_hash,
    )

    results = await asyncio.gather(
        *(
            auth_tokens.pop_if_secret_match(
                "email_otp:race", "email_otp", code_hash, max_attempts=5
            )
            for _ in range(10)
        )
    )
    successes = [r for r in results if r is not None]
    assert len(successes) == 1
    assert successes[0]["user_id"] == "u2"


async def test_otp_lockout_deletes_token_after_max_attempts() -> None:
    code_hash = hashlib.sha256(b"999999").hexdigest()
    await auth_tokens.put(
        "email_otp:lockout",
        "email_otp",
        {"user_id": "u3"},
        ttl_s=300,
        secret_hash=code_hash,
    )

    for expected in range(1, 4):
        attempts = await auth_tokens.bump_attempts("email_otp:lockout", "email_otp", max_attempts=3)
        assert attempts == expected

    # Após atingir max_attempts=3, o token foi removido mesmo com o código certo.
    assert (
        await auth_tokens.pop_if_secret_match(
            "email_otp:lockout", "email_otp", code_hash, max_attempts=3
        )
        is None
    )
