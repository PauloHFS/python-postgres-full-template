"""Testes do script de bootstrap `scripts/init-template.sh`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "init-template.sh"

_FILES_TO_COPY = (
    "AGENTS.md",
    ".env.example",
    "docker-compose.yml",
    "apps/api/pyproject.toml",
    "apps/web/package.json",
    "apps/web/index.html",
)


def _seed_temp_repo(tmp_path: Path) -> Path:
    for rel in _FILES_TO_COPY:
        src = REPO_ROOT / rel
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    agents = tmp_path / "AGENTS.md"
    agents_text = agents.read_text(encoding="utf-8")
    if "TEMPLATE-ONLY:START" not in agents_text:
        agents.write_text(
            agents_text
            + "\n<!-- TEMPLATE-ONLY:START -->\n## 6. Modo template\n<!-- TEMPLATE-ONLY:END -->\n",
            encoding="utf-8",
        )
    return tmp_path


def test_init_template_renames_and_removes_template_only(tmp_path: Path) -> None:
    repo = _seed_temp_repo(tmp_path)
    res = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--target-dir",
            str(repo),
            "--name",
            "Acme App",
            "--slug",
            "acme_app",
            "--email-from",
            "Acme <noreply@acme.com>",
            "--web-origin",
            "https://app.acme.com",
            "--no-lock",
            "--yes",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "TEMPLATE-ONLY" not in agents_text
    assert "## 6. Modo template" not in agents_text

    pyproject_text = (repo / "apps/api/pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "acme_app-api"' in pyproject_text

    pkg = json.loads((repo / "apps/web/package.json").read_text(encoding="utf-8"))
    assert pkg["name"] == "acme_app-web"
    assert pkg["overrides"]["@hookform/resolvers"]["effect"] == "4.0.0"

    html_text = (repo / "apps/web/index.html").read_text(encoding="utf-8")
    assert "<title>Acme App</title>" in html_text

    compose_text = (repo / "docker-compose.yml").read_text(encoding="utf-8")
    assert "name: acme_app\n" in compose_text
    assert "${APP_IMAGE:-acme_app:local}" in compose_text

    env_example_text = (repo / ".env.example").read_text(encoding="utf-8")
    assert 'APP_NAME="Acme App"' in env_example_text
    assert "APP_SLUG=acme_app" in env_example_text
    assert "BACKUP_DIR=/tmp/acme_app-backups" in env_example_text

    env_text = (repo / ".env").read_text(encoding="utf-8")
    assert "WEB_ORIGIN=https://app.acme.com" in env_text
    secret_line = next(line for line in env_text.splitlines() if line.startswith("SECRET_KEY="))
    assert len(secret_line.split("=", 1)[1]) >= 32
    pg_line = next(line for line in env_text.splitlines() if line.startswith("POSTGRES_PASSWORD="))
    assert pg_line.split("=", 1)[1] not in {"", "app"}


def test_init_template_rejects_invalid_slug_and_supports_dry_run(tmp_path: Path) -> None:
    repo = _seed_temp_repo(tmp_path)

    bad = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--target-dir",
            str(repo),
            "--name",
            "Bad App",
            "--slug",
            "Invalid Slug!",
            "--no-lock",
            "--yes",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0

    dry = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--target-dir",
            str(repo),
            "--name",
            "Dry App",
            "--slug",
            "dry-app",
            "--no-lock",
            "--dry-run",
            "--yes",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert not (repo / ".env").exists()
    assert "TEMPLATE-ONLY" in (repo / "AGENTS.md").read_text(encoding="utf-8")
