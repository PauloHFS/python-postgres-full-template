"""Testes unitários de higiene LGPD (logs, Sentry/Rustrak, DLQ, auditoria e retenção)."""

from __future__ import annotations

import io
import logging
import sys
from typing import Any, cast

from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from procrastinate.job_context import JobContext, JobResult
from procrastinate.jobs import Job, Status
from procrastinate.worker import Worker

from app.core.audit import sanitize_audit_metadata
from app.core.logging import redact_pii, sanitize_log_attributes
from app.core.observability import build_otel_log_handler, scrub_sentry_event
from app.core.retention import CLEANUP_QUERIES, run_retention_cleanup
from app.jobs.app import app as jobs_app
from app.jobs.app import sanitize_dead_letter_kwargs
from app.jobs.log_redaction import (
    ProcrastinateLogRedactionFilter,
    sanitize_procrastinate_message,
)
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
        "stored_files_stale_pending",
    }.issubset(labels)
    assert retention_tasks.cleanup_expired_records.name == "retention.cleanup"
    assert "app.jobs.tasks.retention" in jobs_app.import_paths
    periodic_tasks = cast(
        dict[tuple[str, str], Any],
        getattr(jobs_app.periodic_registry, "periodic_tasks"),  # noqa: B009
    )
    assert ("retention.cleanup", "") in periodic_tasks
    for _label, sql in CLEANUP_QUERIES:
        assert "ctid IN" in sql
        assert "LIMIT :batch_size" in sql


async def test_retention_cleanup_batches_and_isolates_table_failures() -> None:
    class _FakeCursor:
        def __init__(self, rowcount: int) -> None:
            self.rowcount = rowcount

    class _FakeSession:
        def __init__(self) -> None:
            self.commits = 0
            self.rollbacks = 0
            self.calls: dict[str, int] = {}

        async def execute(self, stmt: Any, params: dict[str, Any]) -> _FakeCursor:
            assert params == {"batch_size": 10}
            sql = str(stmt)
            if "DELETE FROM kv_cache" in sql:
                n = self.calls.get("kv_cache", 0) + 1
                self.calls["kv_cache"] = n
                return _FakeCursor(10 if n == 1 else 3)
            if "DELETE FROM rate_limits" in sql:
                raise RuntimeError("lock timeout simulado")
            return _FakeCursor(0)

        async def commit(self) -> None:
            self.commits += 1

        async def rollback(self) -> None:
            self.rollbacks += 1

    fake = _FakeSession()
    removed = await run_retention_cleanup(fake, batch_size=10, max_batches=5)  # type: ignore[arg-type]

    assert removed["kv_cache"] == 13
    assert removed["rate_limits"] == 0
    assert removed["sessions"] == 0
    assert fake.rollbacks == 1
    # kv_cache (2 batches) + 1 batch por tabela restante (exceto rate_limits que falhou)
    assert fake.commits == 2 + (len(removed) - 2)


def test_procrastinate_job_call_string_and_log_context_redact_pii_preserving_task_kwargs() -> None:
    trace_ctx: dict[str, Any] = {
        "traceparent": "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01"
    }
    task_kwargs: dict[str, Any] = {
        "to": "user@example.com",
        "subject": "Seu código de acesso: 597782",
        "text": "Seu código de acesso único é 597782 (não compartilhe)",
        "html": "<p>597782</p>",
        "trace_context": trace_ctx,
    }
    job = Job(
        id=5,
        status=Status.DOING.value,
        queue="email",
        lock=None,
        queueing_lock=None,
        task_name="email.send",
        task_kwargs=task_kwargs,
        attempts=0,
    )

    call_str = job.call_string
    assert "email.send[5](" in call_str
    assert "user@example.com" not in call_str
    assert "597782" not in call_str
    assert "não compartilhe" not in call_str
    assert "to='[REDACTED]'" in call_str
    assert "subject='[REDACTED]'" in call_str
    assert "text='[REDACTED]'" in call_str
    assert "html='[REDACTED]'" in call_str
    assert "trace_context=" in call_str

    ctx = job.log_context()
    assert ctx["id"] == 5
    assert ctx["task_name"] == "email.send"
    assert ctx["queue"] == "email"
    assert ctx["call_string"] == call_str
    assert ctx["task_kwargs"] == {
        "to": "[REDACTED]",
        "subject": "[REDACTED]",
        "text": "[REDACTED]",
        "html": "[REDACTED]",
        "trace_context": trace_ctx,
    }

    # `task_kwargs` reais continuam intactos para execução e DLQ replay
    assert job.task_kwargs["to"] == "user@example.com"
    assert job.task_kwargs["text"] == "Seu código de acesso único é 597782 (não compartilhe)"


def test_procrastinate_non_sensitive_job_kwargs_remain_visible() -> None:
    webhook_job = Job(
        id=19,
        status=Status.DOING.value,
        queue="billing",
        lock=None,
        queueing_lock=None,
        task_name="billing.process_webhook",
        task_kwargs={"webhook_event_id": "550e8400-e29b-41d4-a716-446655440000"},
    )
    storage_job = Job(
        id=20,
        status=Status.DOING.value,
        queue="storage",
        lock=None,
        queueing_lock=None,
        task_name="storage.delete_object",
        task_kwargs={"object_key": "orgs/1/files/laudo-maria-silva.pdf"},
    )

    assert "550e8400-e29b-41d4-a716-446655440000" in webhook_job.call_string
    assert "laudo-maria-silva.pdf" not in storage_job.call_string
    assert "object_key='[REDACTED]'" in storage_job.call_string


def _make_sensitive_email_job() -> Job:
    return Job(
        id=5,
        status=Status.DOING.value,
        queue="email",
        lock=None,
        queueing_lock=None,
        task_name="email.send",
        task_kwargs={
            "to": ["user@example.com", "other@example.com"],
            "subject": "Código 597782",
            "text": "Seu código de acesso único é 597782",
            "trace_context": {
                "traceparent": "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01"
            },
        },
        attempts=0,
    )


def _assert_otel_worker_logs(
    exporter: InMemoryLogRecordExporter,
    expected_trace_id: str,
) -> None:
    records = exporter.get_finished_logs()
    assert len(records) == 2
    for rec in records:
        body = str(rec.log_record.body or "")
        attrs = dict(rec.log_record.attributes or {})
        assert "user@example.com" not in body
        assert "other@example.com" not in body
        assert "597782" not in body
        assert "user@example.com" not in repr(attrs)
        assert "597782" not in repr(attrs)
        assert "email.send[5]" in body
        assert expected_trace_id in body

    outcome_rec = records[1].log_record
    assert "Success" in str(outcome_rec.body)
    assert "1.817 s" in str(outcome_rec.body)
    assert "'recipient_count': 2" in str(outcome_rec.body)
    outcome_attrs = dict(outcome_rec.attributes or {})
    assert outcome_attrs["action"] == "job_success"
    assert outcome_attrs["result"] == {"recipient_count": 2, "status": "sent"}


def test_procrastinate_worker_logs_redact_pii_in_stderr_and_otel_without_losing_metadata() -> None:
    exporter = InMemoryLogRecordExporter()
    log_provider = LoggerProvider()
    log_provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    otel_handler = build_otel_log_handler(log_provider, logging.INFO)

    span_exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))

    captured_stream = io.StringIO()
    root = logging.getLogger()
    capture_handler = logging.StreamHandler(captured_stream)
    for h in root.handlers:
        if type(h) is logging.StreamHandler:
            capture_handler.setFormatter(h.formatter)
            for flt in h.filters:
                capture_handler.addFilter(flt)
            break
    root.addHandler(capture_handler)
    root.addHandler(otel_handler)
    try:
        worker = Worker(app=jobs_app, name="test-worker")
        worker_any = cast(Any, worker)
        job = _make_sensitive_email_job()
        ctx = JobContext(
            app=jobs_app,
            worker_name="test-worker",
            job=job,
            start_timestamp=100.0,
            abort_reason=lambda: None,
        )
        job_result = JobResult(
            start_timestamp=100.0,
            end_timestamp=101.817,
            result={"recipient_count": 2, "status": "sent"},
        )
        with tracer_provider.get_tracer("test.worker").start_as_current_span("email.send") as span:
            expected_trace_id = format(span.get_span_context().trace_id, "032x")
            worker.logger.info(
                f"Starting job {job.call_string}",
                extra=worker_any._log_extra(context=ctx, action="start_job", job_result=job_result),
            )
            worker_any._log_job_outcome(
                status=Status.SUCCEEDED,
                context=ctx,
                job_result=job_result,
                job_retry=None,
            )
    finally:
        root.removeHandler(otel_handler)
        root.removeHandler(capture_handler)
        log_provider.shutdown()
        tracer_provider.shutdown()

    stderr = captured_stream.getvalue()
    for secret in ("user@example.com", "other@example.com", "597782", "Seu código"):
        assert secret not in stderr
    assert "email.send[5]" in stderr
    assert "Success" in stderr
    assert "1.817 s" in stderr
    assert "recipient_count" in stderr
    _assert_otel_worker_logs(exporter, expected_trace_id)


def test_procrastinate_log_redaction_filter_handles_raw_strings_quotes_and_extra_attrs() -> None:
    raw_msg = (
        "Job email.send[5](to='user@example.com', "
        "text=\"Seu código (597782),\\nuse 'agora'!\", "
        "subject='Assunto confidencial', token='tok-secret', code='597782', "
        "password='pw', user_email='alice@example.com', "
        "meta={'reset_token': 'rt-1', 'attempt': 1}, "
        "trace_context={'traceparent': '00-1234567890abcdef1234567890abcdef-1234567890abcdef-01'}) "
        "ended with status: Success, lasted 1.817 s - "
        "Result: {'recipient_count': 1, 'status': 'sent'}"
    )
    sanitized = sanitize_procrastinate_message(raw_msg)
    assert "user@example.com" not in sanitized
    assert "alice@example.com" not in sanitized
    assert "597782" not in sanitized
    assert "Assunto confidencial" not in sanitized
    assert "tok-secret" not in sanitized
    assert "'pw'" not in sanitized
    assert "rt-1" not in sanitized
    assert "email.send[5](" in sanitized
    assert "meta='[REDACTED]'" in sanitized
    assert (
        "trace_context={'traceparent': '00-1234567890abcdef1234567890abcdef-1234567890abcdef-01'}"
        in sanitized
    )
    assert (
        "ended with status: Success, lasted 1.817 s - Result: {'recipient_count': 1, 'status': 'sent'}"
        in sanitized
    )

    # Caso com parêntese não fechado (truncamento) não vaza kwargs
    truncated = "Job email.send[9](to='user@example.com', text='597782"
    assert "user@example.com" not in sanitize_procrastinate_message(truncated)
    assert "597782" not in sanitize_procrastinate_message(truncated)

    # Result com PII também é redigido
    pii_result = "Job test.task[1](x=1) ended with status: Success - Result: {'email': 'a@b.com', 'status': 'ok'}"
    cleaned_result = sanitize_procrastinate_message(pii_result)
    assert "a@b.com" not in cleaned_result
    assert "'[REDACTED]'" in cleaned_result
    assert "'status': 'ok'" in cleaned_result

    # Filtro em LogRecord com args e extra dict
    record = logging.LogRecord(
        name="procrastinate.worker.custom",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Starting job %s",
        args=("email.send[7](to='bob@example.com', code='999888', password='p')",),
        exc_info=None,
    )
    job_extra: dict[str, Any] = {
        "id": 7,
        "task_name": "email.send",
        "task_kwargs": {"to": "bob@example.com", "code": "999888", "password": "p"},
        "call_string": "email.send[7](to='bob@example.com', code='999888', password='p')",
    }
    record.__dict__["job"] = job_extra
    record.__dict__["jobs"] = [dict(job_extra)]
    record.__dict__["kwargs"] = {"task_kwargs": {"otp_code": "999888"}}

    log_filter = ProcrastinateLogRedactionFilter()
    assert log_filter.filter(record) is True
    rendered = record.getMessage()
    assert "bob@example.com" not in rendered
    assert "999888" not in rendered
    assert "email.send[7](" in rendered
    redacted_job = record.__dict__["job"]
    redacted_jobs = record.__dict__["jobs"]
    assert redacted_job["task_kwargs"] == {
        "to": "[REDACTED]",
        "code": "[REDACTED]",
        "password": "[REDACTED]",
    }
    assert "bob@example.com" not in str(redacted_job["call_string"])
    assert redacted_jobs[0]["task_kwargs"]["to"] == "[REDACTED]"
    assert record.__dict__["kwargs"] == "[REDACTED]"


def test_non_procrastinate_error_code_attribute_is_not_redacted() -> None:
    event: dict[str, Any] = {
        "event": "oauth.callback.failed",
        "provider": "google",
        "code": "oauth_state_mismatch",
    }
    out = redact_pii(None, "warning", event)
    assert out["code"] == "oauth_state_mismatch"

    attrs = sanitize_log_attributes({"provider": "google", "code": "oauth_state_mismatch"})
    assert attrs == {"provider": "google", "code": "oauth_state_mismatch"}


def test_procrastinate_redacts_api_key_names_and_scalar_results() -> None:
    job = Job(
        id=11,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="billing.sync",
        task_kwargs={
            "api_key": "sk_live_secret_123",
            "first_name": "Maria",
            "last_name": "Silva",
            "webhook_event_id": "evt_sync_1",
        },
    )
    call_str = job.call_string
    assert "sk_live_secret_123" not in call_str
    assert "Maria" not in call_str
    assert "Silva" not in call_str
    assert "evt_sync_1" in call_str
    assert "api_key='[REDACTED]'" in call_str
    assert "first_name='[REDACTED]'" in call_str
    assert "last_name='[REDACTED]'" in call_str

    scalar_str_res = "Job otp.gen[1](x=1) ended with status: Success - Result: '597782'"
    assert sanitize_procrastinate_message(scalar_str_res) == (
        "Job otp.gen[1](x='[REDACTED]') ended with status: Success - Result: '[REDACTED]'"
    )
    scalar_int_res = "Job otp.gen[2](x=1) ended with status: Success - Result: 597782"
    assert sanitize_procrastinate_message(scalar_int_res) == (
        "Job otp.gen[2](x='[REDACTED]') ended with status: Success - Result: '[REDACTED]'"
    )

    list_res = (
        "Job otp.gen[3](x=1) ended with status: Success - Result: ['usuario@example.com', '597782']"
    )
    assert sanitize_procrastinate_message(list_res) == (
        "Job otp.gen[3](x='[REDACTED]') ended with status: Success - Result: "
        "['[REDACTED]', '[REDACTED]']"
    )
    tuple_res = "Job otp.gen[4](x=1) ended with status: Success - Result: ('usuario@example.com',)"
    assert sanitize_procrastinate_message(tuple_res) == (
        "Job otp.gen[4](x='[REDACTED]') ended with status: Success - Result: ('[REDACTED]',)"
    )

    attrs = sanitize_log_attributes(
        {
            "api_key": "sk_live_secret_123",
            "first_name": "Maria",
            "last_name": "Silva",
            "result": "597782",
        },
        logger_name="procrastinate.worker",
    )
    assert attrs == {
        "api_key": "[REDACTED]",
        "first_name": "[REDACTED]",
        "last_name": "[REDACTED]",
        "result": "[REDACTED]",
    }
    list_attrs = sanitize_log_attributes(
        {"result": ["usuario@example.com", {"email": "a@b.com", "status": "ok"}]},
        logger_name="procrastinate.worker",
    )
    assert list_attrs == {
        "result": ["[REDACTED]", {"email": "[REDACTED]", "status": "ok"}],
    }

    # Valor sensível sob chave genérica em task_kwargs e result mapping fora da allowlist
    generic_job = Job(
        id=12,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="custom.notify",
        task_kwargs={
            "customer": "alice@example.com",
            "otp_val": "597782",
            "webhook_event_id": "550e8400-e29b-41d4-a716-446655440000",
        },
    )
    assert "alice@example.com" not in generic_job.call_string
    assert "597782" not in generic_job.call_string
    assert "customer='[REDACTED]'" in generic_job.call_string
    assert "550e8400-e29b-41d4-a716-446655440000" in generic_job.call_string

    generic_result_msg = (
        "Job otp.gen[5](x=1) ended with status: Success - Result: "
        "{'value': '597782', 'status': 'ok'}"
    )
    assert sanitize_procrastinate_message(generic_result_msg) == (
        "Job otp.gen[5](x='[REDACTED]') ended with status: Success - Result: "
        "{'value': '[REDACTED]', 'status': 'ok'}"
    )


def test_procrastinate_redacts_tracebacks_phones_and_free_text() -> None:
    # Traceback com PII/segredo em exc_info e exc_text é sanitizado pelo filtro
    try:
        raise RuntimeError(
            "Falha ao enviar para alice@example.com com token=secret-tok-123 e "
            "email.send[9](to='alice@example.com', text='597782')"
        )
    except RuntimeError:
        exc_tuple = sys.exc_info()

    exc_record = logging.LogRecord(
        name="procrastinate.worker",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Job failed",
        args=(),
        exc_info=exc_tuple,
    )
    assert ProcrastinateLogRedactionFilter().filter(exc_record) is True
    assert exc_record.exc_info is None
    assert exc_record.exc_text is not None
    assert "alice@example.com" not in exc_record.exc_text
    assert "secret-tok-123" not in exc_record.exc_text
    assert "597782" not in exc_record.exc_text
    assert "email.send[9](" in exc_record.exc_text

    # Mensagem livre no logger Procrastinate + phone_number / E.164
    phone_job = Job(
        id=13,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="sms.notify",
        task_kwargs={"phone_number": "+5511999999999", "contact": "+5511988887777"},
    )
    assert "+5511999999999" not in phone_job.call_string
    assert "+5511988887777" not in phone_job.call_string
    assert "phone_number='[REDACTED]'" in phone_job.call_string
    assert "contact='[REDACTED]'" in phone_job.call_string

    free_record = logging.LogRecord(
        name="procrastinate.worker",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Destinatário: %s / tel %s",
        args=("alice@example.com", "+5511999999999"),
        exc_info=None,
    )
    assert ProcrastinateLogRedactionFilter().filter(free_record) is True
    assert free_record.getMessage() == "Destinatário: [REDACTED] / tel [REDACTED]"

    # `name`, resultado numérico em chave genérica e OTP em texto livre
    name_job = Job(
        id=14,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="email.welcome",
        task_kwargs={"name": "Maria"},
    )
    assert "Maria" not in name_job.call_string
    assert "name='[REDACTED]'" in name_job.call_string

    num_res = (
        "Job otp.gen[6](x=1) ended with status: Success - Result: "
        "{'value': 597782, 'recipient_count': 2}"
    )
    assert sanitize_procrastinate_message(num_res) == (
        "Job otp.gen[6](x='[REDACTED]') ended with status: Success - Result: "
        "{'value': '[REDACTED]', 'recipient_count': 2}"
    )

    otp_free = "Job email.send[15](x=1) OTP enviado: 597782 lasted 1.817 s"
    cleaned_otp_free = sanitize_procrastinate_message(otp_free)
    assert "597782" not in cleaned_otp_free
    assert "OTP enviado: [REDACTED]" in cleaned_otp_free
    assert "email.send[15](" in cleaned_otp_free
    assert "1.817 s" in cleaned_otp_free


def test_procrastinate_and_log_redact_camelcase_keys_and_embedded_otps() -> None:
    camel_job = Job(
        id=16,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="auth.sync",
        task_kwargs={
            "accessToken": "opaque-tok-xyz",
            "resetToken": "reset-tok-xyz",
            "firstName": "Ana",
            "note": "Seu código é 597782",
            "objectKey": "users/Ana/case.pdf",
            "webhookEventId": "evt-camel-2026",
        },
    )
    assert "opaque-tok-xyz" not in camel_job.call_string
    assert "reset-tok-xyz" not in camel_job.call_string
    assert "Ana" not in camel_job.call_string
    assert "597782" not in camel_job.call_string
    assert "accessToken='[REDACTED]'" in camel_job.call_string
    assert "resetToken='[REDACTED]'" in camel_job.call_string
    assert "firstName='[REDACTED]'" in camel_job.call_string
    assert "note='[REDACTED]'" in camel_job.call_string
    assert "objectKey='[REDACTED]'" in camel_job.call_string
    assert "evt-camel-2026" in camel_job.call_string

    attrs = sanitize_log_attributes(
        {"accessToken": "opaque-tok-xyz", "resetToken": "reset-tok-xyz", "userId": "u-1"},
        logger_name="auth",
    )
    assert attrs == {
        "accessToken": "[REDACTED]",
        "resetToken": "[REDACTED]",
        "userId": "u-1",
    }

    customer_job = Job(
        id=17,
        status=Status.DOING.value,
        queue="default",
        lock=None,
        queueing_lock=None,
        task_name="billing.invoice",
        task_kwargs={
            "customer": "Maria Silva",
            "customer_name": "Maria",
            "object_key": "users/Maria-Silva/case.pdf",
            "webhook_event_id": "evt_inv_17",
            "trace_context": {
                "traceparent": "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01",
                "baggage": "email=a@b.com",
            },
        },
    )
    assert "Maria" not in customer_job.call_string
    assert "case.pdf" not in customer_job.call_string
    assert "a@b.com" not in customer_job.call_string
    assert "customer='[REDACTED]'" in customer_job.call_string
    assert "customer_name='[REDACTED]'" in customer_job.call_string
    assert "object_key='[REDACTED]'" in customer_job.call_string
    assert "webhook_event_id='evt_inv_17'" in customer_job.call_string
    assert (
        "'traceparent': '00-1234567890abcdef1234567890abcdef-1234567890abcdef-01'"
        in customer_job.call_string
    )

    app_name_attrs = sanitize_log_attributes(
        {
            "customer_name": "Maria",
            "provider_name": "asaas",
            "object_key": "users/Maria-Silva/case.pdf",
        },
        logger_name="billing",
    )
    assert app_name_attrs == {
        "customer_name": "[REDACTED]",
        "provider_name": "asaas",
        "object_key": "[REDACTED]",
    }

    free_tok_msg = sanitize_procrastinate_message(
        "Falha ao processar job billing.invoice[17] com token=tok-secret-123"
    )
    assert "tok-secret-123" not in free_tok_msg
    assert "token='[REDACTED]'" in free_tok_msg


def test_procrastinate_fail_closed_for_unknown_kwargs_attrs_and_non_literal_results() -> None:
    class _UserRepr:
        def __repr__(self) -> str:
            return "User(name='Maria Silva')"

    non_literal_result = (
        "Job users.sync[18](x=1) ended with status: Success - Result: User(name='Maria Silva')"
    )
    cleaned_non_literal = sanitize_procrastinate_message(non_literal_result)
    assert "Maria Silva" not in cleaned_non_literal
    assert cleaned_non_literal == (
        "Job users.sync[18](x='[REDACTED]') ended with status: Success - Result: [REDACTED]"
    )

    attrs = sanitize_log_attributes(
        {
            "customer": "Maria Silva",
            "arbitrary_obj": _UserRepr(),
            "result": {"user": _UserRepr(), "status": "ok"},
            "task_name": "users.sync",
        },
        logger_name="procrastinate.worker",
    )
    assert attrs == {
        "customer": "[REDACTED]",
        "arbitrary_obj": "[REDACTED]",
        "result": {"user": "[REDACTED]", "status": "ok"},
        "task_name": "users.sync",
    }

    scalar_obj_attrs = sanitize_log_attributes(
        {"result": _UserRepr(), "action": "job_success"},
        logger_name="procrastinate.worker",
    )
    assert scalar_obj_attrs == {"result": "[REDACTED]", "action": "job_success"}

    app_free_pii = redact_pii(
        None,
        "error",
        {
            "event": "Falha para alice@example.com com token=tok-1",
            "detail": "password='secret-123'",
            "nested": ["contato +5511999999999", "ok"],
        },
    )
    assert app_free_pii == {
        "event": "Falha para [REDACTED] com token='[REDACTED]'",
        "detail": "password='[REDACTED]'",
        "nested": ["contato [REDACTED]", "ok"],
    }
    app_attrs = sanitize_log_attributes(
        {"event": "Falha para alice@example.com", "code": "oauth_state_mismatch"}
    )
    assert app_attrs == {
        "event": "Falha para [REDACTED]",
        "code": "oauth_state_mismatch",
    }


def test_procrastinate_redacts_for_late_handlers_and_isolated_child_loggers() -> None:
    class _CaptureHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    late_root_handler = _CaptureHandler()
    isolated_child_handler = _CaptureHandler()
    child_logger = logging.getLogger("procrastinate.worker.isolated_child")
    prev_propagate = child_logger.propagate
    prev_level = child_logger.level
    child_logger.propagate = False
    child_logger.setLevel(logging.INFO)
    child_logger.addHandler(isolated_child_handler)
    root = logging.getLogger()
    root.addHandler(late_root_handler)
    try:
        # 1) Logger filho isolado (propagate=False) com handler próprio sem filtros
        child_logger.info(
            "Starting job email.send[21](to='alice@example.com', customer='Maria Silva')",
            extra={"customer": "Maria Silva", "object_key": "orgs/1/doc.pdf"},
        )
        # 2) Handler adicionado ao root após a inicialização (sem filtro anexado nele)
        logging.getLogger("procrastinate.custom_late").info(
            "Job otp.gen[22](code='597782') ended with status: Success - Result: User(name='Bob')",
            extra={"payload": "secret-val"},
        )
    finally:
        root.removeHandler(late_root_handler)
        child_logger.removeHandler(isolated_child_handler)
        child_logger.propagate = prev_propagate
        child_logger.setLevel(prev_level)

    assert len(isolated_child_handler.records) == 1
    rec_child = isolated_child_handler.records[0]
    assert "alice@example.com" not in rec_child.getMessage()
    assert "Maria Silva" not in rec_child.getMessage()
    assert rec_child.__dict__["customer"] == "[REDACTED]"

    assert len(late_root_handler.records) == 1
    rec_late = late_root_handler.records[0]
    assert "597782" not in rec_late.getMessage()
    assert "Bob" not in rec_late.getMessage()
    assert "Result: [REDACTED]" in rec_late.getMessage()
    assert rec_late.__dict__["payload"] == "[REDACTED]"
