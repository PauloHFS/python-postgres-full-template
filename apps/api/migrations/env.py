"""env.py do Alembic — async-aware.

Lê o DSN do app.core.config e roda migrations usando SQLAlchemy 2.x async.
Importante: este arquivo precisa enxergar o `Base` declarado em app.db.base,
então ajustamos `sys.path` e importamos explicitamente os modelos.
"""

from __future__ import annotations

import asyncio
import os
import sys
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# Permite importar `app.*` quando o alembic é rodado de fora do container
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.config import apply_libpq_sslmode, settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import split_asyncpg_dsn_and_ssl  # noqa: E402

# Garante que os modelos sejam registrados no metadata antes do autogenerate
import app.db.models  # noqa: F401, E402

config = context.config

_async_dsn, _async_connect_args = split_asyncpg_dsn_and_ssl(
    settings.database_url_async, settings.db_sslmode
)

# Injeta a DSN do settings (sobrescreve o placeholder do alembic.ini)
config.set_main_option("sqlalchemy.url", _async_dsn)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _include_object(
    obj: Any,
    name: str | None,
    type_: str,
    reflected: bool,
    compare_to: Any,
) -> bool:
    """Ignora objetos geridos pelo Procrastinate no autogenerate e `alembic check`."""
    del reflected, compare_to
    if type_ == "table" and name is not None and name.startswith("procrastinate_"):
        return False
    table = getattr(obj, "table", None)
    table_name = getattr(table, "name", None)
    return not (isinstance(table_name, str) and table_name.startswith("procrastinate_"))


def run_migrations_offline() -> None:
    """Modo offline: emite SQL sem conectar."""
    context.configure(
        url=apply_libpq_sslmode(settings.database_url_sync, settings.db_sslmode),
        target_metadata=target_metadata,
        include_object=_include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=_include_object,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Modo online async."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_async_connect_args,
        future=True,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
