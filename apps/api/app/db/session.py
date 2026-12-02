"""Engine + sessionmaker async.

`get_db()` é injetado nas dependências do FastAPI: faz yield da session,
rollback se exceção e close sempre. Não commita — quem chama é responsável
pelo commit.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import apply_libpq_sslmode, settings

_VALID_SSLMODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca", "verify-full"})


def apply_sslmode(dsn: str, sslmode: str | None) -> str:
    """Anexa/sobrescreve `sslmode` em DSNs libpq/psycopg2/psycopg3."""
    return apply_libpq_sslmode(dsn, sslmode)


def asyncpg_ssl_connect_args(sslmode: str | None) -> dict[str, Any]:
    """Traduz `sslmode` estilo libpq para `connect_args` aceitos pelo `asyncpg`.

    O driver `asyncpg` rejeita o kwarg `sslmode` com `TypeError`; o parâmetro
    aceito por `asyncpg.connect()` é `ssl`.
    """
    if not sslmode:
        return {}
    mode = sslmode.strip().lower()
    if mode not in _VALID_SSLMODES:
        raise ValueError(f"DB_SSLMODE inválido: {sslmode!r}")
    if mode == "disable":
        return {"ssl": False}
    return {"ssl": mode}


def _parse_non_negative_int(raw: str, param_name: str) -> int:
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{param_name} inválido: {raw!r}") from exc
    if value < 0:
        raise ValueError(f"{param_name} deve ser >= 0: {raw!r}")
    return value


def split_asyncpg_dsn_and_ssl(
    dsn: str,
    default_sslmode: str | None = None,
    *,
    default_statement_cache_size: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Extrai `sslmode` e cache de prepared statements da DSN `asyncpg` para `connect_args`."""
    parts = urlsplit(dsn)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    extracted_sslmode: str | None = None
    extracted_stmt_cache: int | None = None
    filtered: list[tuple[str, str]] = []
    for k, v in pairs:
        low = k.lower()
        if low == "sslmode":
            extracted_sslmode = v
        elif low in {"statement_cache_size", "prepared_statement_cache_size"}:
            extracted_stmt_cache = _parse_non_negative_int(v, k)
        else:
            filtered.append((k, v))
    effective_sslmode = extracted_sslmode if extracted_sslmode is not None else default_sslmode
    effective_stmt_cache = (
        extracted_stmt_cache if extracted_stmt_cache is not None else default_statement_cache_size
    )
    clean_dsn = urlunsplit(parts._replace(query=urlencode(filtered)))
    connect_args = asyncpg_ssl_connect_args(effective_sslmode)
    if effective_stmt_cache is not None:
        # asyncpg usa `statement_cache_size`; dialeto SQLAlchemy usa `prepared_statement_cache_size`.
        # Passamos ambos em connect_args para desabilitar cache em poolers (ex.: Supavisor/RDS Proxy).
        connect_args["statement_cache_size"] = effective_stmt_cache
        connect_args["prepared_statement_cache_size"] = effective_stmt_cache
    return clean_dsn, connect_args


def _api_dsn_and_connect_args() -> tuple[str, dict[str, Any]]:
    """DSN + connect_args do engine da API, aplicando `db_sslmode` só no caminho direto.

    O pgbouncer local não termina TLS: aplicar `DB_SSLMODE=require` ao DSN do
    pooler faria o asyncpg abrir TLS contra o pgbouncer e falhar no boot. Se o
    DSN do pooler já trouxer `sslmode`, ele é extraído e respeitado.
    """
    if settings.database_url_pooler:
        return split_asyncpg_dsn_and_ssl(
            settings.database_url_pooler,
            None,
            default_statement_cache_size=settings.db_statement_cache_size,
        )
    return split_asyncpg_dsn_and_ssl(
        settings.database_url_async,
        settings.db_sslmode,
        default_statement_cache_size=settings.db_statement_cache_size,
    )


def _make_engine() -> AsyncEngine:
    dsn, connect_args = _api_dsn_and_connect_args()
    return create_async_engine(
        dsn,
        connect_args=connect_args,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.effective_db_pool_recycle,
        pool_pre_ping=True,
        future=True,
        echo=False,
    )


engine: AsyncEngine = _make_engine()
SessionLocal = async_sessionmaker(
    bind=engine,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
    class_=AsyncSession,
)
# Alias explícito para código de infraestrutura (jobs/CLI) que abre a própria
# sessão em vez de receber a dependency do FastAPI.
AsyncSessionLocal = SessionLocal


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
