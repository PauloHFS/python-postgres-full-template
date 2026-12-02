"""Helper reutilizável para listagens paginadas com escopo ABAC (`to_sql`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.permissions.sql import SqlFilter


async def execute_scoped_page(
    session: AsyncSession,
    *,
    scope: SqlFilter,
    count_sql: str,
    list_sql: str,
    params: Mapping[str, Any] | None = None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Executa contagem exata e página usando o mesmo `SqlFilter` e bind params."""
    base_params: dict[str, Any] = {**scope.params, **(params or {})}
    total_raw = (await session.execute(scope.apply(count_sql), base_params)).scalar_one()
    rows = (
        (
            await session.execute(
                scope.apply(list_sql),
                {**base_params, "lim": limit, "off": offset},
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows], int(total_raw or 0)
