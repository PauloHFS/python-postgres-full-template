"""Testes de integração de rate limiting contra Postgres real."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.core.jobs import JobRateLimitExceeded, check_job_rate_limit
from app.core.ratelimit import enforce_account_limit, hit

pytestmark = pytest.mark.integration


async def test_ratelimit_hit_increments_and_account_limit_blocks() -> None:
    c1, _ = await hit("198.51.100.1:auth.login", limit=2, window_s=60)
    c2, _ = await hit("198.51.100.1:auth.login", limit=2, window_s=60)
    c3, _ = await hit("198.51.100.1:auth.login", limit=2, window_s=60)
    assert (c1, c2, c3) == (1, 2, 3)

    await enforce_account_limit("login", "Alice@Example.com", limit=2, window_s=60)
    await enforce_account_limit("login", "alice@example.com", limit=2, window_s=60)
    with pytest.raises(HTTPException) as exc:
        await enforce_account_limit("login", "ALICE@example.com", limit=2, window_s=60)
    assert exc.value.status_code == 429


async def test_job_rate_limit_blocks_above_threshold() -> None:
    assert await check_job_rate_limit("email.send", "user-1", limit=2, window_s=60) == 1
    assert await check_job_rate_limit("email.send", "user-1", limit=2, window_s=60) == 2
    with pytest.raises(JobRateLimitExceeded):
        await check_job_rate_limit("email.send", "user-1", limit=2, window_s=60)
