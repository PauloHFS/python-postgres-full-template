"""Testes unitários de `PageOut` e `execute_scoped_page`."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.api.schemas import build_page
from app.db.pagination import execute_scoped_page
from app.permissions import Action, Actor, OrgRole, Resource, Role, to_sql


class _FakeResult:
    def __init__(
        self, *, scalar: int | None = None, rows: list[dict[str, Any]] | None = None
    ) -> None:
        self._scalar = scalar
        self._rows = rows or []

    def scalar_one(self) -> int | None:
        return self._scalar

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeSession:
    def __init__(self, total: int, rows: list[dict[str, Any]]) -> None:
        self.total = total
        self.rows = rows
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        sql = str(stmt)
        self.calls.append((sql, dict(params or {})))
        if len(self.calls) == 1:
            return _FakeResult(scalar=self.total)
        return _FakeResult(rows=self.rows)


def test_build_page_computes_has_more() -> None:
    p1 = build_page(["a", "b"], total=5, limit=2, offset=0)
    assert p1.has_more is True
    assert p1.total == 5

    p2 = build_page(["e"], total=5, limit=2, offset=4)
    assert p2.has_more is False

    empty_items: list[str] = []
    empty_beyond = build_page(empty_items, total=5, limit=2, offset=10)
    assert empty_beyond.has_more is False
    assert empty_beyond.total == 5


async def test_execute_scoped_page_applies_scope_and_params() -> None:
    org_id = uuid4()
    actor = Actor(id=uuid4(), role=Role.MEMBER, org_id=org_id, org_role=OrgRole.ADMIN)
    scope = to_sql(actor, Action.READ, Resource.FILE)
    fake_rows = [{"id": str(uuid4()), "filename": "a.pdf"}]
    session = _FakeSession(total=7, rows=fake_rows)

    rows, total = await execute_scoped_page(
        session,  # type: ignore[arg-type]
        scope=scope,
        count_sql="SELECT COUNT(*)::int FROM stored_files WHERE __SCOPE__ AND org_id = :oid",
        list_sql=(
            "SELECT id, filename FROM stored_files "
            "WHERE __SCOPE__ AND org_id = :oid LIMIT :lim OFFSET :off"
        ),
        params={"oid": org_id},
        limit=25,
        offset=50,
    )

    assert total == 7
    assert rows == fake_rows
    assert len(session.calls) == 2
    assert "__SCOPE__" not in session.calls[0][0]
    assert "__SCOPE__" not in session.calls[1][0]
    assert session.calls[0][1]["oid"] == org_id
    assert session.calls[1][1]["lim"] == 25
    assert session.calls[1][1]["off"] == 50
