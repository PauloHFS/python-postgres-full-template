"""Testes unitários do motor de permissões ABAC e geração de SQL."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.permissions import (
    Action,
    Actor,
    OrgRole,
    PermissionDenied,
    Resource,
    Role,
    allowed_fields,
    authorize,
    can,
    can_class,
    to_sql,
)
from app.permissions.conformance import render
from app.permissions.sql import _filter_used_params  # pyright: ignore[reportPrivateUsage]


def test_conformance_fixture_is_in_sync() -> None:
    current = Path(__file__).parent / "data" / "permissions_conformance.json"
    assert current.read_text() == render(), (
        "Fixture de conformance desatualizada! Rode `just permissions-conformance`."
    )


def test_actor_admin_can_all_resources() -> None:
    admin = Actor(id=uuid4(), role=Role.ADMIN)
    assert can_class(admin, Action.LIST, Resource.USER)
    assert can_class(admin, Action.CREATE, Resource.EMAIL)
    assert can(admin, Action.DELETE, Resource.USER, {"id": uuid4()})


def test_actor_member_cannot_list_users() -> None:
    member = Actor(id=uuid4(), role=Role.MEMBER)
    assert not can_class(member, Action.LIST, Resource.USER)
    assert not can(member, Action.LIST, Resource.USER)


def test_actor_member_can_read_and_delete_self_only() -> None:
    member_id = uuid4()
    member = Actor(id=member_id, role=Role.MEMBER)

    # Self
    assert can(member, Action.READ, Resource.USER, {"id": member_id})
    assert can(member, Action.DELETE, Resource.USER, {"id": member_id})

    # Other
    other_id = uuid4()
    assert not can(member, Action.READ, Resource.USER, {"id": other_id})
    assert not can(member, Action.DELETE, Resource.USER, {"id": other_id})


def test_field_level_permissions() -> None:
    member_id = uuid4()
    member = Actor(id=member_id, role=Role.MEMBER)
    other_id = uuid4()
    admin = Actor(id=uuid4(), role=Role.ADMIN)

    # Member can only update full_name on self
    assert allowed_fields(member, Action.UPDATE, Resource.USER, {"id": member_id}) == frozenset(
        {"full_name"}
    )
    authorize(member, Action.UPDATE, Resource.USER, {"id": member_id}, fields=["full_name"])

    with pytest.raises(PermissionDenied):
        authorize(
            member,
            Action.UPDATE,
            Resource.USER,
            {"id": member_id},
            fields=["full_name", "is_superuser"],
        )

    # Admin on other can update full_name, is_active, is_superuser
    admin_fields = allowed_fields(admin, Action.UPDATE, Resource.USER, {"id": other_id})
    assert admin_fields == frozenset({"full_name", "is_active", "is_superuser"})


def test_sql_pushdown_generation() -> None:
    member_id = uuid4()
    member = Actor(id=member_id, role=Role.MEMBER)
    admin = Actor(id=uuid4(), role=Role.ADMIN)

    member_filter = to_sql(member, Action.READ, Resource.USER)
    assert "id = CAST(:perm_" in member_filter.clause
    assert member_filter.params.get("perm_0") == str(member_id)

    admin_filter = to_sql(admin, Action.READ, Resource.USER)
    assert admin_filter.clause == "TRUE"


def test_multitenant_org_and_membership_permissions() -> None:
    org_id = uuid4()
    other_org_id = uuid4()
    uid = uuid4()

    owner = Actor(id=uid, role=Role.MEMBER, org_id=org_id, org_role=OrgRole.OWNER)
    member = Actor(id=uid, role=Role.MEMBER, org_id=org_id, org_role=OrgRole.MEMBER)
    no_org = Actor(id=uid, role=Role.MEMBER, org_id=None, org_role=None)

    assert can(owner, Action.DELETE, Resource.ORGANIZATION, {"org_id": org_id})
    assert not can(member, Action.DELETE, Resource.ORGANIZATION, {"org_id": org_id})
    assert not can(owner, Action.READ, Resource.ORGANIZATION, {"org_id": other_org_id})
    assert not can(no_org, Action.READ, Resource.ORGANIZATION, {"org_id": org_id})

    assert can(owner, Action.CREATE, Resource.MEMBERSHIP, {"org_id": org_id})
    assert not can(member, Action.CREATE, Resource.MEMBERSHIP, {"org_id": org_id})
    # Membro comum pode sair da própria org (deletar própria membership), mas não remover outro.
    assert can(member, Action.DELETE, Resource.MEMBERSHIP, {"org_id": org_id, "user_id": uid})
    assert not can(
        member, Action.DELETE, Resource.MEMBERSHIP, {"org_id": org_id, "user_id": uuid4()}
    )

    sql_scope = to_sql(member, Action.READ, Resource.MEMBERSHIP)
    assert "org_id = CAST(:perm_" in sql_scope.clause
    assert str(org_id) in sql_scope.params.values()

    no_org_scope = to_sql(no_org, Action.READ, Resource.MEMBERSHIP)
    assert no_org_scope.clause == "FALSE"


def test_org_admin_hierarchy_prevents_owner_escalation_and_removal() -> None:
    org_id = uuid4()
    admin_uid = uuid4()
    owner_uid = uuid4()
    member_uid = uuid4()

    owner = Actor(id=owner_uid, role=Role.MEMBER, org_id=org_id, org_role=OrgRole.OWNER)
    org_admin = Actor(id=admin_uid, role=Role.MEMBER, org_id=org_id, org_role=OrgRole.ADMIN)

    # Admin NÃO pode alterar papel nem remover owner, nem alterar o próprio papel.
    assert not can(
        org_admin,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": owner_uid, "role": "owner"},
    )
    assert not can(
        org_admin,
        Action.DELETE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": owner_uid, "role": "owner"},
    )
    assert not can(
        org_admin,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": admin_uid, "role": "admin"},
    )

    # Admin pode alterar/remover membros comuns e sair da própria org.
    assert can(
        org_admin,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_uid, "role": "member"},
    )
    assert can(
        org_admin,
        Action.DELETE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_uid, "role": "member"},
    )
    assert can(
        org_admin,
        Action.DELETE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": admin_uid, "role": "admin"},
    )

    # Owner pode gerenciar qualquer membro (inclusive outro owner) e editar/deletar a org.
    assert can(
        owner,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": admin_uid, "role": "admin"},
    )
    assert can(owner, Action.UPDATE, Resource.ORGANIZATION, {"org_id": org_id})
    assert can(owner, Action.DELETE, Resource.ORGANIZATION, {"org_id": org_id})
    assert can(org_admin, Action.UPDATE, Resource.ORGANIZATION, {"org_id": org_id})
    assert not can(org_admin, Action.DELETE, Resource.ORGANIZATION, {"org_id": org_id})


def test_sql_filter_used_params_handles_delimiters_without_prefix_collision() -> None:
    params = {"perm_1": "a", "perm_10": "b", "perm_2": "c"}
    assert _filter_used_params("id IN (:perm_10)", params) == {"perm_10": "b"}
    assert _filter_used_params("id = :perm_1", params) == {"perm_1": "a"}
    assert _filter_used_params("id IN (:perm_1, :perm_2)", params) == {
        "perm_1": "a",
        "perm_2": "c",
    }
