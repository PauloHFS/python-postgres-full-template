"""Schemas Pydantic compartilhados.

Centraliza os modelos de entrada/saída usados em mais de um endpoint —
gera um OpenAPI limpo e tipos TS coerentes no front.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.core.config import settings


def _max_72_utf8_bytes(value: str) -> str:
    """bcrypt só considera 72 bytes; rejeitar aqui evita truncamento silencioso."""
    if len(value.encode("utf-8")) > 72:
        raise ValueError("senha deve ter no máximo 72 bytes UTF-8")
    return value


# min_length vem de settings (não hardcode) para não divergir de hash_password;
# max_length=72 em caracteres é o teto do bcrypt, e o AfterValidator garante o
# teto em BYTES (um caractere multibyte pode ocupar mais de um byte).
# Settings valida password_min_length <= 72 no boot (fail-fast).
Password = Annotated[
    str,
    Field(min_length=settings.password_min_length, max_length=72),
    AfterValidator(_max_72_utf8_bytes),
]


class StepUpIn(BaseModel):
    """Confirmação de senha para operações sensíveis (step-up auth)."""

    current_password: Password


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    full_name: str | None
    is_active: bool
    is_superuser: bool
    email_verified_at: datetime | None = None
    active_org_id: UUID | None = None
    has_password: bool = True


class UserUpdateIn(BaseModel):
    """PATCH parcial: só os campos enviados mudam (e só os que a política libera)."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    is_superuser: bool | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> UserUpdateIn:
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        return self


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    db: bool


class OkOut(BaseModel):
    ok: bool


class PageOut[T](BaseModel):
    """Envelope padrão de listagens paginadas."""

    items: list[T]
    total: int
    limit: int
    offset: int
    has_more: bool


def build_page[T](items: list[T], *, total: int, limit: int, offset: int) -> PageOut[T]:
    return PageOut(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


class UserExportProfileOut(BaseModel):
    id: UUID
    email: EmailStr
    full_name: str | None
    is_active: bool
    email_verified_at: datetime | None
    totp_enabled: bool
    created_at: datetime


class UserExportOrgOut(BaseModel):
    org_id: UUID
    name: str
    slug: str
    role: str
    joined_at: datetime


class UserExportSessionOut(BaseModel):
    id: UUID
    user_agent: str | None
    ip: str | None
    created_at: datetime
    last_seen: datetime
    expires_at: datetime


class UserExportPasskeyOut(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    last_used_at: datetime | None


class UserExportIdentityOut(BaseModel):
    id: UUID
    provider: str
    created_at: datetime
    last_login_at: datetime | None = None


class UserDataExportOut(BaseModel):
    exported_at: datetime
    profile: UserExportProfileOut
    organizations: list[UserExportOrgOut]
    sessions: list[UserExportSessionOut]
    passkeys: list[UserExportPasskeyOut]
    identities: list[UserExportIdentityOut] = []
