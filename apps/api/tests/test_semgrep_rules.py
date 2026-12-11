"""Testes das regras offline do Semgrep (`semgrep.yml`)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SEMGREP_CONFIG = REPO_ROOT / "semgrep.yml"

EXPECTED_RULES = frozenset(
    {
        "no-orm-query-in-routes",
        "no-dynamic-sql-text",
        "fastapi-response-model-required",
        "no-wildcard-cors",
        "ts-no-explicit-any",
        "multitenant-list-requires-scope",
        "no-raw-scope-placeholder",
        "no-is-superuser-check-in-endpoints",
        "no-authorize-in-endpoints",
        "no-chained-await-execute",
        "no-dict-response-model",
        "no-base-http-middleware",
        "no-print-in-app",
        "no-os-environ-in-app",
    }
)


def _find_semgrep() -> str | None:
    found = shutil.which("semgrep")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "semgrep"
    return str(candidate) if candidate.is_file() else None


def _require_semgrep() -> str:
    """Falha em vez de pular: sem o binário o gate das regras não é exercitado.

    `skip` aqui escondia exatamente o problema que este teste existe para
    pegar — as regras do `semgrep.yml` nunca eram provadas no CI.
    """
    semgrep_bin = _find_semgrep()
    if semgrep_bin is None:
        pytest.fail(
            "semgrep não encontrado no PATH: o teste das regras do semgrep.yml "
            "não pode ser provado. Instale com `uv tool install "
            "semgrep==${SEMGREP_VERSION:-1.182.1}` (o CI instala no job backend)."
        )
    return semgrep_bin


def test_semgrep_yml_contains_all_expected_rules_as_errors() -> None:
    text = SEMGREP_CONFIG.read_text(encoding="utf-8")
    rule_ids = set(re.findall(r"^\s*-\s+id:\s+([a-z0-9-]+)\s*$", text, flags=re.MULTILINE))
    assert EXPECTED_RULES.issubset(rule_ids)
    severities = re.findall(r"^\s*severity:\s+(\w+)\s*$", text, flags=re.MULTILINE)
    assert len(severities) == len(rule_ids)
    assert all(sev == "ERROR" for sev in severities)


def _scan_temp_tree(semgrep_bin: str, root: Path) -> dict[str, set[str]]:
    env = os.environ.copy()
    env["SEMGREP_SEND_METRICS"] = "off"
    env["SEMGREP_USER_LOG_FILE"] = str(root / "semgrep.log")
    env["HOME"] = str(root)
    res = subprocess.run(
        [
            semgrep_bin,
            "scan",
            "--config",
            str(SEMGREP_CONFIG),
            "--no-git-ignore",
            "--json",
            ".",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode in {0, 1}, f"semgrep falhou: {res.stderr}"
    payload = cast(dict[str, Any], json.loads(res.stdout))
    by_file: dict[str, set[str]] = {}
    for item in cast(list[dict[str, Any]], payload.get("results", [])):
        p = Path(str(item["path"]))
        rel = p.relative_to(root).as_posix() if p.is_absolute() else p.as_posix()
        by_file.setdefault(rel, set()).add(str(item["check_id"]).split(".")[-1])
    return by_file


def test_semgrep_new_rules_positive_and_negative(tmp_path: Path) -> None:
    semgrep_bin = _require_semgrep()

    files: dict[str, str] = {
        "apps/api/app/services/bad_service.py": (
            "from sqlalchemy import text\n"
            "async def list_items(session, actor: Actor):\n"
            "    rows = (await session.execute(text('SELECT 1'))).mappings().all()\n"
            "    return rows\n"
        ),
        "apps/api/app/services/good_service.py": (
            "from app.permissions import to_sql\n"
            "async def list_items(session, actor: Actor):\n"
            "    scope = to_sql(actor, 'read', 'file')\n"
            "    rows = (await session.execute(scope.apply('SELECT 1 WHERE __SCOPE__'))).mappings().all()\n"
            "    return rows\n"
        ),
        "apps/api/app/services/bad_scope.py": (
            "from sqlalchemy import text\n"
            "async def query_bad(session):\n"
            "    return await session.execute(text('SELECT * FROM items WHERE __SCOPE__'))\n"
        ),
        "apps/api/app/services/bad_chain.py": (
            "from sqlalchemy import text\n"
            "async def get_one(session):\n"
            "    return await session.execute(text('SELECT 1')).mappings().first()\n"
        ),
        "apps/api/app/api/v1/endpoints/bad_ep.py": (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/bad', response_model=dict)\n"
            "async def bad(user):\n"
            "    if user.is_superuser:\n"
            "        authorize(user, 'read', 'user')\n"
            "    return {}\n"
        ),
        "apps/api/app/core/bad_infra.py": (
            "import os\n"
            "from starlette.middleware.base import BaseHTTPMiddleware\n"
            "VAL = os.environ.get('FOO')\n"
            "print('debug', BaseHTTPMiddleware)\n"
        ),
    }

    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    hits = _scan_temp_tree(semgrep_bin, tmp_path)

    assert "multitenant-list-requires-scope" in hits.get(
        "apps/api/app/services/bad_service.py", set()
    )
    assert "multitenant-list-requires-scope" not in hits.get(
        "apps/api/app/services/good_service.py", set()
    )
    assert "no-raw-scope-placeholder" in hits.get("apps/api/app/services/bad_scope.py", set())
    assert "no-chained-await-execute" in hits.get("apps/api/app/services/bad_chain.py", set())

    ep_hits = hits.get("apps/api/app/api/v1/endpoints/bad_ep.py", set())
    assert "no-dict-response-model" in ep_hits
    assert "no-is-superuser-check-in-endpoints" in ep_hits
    assert "no-authorize-in-endpoints" in ep_hits

    infra_hits = hits.get("apps/api/app/core/bad_infra.py", set())
    assert "no-base-http-middleware" in infra_hits
    assert "no-os-environ-in-app" in infra_hits
    assert "no-print-in-app" in infra_hits
