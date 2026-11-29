"""Testes de integração do compilador ABAC `to_sql()` contra linhas reais no Postgres."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.permissions import Action, Actor, Resource, Role, to_sql

pytestmark = pytest.mark.integration


async def test_abac_sql_pushdown_filters_users_by_role(db_session: AsyncSession) -> None:
    ph = hash_password("correct-horse-battery")
    row1 = (
        (
            await db_session.execute(
                text(
                    "INSERT INTO users (email, password_hash, is_superuser) "
                    "VALUES ('u1@example.com', :ph, FALSE) RETURNING id"
                ),
                {"ph": ph},
            )
        )
        .mappings()
        .first()
    )
    row2 = (
        (
            await db_session.execute(
                text(
                    "INSERT INTO users (email, password_hash, is_superuser) "
                    "VALUES ('u2@example.com', :ph, TRUE) RETURNING id"
                ),
                {"ph": ph},
            )
        )
        .mappings()
        .first()
    )
    await db_session.commit()
    assert row1 is not None and row2 is not None
    uid1: UUID = row1["id"]
    uid2: UUID = row2["id"]

    member = Actor(id=uid1, role=Role.MEMBER)
    member_scope = to_sql(member, Action.READ, Resource.USER)
    visible_to_member = (
        (
            await db_session.execute(
                member_scope.apply("SELECT id FROM users WHERE __SCOPE__"),
                member_scope.params,
            )
        )
        .scalars()
        .all()
    )
    assert visible_to_member == [uid1]

    admin = Actor(id=uid2, role=Role.ADMIN)
    admin_scope = to_sql(admin, Action.READ, Resource.USER)
    visible_to_admin = (
        (
            await db_session.execute(
                admin_scope.apply("SELECT id FROM users WHERE __SCOPE__ ORDER BY email"),
                admin_scope.params,
            )
        )
        .scalars()
        .all()
    )
    assert set(visible_to_admin) == {uid1, uid2}
