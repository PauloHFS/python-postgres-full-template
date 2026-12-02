"""Core OAuth 2.0 / OIDC (PKCE, validação JWS/JWKS via `cryptography` e adaptadores)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.core import cache
from app.core.config import settings

_SAFE_NEXT_RE = re.compile(r"^/(?!/)[^\s]*$")


class OAuthError(RuntimeError):
    """Falha esperada na troca de código ou validação OAuth/OIDC."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class OAuthProviderInfo:
    slug: str
    name: str


@dataclass(frozen=True, slots=True)
class OAuthUserInfo:
    provider: str
    subject: str
    email: str
    email_verified: bool
    full_name: str | None = None


def generate_state() -> str:
    return secrets.token_urlsafe(32)


def generate_nonce() -> str:
    return secrets.token_urlsafe(24)


def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def validate_next_path(raw: str | None) -> str:
    if raw and _SAFE_NEXT_RE.fullmatch(raw.strip()):
        return raw.strip()
    return "/dashboard"


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _b64url_uint(segment: str) -> int:
    return int.from_bytes(_b64url_decode(segment), "big")


def _build_public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey | ec.EllipticCurvePublicKey:
    kty = jwk.get("kty")
    if kty == "RSA":
        n = _b64url_uint(str(jwk["n"]))
        e = _b64url_uint(str(jwk["e"]))
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == "EC" and jwk.get("crv") == "P-256":
        x = _b64url_uint(str(jwk["x"]))
        y = _b64url_uint(str(jwk["y"]))
        return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    raise OAuthError("unsupported_jwk", f"JWK não suportado: {kty!r}")


def _verify_jws_signature(
    *,
    alg: str,
    kid: object,
    jwks: dict[str, Any],
    signing_input: bytes,
    sig: bytes,
) -> None:
    keys = cast(list[dict[str, Any]], jwks.get("keys") or [])
    matched_keys = [k for k in keys if kid is None or k.get("kid") == kid]
    if not matched_keys:
        raise OAuthError("jwks_key_not_found", "chave pública JWK não encontrada")

    for jwk in matched_keys:
        try:
            pub_key = _build_public_key(jwk)
            if alg == "RS256" and isinstance(pub_key, rsa.RSAPublicKey):
                pub_key.verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
                return
            if alg == "ES256" and isinstance(pub_key, ec.EllipticCurvePublicKey):
                if len(sig) != 64:
                    continue
                r = int.from_bytes(sig[:32], "big")
                s = int.from_bytes(sig[32:], "big")
                pub_key.verify(
                    encode_dss_signature(r, s),
                    signing_input,
                    ec.ECDSA(hashes.SHA256()),
                )
                return
        except (InvalidSignature, KeyError, ValueError, OAuthError):
            continue

    raise OAuthError("invalid_signature", "assinatura do id_token inválida")


def _validate_id_token_claims(
    claims: dict[str, Any],
    *,
    expected_issuer: str | list[str],
    expected_audience: str,
    expected_nonce: str | None,
    now_ts: int | None,
    leeway_s: int,
) -> None:
    now = int(datetime.now(UTC).timestamp()) if now_ts is None else now_ts
    exp = claims.get("exp")
    if not isinstance(exp, int | float) or now > int(exp) + leeway_s:
        raise OAuthError("token_expired", "id_token expirado")

    nbf = claims.get("nbf")
    if isinstance(nbf, int | float) and now < int(nbf) - leeway_s:
        raise OAuthError("token_not_yet_valid", "id_token ainda não é válido")

    issuers = [expected_issuer] if isinstance(expected_issuer, str) else expected_issuer
    if str(claims.get("iss", "")) not in issuers:
        raise OAuthError("invalid_issuer", "issuer do id_token divergente")

    aud = claims.get("aud")
    aud_ok = (
        aud == expected_audience
        if isinstance(aud, str)
        else isinstance(aud, list) and expected_audience in cast(list[Any], aud)
    )
    if not aud_ok:
        raise OAuthError("invalid_audience", "audience do id_token divergente")

    if expected_nonce is not None:
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
            raise OAuthError("invalid_nonce", "nonce do id_token divergente")


def verify_id_token_jws(
    id_token: str,
    *,
    jwks: dict[str, Any],
    expected_issuer: str | list[str],
    expected_audience: str,
    expected_nonce: str | None = None,
    now_ts: int | None = None,
    leeway_s: int = 60,
) -> dict[str, Any]:
    """Valida assinatura (`RS256`/`ES256`) e claims padrão de um `id_token` OIDC."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise OAuthError("invalid_id_token", "id_token JWT malformado")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = cast(dict[str, Any], json.loads(_b64url_decode(header_b64)))
        claims = cast(dict[str, Any], json.loads(_b64url_decode(payload_b64)))
        sig = _b64url_decode(sig_b64)
    except Exception as exc:  # noqa: BLE001 — normaliza erro de decode JWT
        raise OAuthError("invalid_id_token", "falha ao decodificar id_token") from exc

    _verify_jws_signature(
        alg=str(header.get("alg", "")),
        kid=header.get("kid"),
        jwks=jwks,
        signing_input=f"{header_b64}.{payload_b64}".encode("ascii"),
        sig=sig,
    )
    _validate_id_token_claims(
        claims,
        expected_issuer=expected_issuer,
        expected_audience=expected_audience,
        expected_nonce=expected_nonce,
        now_ts=now_ts,
        leeway_s=leeway_s,
    )
    return claims


async def _fetch_cached_json(url: str, *, cache_key: str, ttl_s: int = 3600) -> dict[str, Any]:
    with contextlib.suppress(Exception):
        cached = await cache.get(cache_key)
        if isinstance(cached, dict):
            return cast(dict[str, Any], cached)

    async with httpx.AsyncClient(timeout=settings.oauth_timeout_seconds) as client:
        resp = await client.get(url, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise OAuthError("discovery_failed", f"falha ao consultar {url} ({resp.status_code})")
        data = cast(dict[str, Any], resp.json())

    with contextlib.suppress(Exception):
        await cache.set(cache_key, data, ttl_s=ttl_s)
    return data


class OAuthAdapter(Protocol):
    slug: str
    name: str

    async def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        nonce: str,
    ) -> str: ...

    async def fetch_user_info(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        nonce: str,
    ) -> OAuthUserInfo: ...


class GoogleOAuthAdapter:
    slug = "google"
    name = "Google"
    _AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    _TOKEN_URL = "https://oauth2.googleapis.com/token"
    _JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"

    def __init__(self, *, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret

    async def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        nonce: str,
    ) -> str:
        qs = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
            }
        )
        return f"{self._AUTH_URL}?{qs}"

    async def fetch_user_info(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        nonce: str,
    ) -> OAuthUserInfo:
        async with httpx.AsyncClient(timeout=settings.oauth_timeout_seconds) as client:
            resp = await client.post(
                self._TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code_verifier": code_verifier,
                },
                headers={"Accept": "application/json"},
            )
        if resp.status_code != 200:
            raise OAuthError("token_exchange_failed", "falha ao trocar código no Google")
        token_data = cast(dict[str, Any], resp.json())
        id_token = token_data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OAuthError("missing_id_token", "Google não retornou id_token")

        jwks = await _fetch_cached_json(self._JWKS_URL, cache_key="oauth:jwks:google")
        claims = verify_id_token_jws(
            id_token,
            jwks=jwks,
            expected_issuer=["https://accounts.google.com", "accounts.google.com"],
            expected_audience=self.client_id,
            expected_nonce=nonce,
        )
        sub = str(claims.get("sub", "")).strip()
        email = str(claims.get("email", "")).strip().lower()
        if not sub or not email:
            raise OAuthError("incomplete_profile", "Google não retornou sub/email")
        return OAuthUserInfo(
            provider=self.slug,
            subject=sub,
            email=email,
            email_verified=bool(claims.get("email_verified", False)),
            full_name=str(claims["name"]).strip() if isinstance(claims.get("name"), str) else None,
        )


class GitHubOAuthAdapter:
    slug = "github"
    name = "GitHub"
    _AUTH_URL = "https://github.com/login/oauth/authorize"
    _TOKEN_URL = "https://github.com/login/oauth/access_token"
    _USER_URL = "https://api.github.com/user"
    _EMAILS_URL = "https://api.github.com/user/emails"

    def __init__(self, *, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret

    async def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        nonce: str,
    ) -> str:
        del nonce
        qs = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": "read:user user:email",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self._AUTH_URL}?{qs}"

    async def fetch_user_info(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        nonce: str,
    ) -> OAuthUserInfo:
        del nonce
        async with httpx.AsyncClient(timeout=settings.oauth_timeout_seconds) as client:
            token_resp = await client.post(
                self._TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                },
                headers={"Accept": "application/json"},
            )
            if token_resp.status_code != 200:
                raise OAuthError("token_exchange_failed", "falha ao trocar código no GitHub")
            token_data = cast(dict[str, Any], token_resp.json())
            access_token = token_data.get("access_token")
            if not isinstance(access_token, str) or not access_token:
                raise OAuthError("missing_access_token", "GitHub não retornou access_token")

            auth_headers = {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": settings.app_name,
            }
            user_resp = await client.get(self._USER_URL, headers=auth_headers)
            emails_resp = await client.get(self._EMAILS_URL, headers=auth_headers)

        if user_resp.status_code != 200 or emails_resp.status_code != 200:
            raise OAuthError("userinfo_failed", "falha ao consultar perfil no GitHub")

        user_data = cast(dict[str, Any], user_resp.json())
        emails = cast(list[dict[str, Any]], emails_resp.json())

        verified_primary = next(
            (e for e in emails if e.get("primary") is True and e.get("verified") is True),
            None,
        )
        if verified_primary is None:
            raise OAuthError("email_not_verified", "GitHub sem e-mail primário verificado")

        sub = str(user_data.get("id", "")).strip()
        email = str(verified_primary.get("email", "")).strip().lower()
        if not sub or not email:
            raise OAuthError("incomplete_profile", "GitHub não retornou id/email")

        raw_name = user_data.get("name") or user_data.get("login")
        return OAuthUserInfo(
            provider=self.slug,
            subject=sub,
            email=email,
            email_verified=True,
            full_name=str(raw_name).strip() if isinstance(raw_name, str) and raw_name else None,
        )


class GenericOidcAdapter:
    slug = "oidc"

    def __init__(
        self,
        *,
        issuer: str,
        client_id: str,
        client_secret: str,
        display_name: str,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.name = display_name.strip() or "SSO"

    async def _discovery(self) -> dict[str, Any]:
        url = f"{self.issuer}/.well-known/openid-configuration"
        key = f"oauth:oidc:discovery:{hashlib.sha256(url.encode()).hexdigest()[:16]}"
        return await _fetch_cached_json(url, cache_key=key)

    async def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        nonce: str,
    ) -> str:
        meta = await self._discovery()
        auth_endpoint = str(meta["authorization_endpoint"])
        qs = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{auth_endpoint}?{qs}"

    async def fetch_user_info(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        nonce: str,
    ) -> OAuthUserInfo:
        meta = await self._discovery()
        token_endpoint = str(meta["token_endpoint"])
        jwks_uri = str(meta["jwks_uri"])
        issuer = str(meta.get("issuer") or self.issuer)

        async with httpx.AsyncClient(timeout=settings.oauth_timeout_seconds) as client:
            resp = await client.post(
                token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code_verifier": code_verifier,
                },
                headers={"Accept": "application/json"},
            )
        if resp.status_code != 200:
            raise OAuthError("token_exchange_failed", "falha ao trocar código no provedor OIDC")
        token_data = cast(dict[str, Any], resp.json())
        id_token = token_data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OAuthError("missing_id_token", "provedor OIDC não retornou id_token")

        jwks_key = f"oauth:oidc:jwks:{hashlib.sha256(jwks_uri.encode()).hexdigest()[:16]}"
        jwks = await _fetch_cached_json(jwks_uri, cache_key=jwks_key)
        claims = verify_id_token_jws(
            id_token,
            jwks=jwks,
            expected_issuer=issuer,
            expected_audience=self.client_id,
            expected_nonce=nonce,
        )
        sub = str(claims.get("sub", "")).strip()
        email = str(claims.get("email", "")).strip().lower()
        if not sub or not email:
            raise OAuthError("incomplete_profile", "provedor OIDC não retornou sub/email")
        return OAuthUserInfo(
            provider=self.slug,
            subject=sub,
            email=email,
            email_verified=bool(claims.get("email_verified", False)),
            full_name=str(claims["name"]).strip() if isinstance(claims.get("name"), str) else None,
        )


def list_enabled_adapters() -> list[OAuthAdapter]:
    adapters: list[OAuthAdapter] = []
    if settings.oauth_google_client_id and settings.oauth_google_client_secret:
        adapters.append(
            GoogleOAuthAdapter(
                client_id=settings.oauth_google_client_id,
                client_secret=settings.oauth_google_client_secret,
            )
        )
    if settings.oauth_github_client_id and settings.oauth_github_client_secret:
        adapters.append(
            GitHubOAuthAdapter(
                client_id=settings.oauth_github_client_id,
                client_secret=settings.oauth_github_client_secret,
            )
        )
    if (
        settings.oauth_oidc_issuer
        and settings.oauth_oidc_client_id
        and settings.oauth_oidc_client_secret
    ):
        adapters.append(
            GenericOidcAdapter(
                issuer=settings.oauth_oidc_issuer,
                client_id=settings.oauth_oidc_client_id,
                client_secret=settings.oauth_oidc_client_secret,
                display_name=settings.oauth_oidc_display_name,
            )
        )
    return adapters


def list_enabled_oauth_providers() -> list[OAuthProviderInfo]:
    return [OAuthProviderInfo(slug=a.slug, name=a.name) for a in list_enabled_adapters()]


def get_oauth_adapter(provider: str) -> OAuthAdapter | None:
    norm = provider.strip().lower()
    for adapter in list_enabled_adapters():
        if adapter.slug == norm:
            return adapter
    return None
