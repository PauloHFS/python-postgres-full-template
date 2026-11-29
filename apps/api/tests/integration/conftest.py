"""Fixtures da suíte de integração contra PostgreSQL 18 real."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import procrastinate
import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from psycopg import sql
from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

API_DIR = Path(__file__).resolve().parents[2]
POSTGRES_IMAGE = "postgres:18-alpine"

from app.core import auth_tokens, cache, jobs, ratelimit  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.db import session as sa_session  # noqa: E402
from app.jobs import app as jobs_app  # noqa: E402
from app.jobs import metrics as job_metrics  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402


def _libpq_url(async_url: str, *, database: str | None = None) -> str:
    parts = urlsplit(async_url.replace("+asyncpg", "").replace("+psycopg2", ""))
    path = f"/{database}" if database is not None else parts.path
    return urlunsplit(parts._replace(path=path))


def _ensure_clean_test_database(async_url: str) -> None:
    parts = urlsplit(async_url)
    db_name = parts.path.lstrip("/") or "app_test"
    admin_url = _libpq_url(async_url, database="postgres")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (db_name,),
        ).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))


@pytest.fixture(scope="session")
def _postgres_url() -> Iterator[str]:
    """DSN do Postgres de teste.

    `TEST_DATABASE_URL` tem precedência (banco já existente). Sem ela, sobe um
    `postgres:18-alpine` efêmero via testcontainers. Sem Docker: localmente a
    suíte é pulada; no CI (`CI=true`) falha, porque pular esconderia regressão.
    """
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        yield explicit
        return

    try:
        container = PostgresContainer(
            POSTGRES_IMAGE,
            username="app",
            password="app",
            dbname="app_test",
            driver="asyncpg",
        )
        container.start()
    except Exception as exc:  # noqa: BLE001 - qualquer falha de Docker tem o mesmo tratamento
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Docker indisponível para o testcontainers: {exc}")

    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture(scope="session", autouse=True)
def _migrated_test_database(_postgres_url: str) -> Iterator[str]:
    test_url = _postgres_url
    _ensure_clean_test_database(test_url)

    env = os.environ.copy()
    env["DATABASE_URL"] = test_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        env=env,
        check=True,
    )

    os.environ["DATABASE_URL"] = test_url
    settings.database_url = test_url

    # NullPool evita conexões presas a event loops encerrados entre testes.
    test_engine = create_async_engine(test_url, poolclass=pool.NullPool, future=True)
    test_session_local = async_sessionmaker(
        bind=test_engine,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
        class_=AsyncSession,
    )
    sa_session.engine = test_engine
    sa_session.SessionLocal = test_session_local
    sa_session.AsyncSessionLocal = test_session_local

    # Atualiza módulos que importaram SessionLocal/AsyncSessionLocal por valor.
    auth_tokens.SessionLocal = test_session_local
    cache.SessionLocal = test_session_local
    ratelimit.SessionLocal = test_session_local
    jobs.AsyncSessionLocal = test_session_local
    job_metrics.AsyncSessionLocal = test_session_local

    test_connector = procrastinate.PsycopgConnector(
        conninfo=_libpq_url(test_url),
    )
    jobs_app.app.connector = test_connector
    jobs_app.app.job_manager.connector = test_connector

    yield test_url


@pytest.fixture(autouse=True)
async def _truncate_tables() -> AsyncGenerator[None]:
    async with sa_session.SessionLocal() as session, session.begin():
        rows = (
            (
                await session.execute(
                    text(
                        """
                    SELECT tablename
                      FROM pg_tables
                     WHERE schemaname = 'public'
                       AND tablename != 'alembic_version'
                     ORDER BY tablename
                    """
                    )
                )
            )
            .scalars()
            .all()
        )
        if rows:
            quoted = ", ".join(f'"{t}"' for t in rows)
            await session.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture
async def api_client() -> AsyncGenerator[AsyncClient]:
    async with jobs_app.app.open_async():
        transport = ASGITransport(app=fastapi_app)
        async with AsyncClient(transport=transport, base_url="http://localhost:5173") as client:
            yield client


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession]:
    async with sa_session.SessionLocal() as session:
        yield session


def make_test_env(test_url: str) -> dict[str, Any]:
    env = os.environ.copy()
    env["DATABASE_URL"] = test_url
    return env
