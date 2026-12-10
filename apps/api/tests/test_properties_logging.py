"""Propriedades (Hypothesis) da redação LGPD em logs e Procrastinate (sem banco)."""

from __future__ import annotations

import logging
import string
from typing import Any, cast

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from procrastinate.jobs import Job, Status

from app.core.log_redaction import redact_app_value, redact_free_text
from app.core.logging import redact_pii, sanitize_log_attributes
from app.jobs.log_redaction import (
    ProcrastinateLogRedactionFilter,
    _sanitize_procrastinate_result_value,  # pyright: ignore[reportPrivateUsage]
    _sanitize_worker_context,  # pyright: ignore[reportPrivateUsage]
    sanitize_job_kwargs,
    sanitize_procrastinate_message,
)

_IDENT_ALPHABET = string.ascii_lowercase + string.digits + "_"
_PLAIN_TEXT_ALPHABET = string.ascii_letters + string.digits + " _-"
_SECRET_ALPHABET = string.ascii_letters + string.digits + "-_"

_EMAIL_STRATEGY = st.from_regex(
    r"[a-z0-9][a-z0-9._%+-]{0,12}@[a-z0-9-]{1,10}\.[a-z]{2,4}",
    fullmatch=True,
)
_ARBITRARY_KEY_STRATEGY = st.from_regex(r"x_[a-z][a-z0-9_]{0,18}", fullmatch=True)
_SECRET_STR_STRATEGY = st.text(alphabet=_PLAIN_TEXT_ALPHABET, min_size=6, max_size=40).filter(
    lambda s: s.strip() != "" and "REDACTED" not in s
)


@given(_ARBITRARY_KEY_STRATEGY, st.one_of(_SECRET_STR_STRATEGY, st.integers(), st.booleans()))
@settings(max_examples=50)
def test_unknown_job_kwargs_always_fail_closed(key: str, value: Any) -> None:
    sanitized = sanitize_job_kwargs({key: value})
    assert sanitized == {key: "[REDACTED]"}


@given(_ARBITRARY_KEY_STRATEGY, _SECRET_STR_STRATEGY)
@settings(max_examples=40)
def test_job_call_string_and_context_never_expose_unknown_kwarg_values(
    key: str,
    secret: str,
) -> None:
    stripped = secret.strip()
    assume(
        stripped not in key and stripped not in "email.send" and stripped not in "evt_billing_99"
    )
    job = Job(
        id=99,
        status=Status.DOING.value,
        queue="email",
        lock=None,
        queueing_lock=None,
        task_name="email.send",
        task_kwargs={key: secret, "webhook_event_id": "evt_billing_99"},
    )
    assert job.task_kwargs[key] == secret
    ctx = job.log_context()
    assert ctx["task_kwargs"] == {key: "[REDACTED]", "webhook_event_id": "evt_billing_99"}
    assert f"{key}='[REDACTED]'" in job.call_string
    assert stripped not in job.call_string
    assert stripped not in str(ctx["call_string"])
    assert "evt_billing_99" in job.call_string


_VALID_TRACEPARENT = "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01"
_W3C_TRACEPARENT_STRATEGY = st.from_regex(
    r"[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}",
    fullmatch=True,
)
_W3C_TRACESTATE_STRATEGY = st.from_regex(
    r"[a-z][a-z0-9_*/-]{1,10}=[a-z]{1}[a-z0-9._-]{3,16}(?:,[a-z][a-z0-9_*/-]{1,10}=[a-z]{1}[a-z0-9._-]{3,16})?",
    fullmatch=True,
).filter(
    lambda v: not any(k in v for k in ("otp", "cpf", "cnpj", "key", "token", "email", "phone"))
)


@given(
    st.dictionaries(
        keys=_ARBITRARY_KEY_STRATEGY,
        values=_SECRET_STR_STRATEGY,
        min_size=1,
        max_size=4,
    ),
    _W3C_TRACEPARENT_STRATEGY,
    _W3C_TRACESTATE_STRATEGY,
)
@settings(max_examples=30)
def test_trace_context_only_retains_valid_w3c_trace_headers(
    extra_keys: dict[str, str],
    traceparent: str,
    tracestate: str,
) -> None:
    payload: dict[str, Any] = {
        "traceparent": traceparent,
        "tracestate": tracestate,
        **extra_keys,
    }
    sanitized = sanitize_job_kwargs({"trace_context": payload})["trace_context"]
    assert isinstance(sanitized, dict)
    assert sanitized["traceparent"] == traceparent
    assert sanitized["tracestate"] == tracestate
    for k in extra_keys:
        assert sanitized[k] == "[REDACTED]"


@given(
    st.one_of(
        _EMAIL_STRATEGY,
        st.from_regex(r"sk_[A-Za-z0-9_]{8,16}", fullmatch=True),
        st.text(min_size=1, max_size=30).filter(lambda s: s == s.strip() and not s.isidentifier()),
    )
)
@settings(max_examples=40)
def test_non_identifier_or_sensitive_dynamic_keys_are_also_redacted(bad_key: str) -> None:
    assume(bad_key != "" and "REDACTED" not in bad_key)
    sanitized_kwargs = sanitize_job_kwargs({bad_key: "secret"})
    assert bad_key not in sanitized_kwargs
    assert sanitized_kwargs == {"[REDACTED]": "[REDACTED]"}

    sanitized_tc = sanitize_job_kwargs({"trace_context": {bad_key: "secret"}})["trace_context"]
    assert isinstance(sanitized_tc, dict)
    assert bad_key not in sanitized_tc
    assert sanitized_tc == {"[REDACTED]": "[REDACTED]"}

    if not any(ch in bad_key for ch in "()[]{},=\\'\"\n\r"):
        sanitized_msg = sanitize_procrastinate_message(f"Job email.send[1]({bad_key}='secret')")
        assert bad_key not in sanitized_msg
        assert "[REDACTED]='[REDACTED]'" in sanitized_msg


@given(
    st.one_of(
        st.just("tok-secret-123456"),
        st.just("Maria Silva"),
        st.just("00-abc"),
        st.text(min_size=1, max_size=60).filter(lambda s: len(s) != 55 and "=" not in s),
    )
)
@settings(max_examples=40)
def test_trace_context_rejects_arbitrary_non_w3c_strings(bad_value: str) -> None:
    sanitized = sanitize_job_kwargs(
        {"trace_context": {"traceparent": bad_value, "tracestate": bad_value}}
    )["trace_context"]
    assert sanitized == {"traceparent": "[REDACTED]", "tracestate": "[REDACTED]"}


@given(
    st.one_of(
        _EMAIL_STRATEGY,
        st.from_regex(r"Bearer [A-Za-z0-9._-]{8,16}", fullmatch=True),
        st.from_regex(r"sk_[A-Za-z0-9_-]{8,16}", fullmatch=True),
        st.from_regex(
            r"eyJ[A-Za-z0-9_-]{6,10}\.[A-Za-z0-9_-]{6,10}\.[A-Za-z0-9_-]{6,10}", fullmatch=True
        ),
        st.from_regex(r"\+[1-9]\d{9,13}", fullmatch=True),
        st.from_regex(r"\d{3}\.\d{3}\.\d{3}-\d{2}", fullmatch=True),
        st.from_regex(r"\d{4,8}", fullmatch=True),
    )
)
@settings(max_examples=40)
def test_allowlisted_job_kwargs_still_reject_sensitive_content(sensitive_val: str) -> None:
    sanitized = sanitize_job_kwargs(
        {
            "object_key": "users/Maria-Silva/case.pdf",
            "webhook_event_id": sensitive_val,
            "timestamp": True,
            "trace_context": sensitive_val,
        }
    )
    assert sanitized == {
        "object_key": "[REDACTED]",
        "webhook_event_id": "[REDACTED]",
        "timestamp": "[REDACTED]",
        "trace_context": "[REDACTED]",
    }


@given(
    st.one_of(
        _EMAIL_STRATEGY.map(lambda s: s.encode("utf-16")),
        _EMAIL_STRATEGY.map(lambda s: s.encode("utf-16-le")),
        st.binary(min_size=1, max_size=24),
    )
)
@settings(max_examples=40)
def test_non_utf8_or_binary_bytes_fail_closed(raw_bytes: bytes) -> None:
    assert sanitize_job_kwargs({"webhook_event_id": raw_bytes}) == {
        "webhook_event_id": "[REDACTED]"
    }
    try:
        decoded = raw_bytes.decode("utf-8", errors="strict")
        is_clean_utf8 = "\x00" not in decoded
    except UnicodeDecodeError:
        is_clean_utf8 = False
    app_out = sanitize_log_attributes({"event": raw_bytes})["event"]
    if not is_clean_utf8:
        assert app_out == "[REDACTED]"


def test_allowlisted_safe_scalars_and_key_normalization_edge_cases() -> None:
    sanitized = sanitize_job_kwargs(
        {
            "webhook_event_id": "   ",
            "timestamp": 1700000000,
            "trace_context": {
                "traceparent": _VALID_TRACEPARENT,
                "tracestate": "rojo=00f067aa0ba902b7, congo=t61rcWkgMzE",
                "email": "a@b.com",
            },
        }
    )
    assert sanitized == {
        "webhook_event_id": "   ",
        "timestamp": 1700000000,
        "trace_context": {
            "traceparent": _VALID_TRACEPARENT,
            "tracestate": "rojo=00f067aa0ba902b7, congo=t61rcWkgMzE",
            "email": "[REDACTED]",
        },
    }
    max_tracestate = f"a={'x' * 254},b={'y' * 253}"
    over_tracestate = f"{max_tracestate}z"
    assert len(max_tracestate) == 512
    assert len(over_tracestate) == 513
    assert sanitize_job_kwargs(
        {
            "trace_context": {
                "traceparent": 123,
                "tracestate": max_tracestate,
            }
        }
    ) == {
        "trace_context": {
            "traceparent": "[REDACTED]",
            "tracestate": max_tracestate,
        }
    }
    for bad_ts in (
        "",
        "tok-secret-123456",
        "vendor=sk_live_abcdefghij",
        "customer=abc12345",
        "vendor=123456",
        over_tracestate,
        "rojo=00f067aa0ba902b7,,congo=t61rcWkgMzE",
    ):
        assert sanitize_job_kwargs({"trace_context": {"tracestate": bad_ts}}) == {
            "trace_context": {"tracestate": "[REDACTED]"}
        }
    assert sanitize_job_kwargs({"webhook_event_id": object()}) == {"webhook_event_id": "[REDACTED]"}

    app_attrs = sanitize_log_attributes(
        {
            "first-name": "Ana",
            "APIKey": "secret-val",
            "OAuthToken": "tok-1",
            "provider-name": "asaas",
            "raw_bytes": b"contato alice@example.com",
            "utf16_bytes": "alice@example.com".encode("utf-16"),
            "utf16_le_bytes": "alice@example.com".encode("utf-16-le"),
            "items": ("ok", {"password": "pw", "nested": ("x", "alice@example.com")}),
        }
    )
    assert app_attrs == {
        "first-name": "[REDACTED]",
        "APIKey": "[REDACTED]",
        "OAuthToken": "[REDACTED]",
        "provider-name": "asaas",
        "raw_bytes": "contato [REDACTED]",
        "utf16_bytes": "[REDACTED]",
        "utf16_le_bytes": "[REDACTED]",
        "items": ("ok", {"password": "[REDACTED]", "nested": ("x", "[REDACTED]")}),
    }


def test_procrastinate_worker_sequences_jobs_list_and_filter_edge_cases() -> None:
    attrs = sanitize_log_attributes(
        {
            "queues": ["default", "alice@example.com", object()],
            "tasks": ("email.send", "597782", object()),
            "worker": {"name": "w1", "worker_id": "id-1", "extra_secret": "s"},
            "jobs": [
                {
                    "id": 3,
                    "task_name": "email.send",
                    "task_kwargs": {"customer": "Maria Silva", "webhook_event_id": "k_1"},
                    "call_string": "email.send[3](customer='Maria Silva')",
                },
                "invalid-item",
            ],
            "call_string": 123,
            "exception": "Falha com token=tok-secret-9",
            "job": "not-a-mapping",
        },
        logger_name="procrastinate.worker",
    )
    assert attrs["queues"] == ["default", "[REDACTED]", "[REDACTED]"]
    assert attrs["tasks"] == ("email.send", "[REDACTED]", "[REDACTED]")
    assert attrs["worker"] == {"name": "w1", "worker_id": "id-1", "extra_secret": "[REDACTED]"}
    assert attrs["jobs"] == [
        {
            "id": 3,
            "task_name": "email.send",
            "task_kwargs": {"customer": "[REDACTED]", "webhook_event_id": "k_1"},
            "call_string": "email.send[3](customer='[REDACTED]', webhook_event_id='k_1')",
        },
        "[REDACTED]",
    ]
    assert attrs["call_string"] == "[REDACTED]"
    assert attrs["exception"] == "Falha com token='[REDACTED]'"
    assert attrs["job"] == "[REDACTED]"

    bad_worker = sanitize_log_attributes(
        {"worker": "bad", "jobs": "bad", "task_kwargs": "bad"},
        logger_name="procrastinate.worker",
    )
    assert bad_worker == {"worker": "[REDACTED]", "jobs": "[REDACTED]", "task_kwargs": "[REDACTED]"}

    mapping_record = logging.LogRecord(
        name="procrastinate.jobs",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg={"id": 4, "task_name": "email.send", "task_kwargs": {"to": "a@b.com"}},
        args=(),
        exc_info=None,
    )
    mapping_record.exc_text = "Traceback token=secret-1"
    assert ProcrastinateLogRedactionFilter().filter(mapping_record) is True
    assert cast(dict[str, Any], mapping_record.msg)["task_kwargs"] == {"to": "[REDACTED]"}
    assert mapping_record.exc_text == "Traceback token='[REDACTED]'"


@given(_ARBITRARY_KEY_STRATEGY, _SECRET_STR_STRATEGY)
@settings(max_examples=40)
def test_raw_call_string_parser_always_redacts_non_allowlisted_kwargs(
    key: str,
    secret: str,
) -> None:
    stripped = secret.strip()
    assume(stripped not in key and stripped not in "Job custom.task[7] webhook_event_id='evt-abc'")
    raw = f"Job custom.task[7]({key}={secret!r}, webhook_event_id='evt-abc') ended with status: Ok"
    cleaned = sanitize_procrastinate_message(raw)
    assert stripped not in cleaned
    assert f"{key}='[REDACTED]'" in cleaned
    assert "webhook_event_id='evt-abc'" in cleaned


@given(_ARBITRARY_KEY_STRATEGY, _SECRET_STR_STRATEGY)
@settings(max_examples=30)
def test_non_literal_or_scalar_job_results_always_fail_closed(
    cls_name: str,
    secret: str,
) -> None:
    stripped = secret.strip()
    assume(
        stripped not in cls_name
        and stripped not in "Job custom.task[8]() ended with status: Success"
    )
    non_literal = (
        f"Job custom.task[8]() ended with status: Success - Result: {cls_name}(v={secret!r})"
    )
    cleaned = sanitize_procrastinate_message(non_literal)
    assert stripped not in cleaned
    assert cleaned.endswith(" - Result: [REDACTED]")

    scalar = f"Job custom.task[8]() ended with status: Success - Result: {secret!r}"
    cleaned_scalar = sanitize_procrastinate_message(scalar)
    assert stripped not in cleaned_scalar
    assert cleaned_scalar.endswith(" - Result: '[REDACTED]'")


@given(
    _ARBITRARY_KEY_STRATEGY,
    st.one_of(_SECRET_STR_STRATEGY, st.integers(min_value=100, max_value=999_999)),
)
@settings(max_examples=40)
def test_result_mapping_redacts_unknown_keys_and_preserves_status(key: str, val: Any) -> None:
    msg = (
        f"Job custom.task[9]() ended with status: Success - Result: "
        f"{{{key!r}: {val!r}, 'status': 'ok'}}"
    )
    cleaned = sanitize_procrastinate_message(msg)
    assert f"{key!r}: '[REDACTED]'" in cleaned
    assert "'status': 'ok'" in cleaned


@given(_ARBITRARY_KEY_STRATEGY, _SECRET_STR_STRATEGY)
@settings(max_examples=30)
def test_procrastinate_extra_attributes_fail_closed(extra_key: str, secret: str) -> None:
    attrs = sanitize_log_attributes(
        {extra_key: secret, "action": "job_success"},
        logger_name="procrastinate.worker",
    )
    assert attrs == {extra_key: "[REDACTED]", "action": "job_success"}


@given(_EMAIL_STRATEGY, st.text(alphabet=_IDENT_ALPHABET, min_size=2, max_size=16))
@settings(max_examples=30)
def test_app_logs_scrub_free_emails_and_preserve_fingerprints(email: str, prefix: str) -> None:
    fp_key = f"{prefix}_fp"
    event = {
        "event": f"falha em {email}",
        fp_key: "deadbeef1234",
        "code": "oauth_state_mismatch",
        "accessToken": "tok-abc",
    }
    cleaned = redact_pii(None, "info", dict(event))
    assert email not in cleaned["event"]
    assert cleaned[fp_key] == "deadbeef1234"
    assert cleaned["code"] == "oauth_state_mismatch"
    assert cleaned["accessToken"] == "[REDACTED]"


@given(
    _EMAIL_STRATEGY,
    st.from_regex(r"\+[1-9]\d{9,13}", fullmatch=True),
    st.from_regex(r"\d{3}\.\d{3}\.\d{3}-\d{2}", fullmatch=True),
    st.text(alphabet=_SECRET_ALPHABET, min_size=10, max_size=24),
)
@settings(max_examples=30)
def test_free_text_redacts_common_pii_and_tokens(
    email: str,
    phone: str,
    cpf: str,
    token_body: str,
) -> None:
    text = f"Contato {email} cpf {cpf} fone {phone} Bearer {token_body} sk_{token_body}"
    cleaned = str(sanitize_log_attributes({"event": text})["event"])
    assert email not in cleaned
    assert cpf not in cleaned
    assert phone not in cleaned
    assert token_body not in cleaned


@given(_ARBITRARY_KEY_STRATEGY, _SECRET_STR_STRATEGY)
@settings(max_examples=20)
def test_isolated_procrastinate_child_logger_always_redacts_before_dispatch(
    key: str,
    secret: str,
) -> None:
    stripped = secret.strip()
    assume(stripped not in key and stripped not in "Starting job email.send[1]")

    class _MemHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    child = logging.getLogger("procrastinate.worker.prop_isolated")
    handler = _MemHandler()
    prev_prop = child.propagate
    prev_level = child.level
    child.propagate = False
    child.setLevel(logging.INFO)
    child.addHandler(handler)
    try:
        assert ProcrastinateLogRedactionFilter().filter(
            logging.LogRecord("app", logging.INFO, __file__, 1, "ok", (), None)
        )
        child.info(f"Starting job email.send[1]({key}={secret!r})", extra={key: secret})
    finally:
        child.removeHandler(handler)
        child.propagate = prev_prop
        child.setLevel(prev_level)

    assert len(handler.records) == 1
    rec = handler.records[0]
    assert stripped not in rec.getMessage()
    assert rec.__dict__[key] == "[REDACTED]"


def test_arbitrary_object_fails_closed_instead_of_being_stringified() -> None:
    """Objeto com PII no `repr` não pode chegar ao formatter como texto."""

    class _Sensitive:
        def __repr__(self) -> str:
            return "<Sensitive user=maria@example.com token=sk_live_0123456789>"

    assert redact_app_value(_Sensitive()) == "[REDACTED]"
    assert redact_app_value({"obj": _Sensitive()}) == {"obj": "[REDACTED]"}


@pytest.mark.parametrize(
    "text",
    [
        "client_secret=abc123",
        "CLIENT_SECRET=abc123",
        "client_secret:'abc123'",
        "db_password=hunter2",
        "x-password=zzz",
        "refresh_token=xyz",
    ],
)
def test_composite_secret_keys_are_redacted_in_free_text(text: str) -> None:
    """`\b` antes de `secret` não casa em `client_secret` (`t` e `_` são word chars)."""
    assert "[REDACTED]" in redact_free_text(text)
    assert "abc123" not in redact_free_text(text)
    assert "hunter2" not in redact_free_text(text)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        ({"count": 3}, {"count": 3}),
        ({"alice@example.com": "x"}, {"[REDACTED]": "[REDACTED]"}),
        ({"not an identifier": "x"}, {"[REDACTED]": "[REDACTED]"}),
    ],
)
def test_procrastinate_result_keys_with_pii_fail_closed(
    outcome: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Chave tecnica sobrevive ao log; chave com PII nao vira texto."""
    assert _sanitize_procrastinate_result_value(outcome) == expected


def test_worker_context_keys_with_pii_fail_closed() -> None:
    """Mesma regra no `Worker` logado pelo Procrastinate."""
    assert _sanitize_worker_context({"worker_id": 1, "alice@example.com": "x"}) == {
        "worker_id": 1,
        "[REDACTED]": "[REDACTED]",
    }
