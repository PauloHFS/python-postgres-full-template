"""Vocabulário fechado da autorização: papéis, ações, recursos e o ator.

Tudo é `StrEnum`: o OpenAPI gera uniões literais no TypeScript, então o front
não consegue pedir uma ação/recurso que o backend desconhece (tipagem estrita
ponta a ponta).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast
from uuid import UUID

Scalar = str | int | bool | None


class Role(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class OrgRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"


class Action(StrEnum):
    CREATE = "create"
    READ = "read"
    LIST = "list"
    UPDATE = "update"
    DELETE = "delete"


class Resource(StrEnum):
    USER = "user"
    EMAIL = "email"
    ORGANIZATION = "organization"
    MEMBERSHIP = "membership"
    API_KEY = "api_key"
    FILE = "file"
    BILLING = "billing"


@dataclass(frozen=True, slots=True)
class Actor:
    """Quem está agindo. Atributos expostos às regras: `id`, `role`, `is_active`, `org_id`, `org_role`."""

    id: UUID
    role: Role
    is_active: bool = True
    org_id: UUID | None = None
    org_role: OrgRole | None = None

    def attrs(self) -> dict[str, Scalar]:
        return {
            "id": str(self.id),
            "role": self.role.value,
            "is_active": self.is_active,
            "org_id": str(self.org_id) if self.org_id is not None else None,
            "org_role": self.org_role.value if self.org_role is not None else None,
        }


def actor_from_user(
    user: Any,
    *,
    org_id: UUID | None = None,
    org_role: OrgRole | str | None = None,
) -> Actor:
    """Papel global derivado de `users.is_superuser` + papel da organização ativa."""
    uid = user.id
    is_super = bool(getattr(user, "is_superuser", False))
    is_act = bool(getattr(user, "is_active", True))
    resolved_org_role = (
        org_role if isinstance(org_role, OrgRole) or org_role is None else OrgRole(org_role)
    )
    return Actor(
        id=cast(UUID, uid),
        role=Role.ADMIN if is_super else Role.MEMBER,
        is_active=is_act,
        org_id=org_id,
        org_role=resolved_org_role,
    )
