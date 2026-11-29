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


def split_asyncpg_dsn_and_ssl(
    dsn: str, default_sslmode: str | None = None
) -> tuple[str, dict[str, Any]]:
    """Remove `sslmode` da query string de uma DSN `asyncpg` e converte em `connect_args`."""
    parts = urlsplit(dsn)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    extracted_sslmode: str | None = None
    filtered: list[tuple[str, str]] = []
    for k, v in pairs:
        if k.lower() == "sslmode":
            extracted_sslmode = v
        else:
            filtered.append((k, v))
    effective_sslmode = extracted_sslmode if extracted_sslmode is not None else default_sslmode
    clean_dsn = urlunsplit(parts._replace(query=urlencode(filtered)))
    return clean_dsn, asyncpg_ssl_connect_args(effective_sslmode)


def _api_dsn_and_connect_args() -> tuple[str, dict[str, Any]]:
    """DSN + connect_args do engine da API, aplicando `db_sslmode` só no caminho direto.

    O pgbouncer local não termina TLS: aplicar `DB_SSLMODE=require` ao DSN do
    pooler faria o asyncpg abrir TLS contra o pgbouncer e falhar no boot. Se o
    DSN do pooler já trouxer `sslmode`, ele é extraído e respeitado.
    """
    if settings.database_url_pooler:
        return split_asyncpg_dsn_and_ssl(settings.database_url_pooler, None)
    return split_asyncpg_dsn_and_ssl(settings.database_url_async, settings.db_sslmode)


def _make_engine() -> AsyncEngine:
    dsn, connect_args = _api_dsn_and_connect_args()
    return create_async_engine(
        dsn,
        connect_args=connect_args,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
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
