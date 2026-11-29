"""UserOut aceita tanto `AuthenticatedUser` quanto dict row do SQLAlchemy Core."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.api.deps import AuthenticatedUser
from app.api.schemas import UserOut


def test_userout_model_validate_from_authenticated_user() -> None:
    uid = uuid4()
    now = datetime.now(UTC)
    user = AuthenticatedUser(
        id=uid,
        email="a@b.com",
        password_hash="x",
        full_name="A",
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

    out = UserOut.model_validate(user)

    assert out.id == uid
    assert out.email == "a@b.com"


def test_userout_from_dict_row() -> None:
    uid = uuid4()
    row: dict[str, Any] = {
        "id": uid,
        "email": "a@b.com",
        "full_name": None,
        "is_active": True,
        "is_superuser": False,
    }

    out = UserOut(**row)

    assert out.id == uid
