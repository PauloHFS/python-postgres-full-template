"""Testes unitários de API Keys, Storage S3/R2 SigV4 e hardening de sessão/auditoria (AD-008)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import cli
from app.api import deps
from app.core import storage as storage_mod
from app.core.config import Settings
from app.core.security import generate_api_key, hash_api_key
from app.core.storage import (
    S3SigV4Storage,
    StorageNotConfiguredError,
    build_object_key,
    sanitize_filename,
)
from app.jobs.tasks.storage import delete_storage_object
from app.permissions import Action, Actor, OrgRole, Resource, Role, can
from app.services.api_keys import normalize_scopes
from app.services.files import _validate_upload_constraints  # pyright: ignore[reportPrivateUsage]


def test_generate_api_key_format_and_hash() -> None:
    raw, prefix, digest = generate_api_key("acme")
    assert raw.startswith("acme_sk_")
    assert raw.startswith(prefix)
    assert len(digest) == 64
    assert hash_api_key(raw) == digest


def test_normalize_scopes_validates_and_deduplicates() -> None:
    assert normalize_scopes(["files:read", "FILES:READ", "org:read"]) == [
        "files:read",
        "org:read",
    ]
    with pytest.raises(HTTPException) as empty_exc:
        normalize_scopes(["   "])
    assert empty_exc.value.status_code == 422

    with pytest.raises(HTTPException) as bad_exc:
        normalize_scopes(["root:all"])
    assert bad_exc.value.status_code == 422


def test_abac_rules_for_api_keys_and_files() -> None:
    org_a = uuid4()
    org_b = uuid4()
    uid = uuid4()
    owner = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.OWNER)
    org_admin = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.ADMIN)
    member = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.MEMBER)

    assert can(owner, Action.CREATE, Resource.API_KEY, {"org_id": org_a})
    assert can(org_admin, Action.DELETE, Resource.API_KEY, {"org_id": org_a})
    assert not can(member, Action.CREATE, Resource.API_KEY, {"org_id": org_a})
    assert not can(owner, Action.LIST, Resource.API_KEY, {"org_id": org_b})

    assert can(member, Action.CREATE, Resource.FILE, {"org_id": org_a})
    assert can(member, Action.READ, Resource.FILE, {"org_id": org_a})
    assert not can(member, Action.READ, Resource.FILE, {"org_id": org_b})


def test_require_api_key_scope_enforces_only_when_bearer_state_present() -> None:
    req_cookie = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    deps.require_api_key_scope(req_cookie, "files:write")

    req_key = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    req_key.state.api_key_scopes = frozenset({"files:read"})
    deps.require_api_key_scope(req_key, "files:read")

    with pytest.raises(HTTPException) as exc:
        deps.require_api_key_scope(req_key, "files:write")
    assert exc.value.status_code == 403


def test_s3_sigv4_presign_put_and_get_are_deterministic_and_sanitized() -> None:
    assert sanitize_filename("../../etc/passwd?a=1") == "passwd_a_1"
    assert sanitize_filename("...") == "file"

    org_id = uuid4()
    file_id = uuid4()
    key = build_object_key(org_id, file_id, "../relatório final (v1).pdf")
    assert key == f"orgs/{org_id}/{file_id}/relat_rio_final_v1_.pdf"

    client = S3SigV4Storage(
        endpoint_url="https://123456.r2.cloudflarestorage.com",
        bucket="meu-bucket",
        region="auto",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="secret-key-example",
        default_ttl_s=300,
    )
    fixed_now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)

    url1, headers1 = client.presign_put(key, content_type="application/pdf", now=fixed_now)
    url2, headers2 = client.presign_put(key, content_type="application/pdf", now=fixed_now)
    assert url1 == url2
    assert headers1 == {"Content-Type": "application/pdf"}
    assert headers2 == headers1

    parsed = urlsplit(url1)
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "123456.r2.cloudflarestorage.com"
    assert parsed.path == f"/meu-bucket/{key}"
    assert qs["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert qs["X-Amz-SignedHeaders"] == ["content-type;host"]
    assert qs["X-Amz-Expires"] == ["300"]
    assert len(qs["X-Amz-Signature"][0]) == 64

    get_url = client.presign_get(key, download_filename="doc.pdf", now=fixed_now)
    get_qs = parse_qs(urlsplit(get_url).query)
    assert get_qs["response-content-disposition"] == ['attachment; filename="doc.pdf"']


def test_storage_not_configured_raises_when_s3_vars_missing() -> None:
    cfg = Settings(s3_endpoint_url=None, s3_bucket=None)
    assert cfg.s3_configured is False
    with pytest.raises(StorageNotConfiguredError):
        S3SigV4Storage.from_settings(cfg)


def test_validate_upload_constraints() -> None:
    assert (
        _validate_upload_constraints(content_type="application/pdf; charset=utf-8", size_bytes=10)
        == "application/pdf"
    )
    with pytest.raises(HTTPException) as bad_type:
        _validate_upload_constraints(content_type="application/x-msdownload", size_bytes=10)
    assert bad_type.value.status_code == 422

    with pytest.raises(HTTPException) as too_big:
        _validate_upload_constraints(content_type="application/pdf", size_bytes=10**9)
    assert too_big.value.status_code == 422


async def test_delete_storage_object_task_skips_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise() -> Any:
        raise StorageNotConfiguredError("not configured")

    monkeypatch.setattr("app.jobs.tasks.storage.get_storage", _raise)
    monkeypatch.setattr(storage_mod, "get_storage", _raise)
    res = await delete_storage_object.func(None, "orgs/1/2/a.pdf")
    assert res == {"status": "skipped", "object_key": "orgs/1/2/a.pdf"}


def test_session_lookup_omits_secrets_and_touch_uses_skip_locked() -> None:
    sql_without_has_password_flag = deps._SESSION_LOOKUP_SQL.replace(  # pyright: ignore[reportPrivateUsage]
        "(p.password_hash IS NOT NULL) AS has_password", ""
    )
    assert "password_hash" not in sql_without_has_password_flag
    assert "totp_secret_enc" not in deps._SESSION_LOOKUP_SQL  # pyright: ignore[reportPrivateUsage]
    assert "FOR UPDATE SKIP LOCKED" in deps._TOUCH_SESSION_SQL  # pyright: ignore[reportPrivateUsage]


async def test_prune_audit_logs_dry_run_and_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class _FakeCursor:
        def __init__(self, *, scalar: int = 0, rowcount: int = 0) -> None:
            self._scalar = scalar
            self.rowcount = rowcount

        def scalar_one(self) -> int:
            return self._scalar

    class _FakeTx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_args: Any) -> None:
            return None

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        def begin(self) -> _FakeTx:
            return _FakeTx()

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeCursor:
            sql = str(stmt)
            calls.append(params or {})
            if "SELECT COUNT(*)" in sql:
                return _FakeCursor(scalar=12)
            return _FakeCursor(rowcount=5 if len(calls) == 2 else 2)

    monkeypatch.setattr(cli.db_session, "SessionLocal", _FakeSession)

    dry = await cli.prune_audit_logs(days=90, dry_run=True)
    assert dry == {"matched": 12, "deleted": 0}

    real = await cli.prune_audit_logs(days=90, dry_run=False, batch_size=5, max_batches=10)
    assert real == {"matched": 7, "deleted": 7}
