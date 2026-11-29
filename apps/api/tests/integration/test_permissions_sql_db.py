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
                text("INSERT INTO users (is_superuser) VALUES (FALSE) RETURNING id")
            )
        )
        .mappings()
        .first()
    )
    row2 = (
        (
            await db_session.execute(
                text("INSERT INTO users (is_superuser) VALUES (TRUE) RETURNING id")
            )
        )
        .mappings()
        .first()
    )
    assert row1 is not None and row2 is not None
    uid1: UUID = row1["id"]
    uid2: UUID = row2["id"]

    await db_session.execute(
        text(
            "INSERT INTO user_pii (user_id, email, password_hash) "
            "VALUES (:u1, 'u1@example.com', :ph), (:u2, 'u2@example.com', :ph)"
        ),
        {"u1": uid1, "u2": uid2, "ph": ph},
    )
    await db_session.commit()

    member = Actor(id=uid1, role=Role.MEMBER)
    member_scope = to_sql(member, Action.READ, Resource.USER, alias="u")
    visible_to_member = (
        (
            await db_session.execute(
                member_scope.apply(
                    "SELECT u.id FROM users u JOIN user_pii p ON p.user_id = u.id WHERE __SCOPE__"
                ),
                member_scope.params,
            )
        )
        .scalars()
        .all()
    )
    assert visible_to_member == [uid1]

    admin = Actor(id=uid2, role=Role.ADMIN)
    admin_scope = to_sql(admin, Action.READ, Resource.USER, alias="u")
    visible_to_admin = (
        (
            await db_session.execute(
                admin_scope.apply(
                    "SELECT u.id FROM users u JOIN user_pii p ON p.user_id = u.id "
                    "WHERE __SCOPE__ ORDER BY p.email"
                ),
                admin_scope.params,
            )
        )
        .scalars()
        .all()
    )
    assert set(visible_to_admin) == {uid1, uid2}
