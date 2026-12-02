"""Testes unitários de OAuth 2.0 / OIDC (PKCE, JWS/JWKS, Login CSRF, 2FA e anti-lockout)."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi import HTTPException

from app.core import auth_tokens
from app.core.config import settings
from app.core.oauth import (
    OAuthError,
    OAuthUserInfo,
    generate_pkce_pair,
    list_enabled_oauth_providers,
    validate_next_path,
    verify_id_token_jws,
)
from app.services import oauth as oauth_service


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64(n: int) -> str:
    length = max(1, (n.bit_length() + 7) // 8)
    return _b64url(n.to_bytes(length, "big"))


def _make_rs256_token(claims: dict[str, Any], *, kid: str = "rsa-1") -> tuple[str, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_nums = priv.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _int_b64(pub_nums.n),
        "e": _int_b64(pub_nums.e),
    }
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}).encode())
    payload = _b64url(json.dumps(claims).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(sig)}", {"keys": [jwk]}


def _make_es256_token(claims: dict[str, Any], *, kid: str = "ec-1") -> tuple[str, dict[str, Any]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "kid": kid,
        "x": _b64url(pub_nums.x.to_bytes(32, "big")),
        "y": _b64url(pub_nums.y.to_bytes(32, "big")),
    }
    header = _b64url(json.dumps({"alg": "ES256", "typ": "JWT", "kid": kid}).encode())
    payload = _b64url(json.dumps(claims).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{payload}.{_b64url(raw_sig)}", {"keys": [jwk]}


def test_pkce_s256_and_next_path_validation() -> None:
    verifier, challenge = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected

    assert validate_next_path("/organization") == "/organization"
    assert validate_next_path("//evil.com") == "/dashboard"
    assert validate_next_path("https://evil.com") == "/dashboard"
    assert validate_next_path(None) == "/dashboard"


def test_list_enabled_oauth_providers_respects_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "oauth_google_client_id", "gid")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "gsec")
    monkeypatch.setattr(settings, "oauth_github_client_id", None)
    monkeypatch.setattr(settings, "oauth_github_client_secret", None)
    monkeypatch.setattr(settings, "oauth_oidc_issuer", "https://sso.example.com")
    monkeypatch.setattr(settings, "oauth_oidc_client_id", "oid")
    monkeypatch.setattr(settings, "oauth_oidc_client_secret", "osec")
    monkeypatch.setattr(settings, "oauth_oidc_display_name", "Okta")

    providers = list_enabled_oauth_providers()
    assert [(p.slug, p.name) for p in providers] == [("google", "Google"), ("oidc", "Okta")]


def test_verify_id_token_rs256_es256_and_claims_guards() -> None:
    now = int(datetime.now(UTC).timestamp())
    base_claims = {
        "iss": "https://accounts.google.com",
        "aud": "client-123",
        "sub": "sub-999",
        "email": "user@example.com",
        "email_verified": True,
        "nonce": "nonce-abc",
        "exp": now + 300,
    }

    rs_tok, rs_jwks = _make_rs256_token(base_claims)
    claims = verify_id_token_jws(
        rs_tok,
        jwks=rs_jwks,
        expected_issuer="https://accounts.google.com",
        expected_audience="client-123",
        expected_nonce="nonce-abc",
        now_ts=now,
    )
    assert claims["sub"] == "sub-999"

    es_tok, es_jwks = _make_es256_token(base_claims)
    claims_es = verify_id_token_jws(
        es_tok,
        jwks=es_jwks,
        expected_issuer="https://accounts.google.com",
        expected_audience="client-123",
        expected_nonce="nonce-abc",
        now_ts=now,
    )
    assert claims_es["email"] == "user@example.com"

    with pytest.raises(OAuthError) as bad_nonce:
        verify_id_token_jws(
            rs_tok,
            jwks=rs_jwks,
            expected_issuer="https://accounts.google.com",
            expected_audience="client-123",
            expected_nonce="wrong-nonce",
            now_ts=now,
        )
    assert bad_nonce.value.code == "invalid_nonce"

    with pytest.raises(OAuthError) as expired:
        verify_id_token_jws(
            rs_tok,
            jwks=rs_jwks,
            expected_issuer="https://accounts.google.com",
            expected_audience="client-123",
            now_ts=now + 500,
        )
    assert expired.value.code == "token_expired"


async def test_complete_oauth_callback_login_csrf_and_twofa_and_antilockout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeAdapter:
        slug = "google"
        name = "Google"

        async def build_authorize_url(self, **_kwargs: Any) -> str:
            return "https://accounts.google.com/auth"

        async def fetch_user_info(self, **_kwargs: Any) -> OAuthUserInfo:
            return OAuthUserInfo(
                provider="google",
                subject="g-123",
                email="user@example.com",
                email_verified=True,
                full_name="OAuth User",
            )

    def fake_get_adapter(_provider: str) -> _FakeAdapter:
        return _FakeAdapter()

    monkeypatch.setattr(oauth_service, "get_oauth_adapter", fake_get_adapter)

    class _FakeSession:
        def __init__(self, *, counts: dict[str, Any] | None = None) -> None:
            self.counts = counts
            self.committed = False

        async def execute(self, _stmt: Any, _params: dict[str, Any] | None = None) -> Any:
            counts = self.counts

            class _Res:
                def mappings(self) -> _Res:
                    return self

                def first(self) -> dict[str, Any] | None:
                    return counts

            return _Res()

        async def commit(self) -> None:
            self.committed = True

    with pytest.raises(OAuthError) as missing_bind:
        await oauth_service.complete_oauth_callback(
            _FakeSession(),  # type: ignore[arg-type]
            provider="google",
            code="c",
            state="s",
            bind_token=None,
            user_agent=None,
            ip=None,
        )
    assert missing_bind.value.code == "csrf_bind_missing"

    async def fake_pop(key: str, kind: str) -> dict[str, Any] | None:
        del key, kind
        return {
            "provider": "google",
            "code_verifier": "v",
            "nonce": "n",
            "bind_hash": hashlib.sha256(b"real-bind").hexdigest(),
            "next_path": "/organization",
        }

    monkeypatch.setattr(auth_tokens, "pop", fake_pop)
    with pytest.raises(OAuthError) as bad_bind:
        await oauth_service.complete_oauth_callback(
            _FakeSession(),  # type: ignore[arg-type]
            provider="google",
            code="c",
            state="s",
            bind_token="wrong-bind",
            user_agent=None,
            ip=None,
        )
    assert bad_bind.value.code == "csrf_bind_mismatch"

    # Quando o usuário tem 2FA ativo, nunca cria sessão direta — emite pending_token
    uid = uuid4()

    async def fake_provision(_s: Any, _info: Any) -> tuple[Any, bool, bool]:
        return uid, True, False

    async def fake_methods(_s: Any, **_kw: Any) -> list[str]:
        return ["totp"]

    async def fake_store_pending(user_id: str, **_kw: Any) -> str:
        assert user_id == str(uid)
        return "pending-2fa-xyz"

    monkeypatch.setattr(oauth_service, "_find_or_provision_user", fake_provision)
    monkeypatch.setattr(oauth_service.auth_service, "detect_twofa_methods", fake_methods)
    monkeypatch.setattr(oauth_service.totp_mod, "store_pending", fake_store_pending)

    res = await oauth_service.complete_oauth_callback(
        _FakeSession(),  # type: ignore[arg-type]
        provider="google",
        code="c",
        state="s",
        bind_token="real-bind",
        user_agent="pytest",
        ip="127.0.0.1",
    )
    assert res.requires_2fa is True
    assert res.pending_token == "pending-2fa-xyz"
    assert res.session_token is None

    # Anti-lockout: sem senha, 0 passkeys, 1 identidade -> 409 Conflict
    lockout_session = _FakeSession(
        counts={"has_password": False, "passkey_count": 0, "identity_count": 1}
    )
    with pytest.raises(HTTPException) as exc:
        await oauth_service.unlink_user_identity(
            lockout_session,  # type: ignore[arg-type]
            user_id=uid,
            identity_id=uuid4(),
        )
    assert exc.value.status_code == 409
