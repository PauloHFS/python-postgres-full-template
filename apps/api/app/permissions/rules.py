"""REGRAS — ÚNICA fonte de verdade das permissões.

Para mudar quem pode o quê, edite SÓ este arquivo (+ teste). Regras são
somente-permissivas (deny-by-default): sem regra aplicável, nega. Várias regras
aplicáveis se somam (OR; `fields` faz união).

Persistência: em código, de propósito. Permissões deste template são estáticas e
revisadas em PR; tabela/JSON só se um dia houver UI para editar papéis.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.permissions.conditions import (
    ALWAYS,
    Cond,
    actor,
    all_of,
    any_of,
    eq,
    lit,
    ne,
    not_,
    res,
)
from app.permissions.types import Action, OrgRole, Resource, Role


class Rule(BaseModel):
    """Concede `action` sobre `resource` aos `roles` quando `when` for verdadeira.

    `fields`: colunas que a regra libera para `read`/`update`; `None` = todas.
    """

    model_config = ConfigDict(frozen=True)

    resource: Resource
    action: Action
    roles: frozenset[Role]
    when: Cond = ALWAYS
    fields: frozenset[str] | None = None


_ADMIN = frozenset({Role.ADMIN})
_MEMBER = frozenset({Role.MEMBER})
_ALL_ROLES = frozenset({Role.ADMIN, Role.MEMBER})
_IS_SELF = eq(res("id"), actor("id"))

# Multi-tenancy: exige org ativa no ator (`org_id != None`) e pertencente à mesma org.
_HAS_ACTIVE_ORG = not_(eq(actor("org_id"), lit(None)))
_SAME_ORG = all_of(_HAS_ACTIVE_ORG, eq(res("org_id"), actor("org_id")))
_IS_ORG_OWNER = eq(actor("org_role"), lit(OrgRole.OWNER.value))
_IS_ORG_ADMIN = eq(actor("org_role"), lit(OrgRole.ADMIN.value))
_IS_ORG_ADMIN_OR_OWNER = any_of(_IS_ORG_OWNER, _IS_ORG_ADMIN)
_TARGET_NOT_OWNER = ne(res("role"), lit(OrgRole.OWNER.value))

RULES: tuple[Rule, ...] = (
    # --- user -------------------------------------------------------------
    Rule(resource=Resource.USER, action=Action.LIST, roles=_ADMIN),
    Rule(resource=Resource.USER, action=Action.READ, roles=_ADMIN),
    Rule(resource=Resource.USER, action=Action.READ, roles=_MEMBER, when=_IS_SELF),
    Rule(resource=Resource.USER, action=Action.DELETE, roles=_ADMIN),
    Rule(resource=Resource.USER, action=Action.DELETE, roles=_MEMBER, when=_IS_SELF),
    # Campos mutáveis (granularidade de coluna): todos editam o próprio nome;
    # admin edita o nome de qualquer um e promove/desativa OUTRAS contas — nunca
    # a si mesmo (evita "apagar o último admin" por engano).
    Rule(
        resource=Resource.USER,
        action=Action.UPDATE,
        roles=_MEMBER,
        when=_IS_SELF,
        fields=frozenset({"full_name"}),
    ),
    Rule(
        resource=Resource.USER,
        action=Action.UPDATE,
        roles=_ADMIN,
        fields=frozenset({"full_name"}),
    ),
    Rule(
        resource=Resource.USER,
        action=Action.UPDATE,
        roles=_ADMIN,
        when=ne(res("id"), actor("id")),
        fields=frozenset({"is_active", "is_superuser"}),
    ),
    # --- email (disparo de job) -------------------------------------------
    Rule(resource=Resource.EMAIL, action=Action.CREATE, roles=_ADMIN),
    # --- organization (multi-tenant) --------------------------------------
    Rule(resource=Resource.ORGANIZATION, action=Action.LIST, roles=_ALL_ROLES),
    Rule(resource=Resource.ORGANIZATION, action=Action.CREATE, roles=_ALL_ROLES),
    Rule(resource=Resource.ORGANIZATION, action=Action.READ, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(
        resource=Resource.ORGANIZATION,
        action=Action.UPDATE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
        fields=frozenset({"name", "slug"}),
    ),
    Rule(
        resource=Resource.ORGANIZATION,
        action=Action.DELETE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_OWNER),
    ),
    # --- membership (membros da organização ativa) ------------------------
    Rule(resource=Resource.MEMBERSHIP, action=Action.LIST, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(resource=Resource.MEMBERSHIP, action=Action.READ, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.CREATE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.UPDATE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_OWNER),
        fields=frozenset({"role"}),
    ),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.UPDATE,
        roles=_ALL_ROLES,
        when=all_of(
            _SAME_ORG,
            _IS_ORG_ADMIN,
            _TARGET_NOT_OWNER,
            ne(res("user_id"), actor("id")),
        ),
        fields=frozenset({"role"}),
    ),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.DELETE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_OWNER),
    ),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.DELETE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN, _TARGET_NOT_OWNER),
    ),
    Rule(
        resource=Resource.MEMBERSHIP,
        action=Action.DELETE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, eq(res("user_id"), actor("id"))),
    ),
    # --- api_key (M2M / mobile por organização) ---------------------------
    Rule(
        resource=Resource.API_KEY,
        action=Action.LIST,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    Rule(
        resource=Resource.API_KEY,
        action=Action.READ,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    Rule(
        resource=Resource.API_KEY,
        action=Action.CREATE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    Rule(
        resource=Resource.API_KEY,
        action=Action.DELETE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    # --- file (Object Storage S3/R2 por organização) ----------------------
    Rule(resource=Resource.FILE, action=Action.LIST, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(resource=Resource.FILE, action=Action.READ, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(resource=Resource.FILE, action=Action.CREATE, roles=_ALL_ROLES, when=_SAME_ORG),
    Rule(resource=Resource.FILE, action=Action.DELETE, roles=_ALL_ROLES, when=_SAME_ORG),
    # --- billing (assinatura e uso por organização) -----------------------
    Rule(
        resource=Resource.BILLING,
        action=Action.READ,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_ADMIN_OR_OWNER),
    ),
    Rule(
        resource=Resource.BILLING,
        action=Action.UPDATE,
        roles=_ALL_ROLES,
        when=all_of(_SAME_ORG, _IS_ORG_OWNER),
    ),
)


# ----------------------------------------------------------------------------
# Mapa recurso → colunas, para o compilador SQL (whitelist: só estes
# identificadores entram em SQL; o resto vira bind param).
# ----------------------------------------------------------------------------
SqlType = Literal["uuid", "boolean", "text", "integer"]


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    sql_type: SqlType


RESOURCE_COLUMNS: dict[Resource, dict[str, Column]] = {
    Resource.USER: {
        "id": Column("id", "uuid"),
        "is_active": Column("is_active", "boolean"),
        "is_superuser": Column("is_superuser", "boolean"),
    },
    Resource.EMAIL: {},
    Resource.ORGANIZATION: {
        "id": Column("id", "uuid"),
        "org_id": Column("id", "uuid"),
    },
    Resource.MEMBERSHIP: {
        "id": Column("id", "uuid"),
        "org_id": Column("org_id", "uuid"),
        "user_id": Column("user_id", "uuid"),
        "role": Column("role", "text"),
    },
    Resource.API_KEY: {
        "id": Column("id", "uuid"),
        "org_id": Column("org_id", "uuid"),
    },
    Resource.FILE: {
        "id": Column("id", "uuid"),
        "org_id": Column("org_id", "uuid"),
    },
    Resource.BILLING: {
        "id": Column("id", "uuid"),
        "org_id": Column("org_id", "uuid"),
    },
}
