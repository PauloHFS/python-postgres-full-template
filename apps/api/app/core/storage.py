"""Cliente S3 / Cloudflare R2 via Presigned URLs com AWS SigV4 puro (sem boto3).

Usa apenas stdlib (`hmac`, `hashlib`, `urllib.parse`, `http.client`) para gerar
URLs assinadas de upload (`PUT`) e download (`GET`) diretos do browser/mobile
para o bucket, além de `HEAD` e `DELETE` assíncronos via `asyncio.to_thread`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import http.client
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

from app.core.config import Settings, get_settings

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class StorageNotConfiguredError(RuntimeError):
    """Levantada quando endpoints de storage são chamados sem S3/R2 configurado."""


class StorageRequestError(RuntimeError):
    """Falha HTTP ou de transporte ao consultar o endpoint S3/R2."""


@dataclass(frozen=True, slots=True)
class ObjectMetadata:
    content_length: int
    content_type: str | None
    etag: str | None


def sanitize_filename(filename: str) -> str:
    """Normaliza nome de arquivo para compor a `object_key` com segurança."""
    base = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    return cleaned[:120] or "file"


def build_object_key(org_id: UUID, file_id: UUID, filename: str) -> str:
    """Gera chave determinística particionada por organização."""
    return f"orgs/{org_id}/{file_id}/{sanitize_filename(filename)}"


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _encode_s3_path(path: str) -> str:
    return "/".join(quote(seg, safe="-_.~") for seg in path.split("/"))


class S3SigV4Storage:
    """Cliente path-style compatível com AWS S3, Cloudflare R2 e MinIO."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        default_ttl_s: int = 300,
        timeout_s: float = 10.0,
    ) -> None:
        parsed = urlsplit(endpoint_url.strip().rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("S3_ENDPOINT_URL inválida (use http:// ou https://)")
        self.scheme = parsed.scheme
        self.hostname = parsed.hostname
        self.port = parsed.port
        self.netloc = parsed.netloc
        self.base_path = parsed.path.rstrip("/")
        self.bucket = bucket.strip()
        self.region = region.strip() or "auto"
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.default_ttl_s = default_ttl_s
        self.timeout_s = timeout_s

    def _canonical_uri(self, object_key: str) -> str:
        raw_path = f"{self.base_path}/{self.bucket}/{object_key.lstrip('/')}"
        encoded = _encode_s3_path(raw_path)
        return encoded if encoded.startswith("/") else "/" + encoded

    def _presign(
        self,
        method: str,
        object_key: str,
        *,
        expires_s: int | None = None,
        signed_headers: dict[str, str] | None = None,
        extra_query: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> str:
        ttl = self.default_ttl_s if expires_s is None else expires_s
        ts = (now or datetime.now(UTC)).astimezone(UTC)
        amz_date = ts.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = ts.strftime("%Y%m%d")
        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"

        headers_map: dict[str, str] = {"host": self.netloc}
        for k, v in (signed_headers or {}).items():
            headers_map[k.lower()] = v.strip()
        sorted_header_keys = sorted(headers_map)
        canonical_headers = "".join(f"{k}:{headers_map[k]}\n" for k in sorted_header_keys)
        signed_headers_str = ";".join(sorted_header_keys)

        query_params: dict[str, str] = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key_id}/{credential_scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(ttl),
            "X-Amz-SignedHeaders": signed_headers_str,
        }
        if extra_query:
            query_params.update(extra_query)

        canonical_query = urlencode(sorted(query_params.items()), quote_via=quote)
        canonical_uri = self._canonical_uri(object_key)
        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers_str,
                "UNSIGNED-PAYLOAD",
            ]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                _sha256_hex(canonical_request.encode("utf-8")),
            ]
        )
        key = _signing_key(self.secret_access_key, date_stamp, self.region)
        signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{self.scheme}://{self.netloc}{canonical_uri}?{canonical_query}&X-Amz-Signature={signature}"

    def presign_put(
        self,
        object_key: str,
        *,
        content_type: str,
        content_length: int | None = None,
        expires_s: int | None = None,
        now: datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Gera URL assinada para `PUT` direto do cliente ao S3/R2."""
        client_headers: dict[str, str] = {"Content-Type": content_type}
        signed_headers = dict(client_headers)
        if content_length is not None:
            signed_headers["Content-Length"] = str(content_length)
        url = self._presign(
            "PUT",
            object_key,
            expires_s=expires_s,
            signed_headers=signed_headers,
            now=now,
        )
        return url, client_headers

    def presign_get(
        self,
        object_key: str,
        *,
        expires_s: int | None = None,
        download_filename: str | None = None,
        now: datetime | None = None,
    ) -> str:
        """Gera URL assinada para `GET` direto do cliente ao S3/R2."""
        extra_query: dict[str, str] | None = None
        if download_filename:
            safe = sanitize_filename(download_filename)
            extra_query = {"response-content-disposition": f'attachment; filename="{safe}"'}
        return self._presign(
            "GET", object_key, expires_s=expires_s, extra_query=extra_query, now=now
        )

    def _signed_headers_request(
        self, method: str, object_key: str, *, now: datetime | None = None
    ) -> tuple[str, dict[str, str]]:
        ts = (now or datetime.now(UTC)).astimezone(UTC)
        amz_date = ts.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = ts.strftime("%Y%m%d")
        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        payload_hash = _sha256_hex(b"")
        headers_map = {
            "host": self.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        sorted_keys = sorted(headers_map)
        canonical_headers = "".join(f"{k}:{headers_map[k]}\n" for k in sorted_keys)
        signed_headers_str = ";".join(sorted_keys)
        canonical_uri = self._canonical_uri(object_key)
        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                "",
                canonical_headers,
                signed_headers_str,
                payload_hash,
            ]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                _sha256_hex(canonical_request.encode("utf-8")),
            ]
        )
        key = _signing_key(self.secret_access_key, date_stamp, self.region)
        signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers_str}, Signature={signature}"
        )
        req_headers = {
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": auth_header,
        }
        return canonical_uri, req_headers

    def _request_sync(self, method: str, object_key: str) -> tuple[int, dict[str, str]]:
        path, headers = self._signed_headers_request(method, object_key)
        conn: http.client.HTTPConnection
        if self.scheme == "https":
            conn = http.client.HTTPSConnection(self.hostname, self.port, timeout=self.timeout_s)
        else:
            conn = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout_s)
        try:
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers
        except OSError as exc:
            raise StorageRequestError(f"erro ao comunicar com storage: {exc}") from exc
        finally:
            conn.close()

    async def head_object(self, object_key: str) -> ObjectMetadata | None:
        status_code, headers = await asyncio.to_thread(self._request_sync, "HEAD", object_key)
        if status_code == 404:
            return None
        if status_code >= 400:
            raise StorageRequestError(f"HEAD retornou HTTP {status_code}")
        raw_len = headers.get("content-length", "0")
        return ObjectMetadata(
            content_length=int(raw_len) if raw_len.isdigit() else 0,
            content_type=headers.get("content-type"),
            etag=headers.get("etag"),
        )

    async def delete_object(self, object_key: str) -> bool:
        status_code, _headers = await asyncio.to_thread(self._request_sync, "DELETE", object_key)
        if status_code in {200, 204, 404}:
            return True
        raise StorageRequestError(f"DELETE retornou HTTP {status_code}")

    @classmethod
    def from_settings(cls, cfg: Settings) -> S3SigV4Storage:
        if not cfg.s3_configured:
            raise StorageNotConfiguredError("object storage is not configured")
        assert cfg.s3_endpoint_url is not None
        assert cfg.s3_bucket is not None
        assert cfg.s3_access_key_id is not None
        assert cfg.s3_secret_access_key is not None
        return cls(
            endpoint_url=cfg.s3_endpoint_url,
            bucket=cfg.s3_bucket,
            region=cfg.s3_region,
            access_key_id=cfg.s3_access_key_id,
            secret_access_key=cfg.s3_secret_access_key,
            default_ttl_s=cfg.s3_presign_ttl_seconds,
        )


@lru_cache(maxsize=1)
def get_storage() -> S3SigV4Storage:
    return S3SigV4Storage.from_settings(get_settings())
