"""Testes de integração de enfileiramento Procrastinate + DLQ no Postgres."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.app import app as procrastinate_app
from app.jobs.app import defer_job
from app.jobs.tasks.email import send_email

pytestmark = pytest.mark.integration


async def test_defer_job_inserts_into_procrastinate_jobs(db_session: AsyncSession) -> None:
    async with procrastinate_app.open_async():
        job_id = await defer_job(
            send_email,
            to="dest@example.com",
            subject="Teste",
            text="Corpo",
        )
    assert isinstance(job_id, int)
    row = (
        (
            await db_session.execute(
                text(
                    "SELECT id, queue_name, task_name, status FROM procrastinate_jobs WHERE id = :id"
                ),
                {"id": job_id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["queue_name"] == "email"
    assert row["task_name"] == "email.send"
    assert row["status"] == "todo"
