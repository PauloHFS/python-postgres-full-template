"""Fallback da SPA não pode engolir rotas /api/* inexistentes."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest

from app.core import config


def test_api_prefix_returns_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "index.html").write_text("<html></html>")
    monkeypatch.setattr(config.settings, "spa_dist_path", str(tmp_path))

    main = importlib.reload(importlib.import_module("app.main"))

    assert tmp_path == main.SPA_DIST
    response = asyncio.run(main.spa_fallback("api/v1/nonexistent"))

    assert response.status_code == 404
    assert json.loads(response.body) == {"detail": "not found"}
