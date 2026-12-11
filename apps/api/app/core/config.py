"""Config central via Pydantic Settings.

Lê de .env / variáveis de ambiente. Importa em qualquer lugar como:
    from app.core.config import settings
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from pydantic import (
    AliasChoices,
    Field,
    PostgresDsn,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SECRET_KEY = "change-me-please-32-bytes-minimum-aaaaaaaaaaaaaaaaaaaa"


def apply_libpq_sslmode(dsn: str, sslmode: str | None) -> str:
    """Anexa/sobrescreve `sslmode` em DSNs libpq/psycopg (nunca para asyncpg)."""
    if not sslmode:
        return dsn
    parts = urlsplit(dsn)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["sslmode"] = sslmode
    return urlunsplit(parts._replace(query=urlencode(query)))


def _pg_creds(username: str, password: str) -> tuple[str, str]:
    """Percent-encoda user/senha para montar a DSN.

    `PostgresDsn.build()` não escapa as credenciais: uma senha com `/` (ou
    `@`, `#`, `?`) quebra a URL — o `/` abre um novo caminho e o Pydantic
    levanta `invalid port number` na importação do config (o `migrate` morre
    antes de rodar a migration). O SQLAlchemy e o libpq des-escapam, então
    encodes aqui é transparente.
    """
    return quote(username, safe=""), quote(password, safe="")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Geral ---
    app_env: Literal["local", "staging", "prod"] = "local"
    app_name: str = "Python Postgres App"
    app_slug: str = "app"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # --- API ---
    web_origin: str = "http://localhost:5173"
    spa_dist_path: str | None = None

    # --- Banco ---
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "app"
    postgres_user: str = "app"
    postgres_password: str = "app"
    database_url: str | None = None
    # DSN do pooler (pgbouncer). Vazio = a API fala direto no Postgres.
    # Não recebe `db_sslmode`: o pooler local não tem certificado TLS.
    database_url_pooler: str | None = None
    # Anexado à DSN direta (query string) quando definido; ex.: "require".
    db_sslmode: str | None = None

    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout: int = 30
    db_pool_recycle: int | None = Field(default=None, ge=-1)
    db_statement_cache_size: int | None = Field(default=None, ge=0)

    # --- Auth ---
    secret_key: str = _DEFAULT_SECRET_KEY
    secret_key_previous: str | None = None
    session_cookie_name: str | None = None
    use_host_cookie_prefix: bool = True
    session_ttl_seconds: int = 60 * 60 * 24 * 30  # 30d
    session_touch_interval_s: int = Field(default=300, ge=0)
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    password_min_length: int = 8
    reauth_window_seconds: int = Field(default=300, ge=30)
    email_otp_bypasses_2fa: bool = False
    require_email_verification: bool = False
    totp_issuer: str | None = None

    # --- OAuth 2.0 / OIDC (opt-in) ---
    oauth_google_client_id: str | None = None
    oauth_google_client_secret: str | None = None
    oauth_github_client_id: str | None = None
    oauth_github_client_secret: str | None = None
    oauth_oidc_issuer: str | None = None
    oauth_oidc_client_id: str | None = None
    oauth_oidc_client_secret: str | None = None
    oauth_oidc_display_name: str = "SSO"
    oauth_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    api_public_url: str | None = None

    # --- Billing & Webhooks (opt-in; Asaas API v3) ---
    billing_provider: Literal["none", "asaas"] = "none"
    asaas_environment: Literal["sandbox", "production"] = "sandbox"
    asaas_api_key: str | None = None
    asaas_webhook_token: str | None = None
    asaas_timeout_seconds: float = Field(default=15.0, gt=0, le=60)

    # --- Email transacional (SMTP) ---
    smtp_host: str = "localhost"
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_ssl: bool = False
    smtp_starttls: bool = False
    smtp_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    email_from: str = "App <noreply@example.com>"
    email_log_only: bool = False

    # --- Worker ---
    worker_concurrency: int = Field(default=4, ge=1, le=64)

    # --- Tempo real (SSE via Postgres LISTEN/NOTIFY) ---
    sse_enabled: bool = True
    sse_heartbeat_seconds: int = Field(default=20, ge=5, le=120)
    sse_max_connections_per_user: int = Field(default=5, ge=1, le=50)
    sse_channel: str = "app_events"

    # --- Auditoria (retenção opt-in via CLI) ---
    audit_logs_retention_days: int | None = Field(default=None, ge=30)

    # --- Object Storage (S3 / Cloudflare R2, opcional) ---
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str = "auto"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_presign_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    s3_max_upload_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=500 * 1024 * 1024)
    s3_allowed_content_types: str = (
        "image/jpeg,image/png,image/webp,application/pdf,text/plain,text/csv,application/json"
    )

    # --- Observability (AD-011) ---
    # Tudo opcional: sem endpoint/DSN o tracing/logs/métricas é no-op.
    otel_service_name: str | None = None
    otel_service_namespace: str | None = None
    otel_resource_attributes: str | None = None
    otel_exporter_otlp_endpoint: str | None = None
    otel_exporter_otlp_headers: str | None = None
    otel_exporter_otlp_compression: Literal["gzip", "none"] = "gzip"
    otel_exporter_otlp_timeout: int = Field(default=5000, gt=0)
    otel_bsp_max_queue_size: int = Field(default=2048, gt=0)
    otel_bsp_max_export_batch_size: int = Field(default=256, gt=0)
    otel_bsp_schedule_delay: int = Field(default=5000, gt=0)
    otel_traces_sampler: str | None = None
    # Aceita também o nome padrão do OTel para o argumento do sampler.
    otel_sample_ratio: float = Field(
        default=1.0,
        validation_alias=AliasChoices("OTEL_SAMPLE_RATIO", "OTEL_TRACES_SAMPLER_ARG"),
    )
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = 0.0
    # Origens extras opcionais (separadas por espaço) para `connect-src` na CSP de prod.
    csp_connect_src: str | None = None
    # Ligado: header `Content-Security-Policy-Report-Only` (violações só são reportadas,
    # nada bloqueia). Desligado (default): `Content-Security-Policy`, aplicado de fato.
    csp_report_only: bool = False

    @field_validator("secret_key_previous", mode="before")
    @classmethod
    def _empty_secret_key_previous_as_none(cls, value: object) -> object:
        if isinstance(value, str) and value == "":
            return None
        return value

    @field_validator("sse_channel")
    @classmethod
    def _validate_sse_channel(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", cleaned):
            raise ValueError("SSE_CHANNEL must match ^[a-z_][a-z0-9_]*$")
        return cleaned

    @field_validator("app_slug")
    @classmethod
    def _validate_app_slug(cls, value: str) -> str:
        slug = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", slug):
            raise ValueError("APP_SLUG must match ^[a-z0-9][a-z0-9_-]*$")
        return slug

    @field_validator("password_min_length")
    @classmethod
    def _validate_password_min_length(cls, value: int) -> int:
        """Fail-fast: o schema de senha rejeita acima de 72 bytes.

        O bcrypt 5.x rejeita senhas acima disso. Um mínimo acima do teto geraria
        um schema impossível e quebraria o import do app; falhar aqui dá uma
        mensagem acionável no boot.
        """
        if not 1 <= value <= 72:
            raise ValueError(
                "PASSWORD_MIN_LENGTH must be between 1 and 72: the password "
                "schema caps at 72 and bcrypt rejects passwords over 72 BYTES."
            )
        return value

    @model_validator(mode="after")
    def _validate_prod(self) -> Settings:
        """Fail-fast: config insegura em prod não sobe (AGENTS.md)."""
        if self.app_env != "prod":
            return self
        problems: list[str] = []
        if self.secret_key == _DEFAULT_SECRET_KEY or len(self.secret_key) < 32:
            problems.append(
                "SECRET_KEY must be changed from the default and have at least 32 characters"
            )
        if self.secret_key_previous is not None and (
            self.secret_key_previous == _DEFAULT_SECRET_KEY or len(self.secret_key_previous) < 32
        ):
            problems.append(
                "SECRET_KEY_PREVIOUS must not be the default and must have at least 32 characters"
            )
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true in prod")
        if not self.web_origin.startswith("https://"):
            problems.append("WEB_ORIGIN must start with https:// in prod")
        if self.billing_provider == "asaas":
            if not self.asaas_api_key:
                problems.append("ASAAS_API_KEY must be set when BILLING_PROVIDER=asaas in prod")
            if not self.asaas_webhook_token or len(self.asaas_webhook_token) < 32:
                problems.append(
                    "ASAAS_WEBHOOK_TOKEN must have at least 32 characters when BILLING_PROVIDER=asaas in prod"
                )
        if problems:
            raise ValueError("invalid production config: " + "; ".join(problems))
        return self

    # ---------- DSNs computadas ----------
    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url_async(self) -> str:
        if self.database_url:
            return self.database_url
        user, password = _pg_creds(self.postgres_user, self.postgres_password)
        return str(
            PostgresDsn.build(
                scheme="postgresql+asyncpg",
                username=user,
                password=password,
                host=self.postgres_host,
                port=self.postgres_port,
                path=self.postgres_db,
            )
        )

    @property
    def database_url_api(self) -> str:
        """DSN do engine da API: o pooler quando configurado, senão o direto.

        `DATABASE_URL_POOLER` não passa por `apply_sslmode`: o pgbouncer local
        não tem certificado. Se o DSN já trouxer `sslmode`, ele é respeitado.
        """
        return self.database_url_pooler or self.database_url_async

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url_sync(self) -> str:
        if self.database_url:
            return self.database_url.replace("+asyncpg", "+psycopg2")
        user, password = _pg_creds(self.postgres_user, self.postgres_password)
        return str(
            PostgresDsn.build(
                scheme="postgresql+psycopg2",
                username=user,
                password=password,
                host=self.postgres_host,
                port=self.postgres_port,
                path=self.postgres_db,
            )
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url_procrastinate(self) -> str:
        """DSN libpq puro (psycopg3) para o Procrastinate.

        O worker do Procrastinate exige um connector *async* (PsycopgConnector),
        que recebe uma conninfo libpq (`postgresql://...`) — sem sufixo de driver
        SQLAlchemy. Derivamos da DSN sync removendo o `+psycopg2`.
        """
        raw = self.database_url_sync.replace("+psycopg2", "")
        if not self.db_sslmode:
            return raw
        parts = urlsplit(raw)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if "sslmode" in query:
            return raw
        return apply_libpq_sslmode(raw, self.db_sslmode)

    @property
    def effective_db_pool_recycle(self) -> int:
        """Recicla conexões atrás de pooler externo (300s default com pooler, -1 direto)."""
        if self.db_pool_recycle is not None:
            return self.db_pool_recycle
        return 300 if self.database_url_pooler else -1

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def effective_totp_issuer(self) -> str:
        return self.totp_issuer or self.app_name

    @property
    def effective_session_cookie_name(self) -> str:
        base = self.session_cookie_name or f"{self.app_slug}_session"
        if (
            self.is_prod
            and self.cookie_secure
            and self.use_host_cookie_prefix
            and not base.startswith("__Host-")
        ):
            return f"__Host-{base}"
        return base

    @property
    def effective_oauth_bind_cookie_name(self) -> str:
        return f"{self.app_slug}_oauth_bind"

    @property
    def effective_oauth_redirect_base(self) -> str:
        return (self.api_public_url or self.web_origin).rstrip("/")

    @property
    def effective_otel_service_name(self) -> str:
        return self.otel_service_name or f"{self.app_slug}-api"

    @property
    def effective_otel_namespace(self) -> str:
        return self.otel_service_namespace or self.app_slug

    @property
    def s3_configured(self) -> bool:
        return bool(
            self.s3_endpoint_url
            and self.s3_bucket
            and self.s3_access_key_id
            and self.s3_secret_access_key
        )

    @property
    def allowed_upload_content_types(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in self.s3_allowed_content_types.split(",")
            if item.strip()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings: Settings = get_settings()
