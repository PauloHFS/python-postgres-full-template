"""Autorização, step-up auth e travas LGPD em rotas de users (AD-008: sem banco)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.dependencies.utils import get_dependant, request_params_to_args
from fastapi.routing import APIRoute
from starlette.responses import Response

from app.api.deps import AuthenticatedUser, SessionContext
from app.api.v1.endpoints.users import delete_user, router
from app.permissions import Actor, PermissionDenied, Role
from app.services import users as users_service
from app.services.errors import NotFoundError


def _route(method: str, path: str) -> APIRoute:
    for route in router.routes:
        if (
            isinstance(route, APIRoute)
            and route.path == path
            and route.methods is not None
            and method in route.methods
        ):
            return route
    raise AssertionError(f"rota {method} {path} não encontrada")


def _dependency_calls(route: APIRoute) -> list[Any]:
    return [dep.call for dep in route.dependant.dependencies]


def test_list_users_declares_authz_dependency() -> None:
    assert _dependency_calls(_route("GET", ""))


def test_export_me_declares_rate_limit_dependency() -> None:
    assert _dependency_calls(_route("GET", "/me/export"))


def test_enqueue_email_declares_authz_dependency() -> None:
    assert _dependency_calls(_route("POST", "/enqueue-email"))


def _path_param_result(value: str) -> tuple[Any, Any]:
    dependant = get_dependant(path="/users/{user_id}", call=delete_user)
    return request_params_to_args(dependant.path_params, {"user_id": value})


def test_delete_user_rejects_malformed_uuid_on_the_boundary() -> None:
    values, errors = _path_param_result("not-a-uuid")
    assert not values
    assert errors
    assert errors[0]["loc"] == ("path", "user_id")
    assert errors[0]["type"] == "uuid_parsing"


def test_delete_user_accepts_uuid_path_param() -> None:
    user_id = UUID("00000000-0000-0000-0000-000000000001")
    values, errors = _path_param_result(str(user_id))
    assert not errors
    assert values == {"user_id": user_id}


class _FakeResult:
    def __init__(self, row: dict[str, Any] | None = None, first_val: Any = None) -> None:
        self._row = row
        self._first_val = first_val

    def mappings(self) -> _FakeResult:
        return self

    def first(self) -> Any:
        return self._row if self._row is not None else self._first_val


class _FakeSession:
    def __init__(
        self,
        *,
        user_row: dict[str, Any] | None = None,
        shared_owner: Any = None,
    ) -> None:
        self._user_row = user_row
        self._shared_owner = shared_owner
        self.committed = False

    async def execute(self, sql: Any, *_args: Any, **_kwargs: Any) -> _FakeResult:
        sql_text = str(sql)
        if "FROM users WHERE id = :id FOR UPDATE" in sql_text:
            return _FakeResult(row=self._user_row)
        if "FROM memberships m1" in sql_text:
            return _FakeResult(first_val=self._shared_owner)
        return _FakeResult()

    async def commit(self) -> None:
        self.committed = True


def _ctx(user_id: UUID, *, reauth_at: datetime | None) -> SessionContext:
    now = datetime.now(UTC)
    auth_user = AuthenticatedUser(
        id=user_id,
        email="u@example.com",
        password_hash="x",
        full_name="User",
        status="active",
        is_active=True,
        is_superuser=False,
        email_verified_at=None,
        totp_enabled=False,
        totp_secret_enc=None,
        totp_confirmed_at=None,
        created_at=now,
        updated_at=now,
    )
    return SessionContext(
        user=auth_user,
        session_id=UUID("00000000-0000-0000-0000-000000000099"),
        token_hash="th",
        reauth_at=reauth_at,
    )


async def test_delete_user_forbids_other_regular_user() -> None:
    caller_id = UUID("00000000-0000-0000-0000-000000000001")
    actor = Actor(id=caller_id, role=Role.MEMBER, is_active=True)
    with pytest.raises(PermissionDenied):
        await delete_user(
            UUID("00000000-0000-0000-0000-000000000002"),
            _ctx(caller_id, reauth_at=None),
            actor,
            _FakeSession(),  # type: ignore[arg-type]
            Response(),
        )


async def test_delete_user_returns_404_when_user_not_found() -> None:
    admin_id = UUID("00000000-0000-0000-0000-000000000001")
    actor = Actor(id=admin_id, role=Role.ADMIN, is_active=True)
    with pytest.raises(NotFoundError):
        await delete_user(
            UUID("00000000-0000-0000-0000-000000000002"),
            _ctx(admin_id, reauth_at=None),
            actor,
            _FakeSession(user_row=None),  # type: ignore[arg-type]
            Response(),
        )


async def test_delete_own_user_requires_step_up_auth() -> None:
    user_id = UUID("00000000-0000-0000-0000-000000000001")
    actor = Actor(id=user_id, role=Role.MEMBER, is_active=True)
    with pytest.raises(HTTPException) as exc:
        await delete_user(
            user_id,
            _ctx(user_id, reauth_at=None),
            actor,
            _FakeSession(user_row={"id": user_id, "status": "active", "legal_hold_until": None}),  # type: ignore[arg-type]
            Response(),
        )
    assert exc.value.status_code == 401
    assert exc.value.detail == "reauthentication required"


async def test_delete_user_blocks_active_legal_hold() -> None:
    admin_id = UUID("00000000-0000-0000-0000-000000000001")
    target_id = UUID("00000000-0000-0000-0000-000000000002")
    actor = Actor(id=admin_id, role=Role.ADMIN, is_active=True)
    session = _FakeSession(
        user_row={
            "id": target_id,
            "status": "active",
            "legal_hold_until": datetime.now(UTC) + timedelta(days=30),
        }
    )
    with pytest.raises(HTTPException) as exc:
        await users_service.delete_user(session, actor, target_id)  # type: ignore[arg-type]
    assert exc.value.status_code == 409
    assert exc.value.detail == "account under legal hold"


async def test_delete_user_owner_succeeds_with_recent_reauth() -> None:
    user_id = UUID("00000000-0000-0000-0000-000000000001")
    actor = Actor(id=user_id, role=Role.MEMBER, is_active=True)
    session = _FakeSession(
        user_row={"id": user_id, "status": "active", "legal_hold_until": None},
    )
    response = Response()

    await delete_user(
        user_id,
        _ctx(user_id, reauth_at=datetime.now(UTC)),
        actor,
        session,  # type: ignore[arg-type]
        response,
    )
    assert session.committed is True
    assert "set-cookie" in response.headers
