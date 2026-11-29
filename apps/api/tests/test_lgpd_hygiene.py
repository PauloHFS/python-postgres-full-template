"""Testes unitários de higiene LGPD (logs, Sentry/Rustrak, DLQ, auditoria e retenção)."""

from __future__ import annotations

from typing import Any, cast

from app.core.audit import sanitize_audit_metadata
from app.core.logging import redact_pii
from app.core.observability import scrub_sentry_event
from app.core.retention import CLEANUP_QUERIES
from app.jobs.app import app as jobs_app
from app.jobs.app import sanitize_dead_letter_kwargs
from app.jobs.tasks import retention as retention_tasks


def test_redact_pii_masks_sensitive_keys_and_preserves_fingerprints() -> None:
    event: dict[str, Any] = {
        "event": "auth.login",
        "email": "alice@example.com",
        "email_fp": "abc123def456",
        "password": "secret",
        "nested": {"token": "raw-tok", "ok": "visible"},
    }
    out = redact_pii(None, "info", event)
    assert out["email"] == "[REDACTED]"
    assert out["password"] == "[REDACTED]"
    assert out["email_fp"] == "abc123def456"
    assert out["nested"] == {"token": "[REDACTED]", "ok": "visible"}


def test_scrub_sentry_event_removes_pii_headers_and_user_fields() -> None:
    event: dict[str, Any] = {
        "request": {
            "headers": {"Cookie": "session=abc", "Authorization": "Bearer xyz", "Host": "app"},
            "data": {"email": "alice@example.com", "password": "123", "slug": "acme"},
        },
        "user": {"id": "u-1", "email": "alice@example.com", "ip_address": "1.2.3.4"},
        "extra": {"token": "tok-1"},
    }
    cleaned = scrub_sentry_event(event, None)
    assert cleaned["request"]["headers"]["Cookie"] == "[REDACTED]"
    assert cleaned["request"]["headers"]["Authorization"] == "[REDACTED]"
    assert cleaned["request"]["headers"]["Host"] == "app"
    assert cleaned["request"]["data"] == {
        "email": "[REDACTED]",
        "password": "[REDACTED]",
        "slug": "acme",
    }
    assert cleaned["user"] == {"id": "u-1"}
    assert cleaned["extra"] == {"token": "[REDACTED]"}


def test_sanitize_dead_letter_kwargs_fingerprints_recipient_and_redacts_body() -> None:
    cleaned = sanitize_dead_letter_kwargs(
        {
            "to": "alice@example.com",
            "subject": "Redefinição de senha",
            "text": "link https://app/reset?token=secret",
            "html": "<p>secret</p>",
            "attempts": 3,
        }
    )
    assert str(cleaned["to"]).startswith("fp:")
    assert "alice@example.com" not in str(cleaned["to"])
    assert cleaned["text"] == "[REDACTED]"
    assert cleaned["html"] == "[REDACTED]"
    assert cleaned["attempts"] == 3


def test_sanitize_audit_metadata_never_keeps_raw_pii() -> None:
    cleaned = sanitize_audit_metadata({"fields": ["full_name"], "email": "a@b.com"})
    assert cleaned == {"fields": ["full_name"], "email": "[REDACTED]"}


def test_retention_queries_cover_all_ephemeral_tables_and_periodic_task_is_registered() -> None:
    labels = {label for label, _sql in CLEANUP_QUERIES}
    assert {
        "kv_cache",
        "rate_limits",
        "job_rate_limits",
        "dead_letters_resolved",
        "dead_letters_stale_pending",
        "totp_recovery_codes",
        "sessions",
        "auth_tokens",
        "procrastinate_jobs",
    }.issubset(labels)
    assert retention_tasks.cleanup_expired_records.name == "retention.cleanup"
    assert "app.jobs.tasks.retention" in jobs_app.import_paths
    periodic_tasks = cast(
        dict[tuple[str, str], Any],
        getattr(jobs_app.periodic_registry, "periodic_tasks"),  # noqa: B009
    )
    assert ("retention.cleanup", "") in periodic_tasks
