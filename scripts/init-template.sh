#!/usr/bin/env bash
# =============================================================================
# Bootstrap do template para um novo projeto.
# Uso:
#   bash scripts/init-template.sh --name "Meu SaaS" --slug meu-saas --yes
#   just init-project --name "Meu SaaS" --slug meu-saas --yes
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_TARGET="$(cd "$SCRIPT_DIR/.." && pwd)"

TARGET_DIR="$DEFAULT_TARGET"
APP_NAME=""
APP_SLUG=""
EMAIL_FROM=""
WEB_ORIGIN=""
NO_LOCK=0
DRY_RUN=0
FORCE_ENV=0
ASSUME_YES=0

usage() {
  cat <<'EOF'
Uso: init-template.sh [opções]

Opções:
  --name <nome>          Nome legível da aplicação (ex.: "Meu SaaS")
  --slug <slug>          Slug técnico ^[a-z0-9][a-z0-9_-]*$ (ex.: meu_saas)
  --email-from <from>    Remetente padrão de e-mail (opcional)
  --web-origin <url>     WEB_ORIGIN inicial para .env (opcional)
  --target-dir <dir>     Diretório do repositório (default: raiz do repo)
  --force-env            Sobrescreve .env caso já exista
  --no-lock              Não executa uv lock / npm lock / web-types
  --dry-run              Mostra o que seria alterado sem modificar arquivos
  --yes, -y              Não pede confirmação interativa
  --help, -h             Exibe esta ajuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --name)
      APP_NAME="${2:-}"
      shift 2
      ;;
    --slug)
      APP_SLUG="${2:-}"
      shift 2
      ;;
    --email-from)
      EMAIL_FROM="${2:-}"
      shift 2
      ;;
    --web-origin)
      WEB_ORIGIN="${2:-}"
      shift 2
      ;;
    --target-dir)
      TARGET_DIR="${2:-}"
      shift 2
      ;;
    --force-env)
      FORCE_ENV=1
      shift
      ;;
    --no-lock)
      NO_LOCK=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --yes|-y)
      ASSUME_YES=1
      shift
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "Opção desconhecida: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$TARGET_DIR" ]]; then
  echo "Diretório alvo inexistente: $TARGET_DIR" >&2
  exit 1
fi
TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"

if [[ -z "$APP_NAME" ]]; then
  if [[ -t 0 && "$ASSUME_YES" -eq 0 ]]; then
    read -r -p "Nome da aplicação (ex.: Meu SaaS): " APP_NAME
  else
    echo "Erro: --name é obrigatório em modo não interativo." >&2
    exit 2
  fi
fi

if [[ -z "$APP_SLUG" ]]; then
  default_slug="$(printf '%s' "$APP_NAME" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g; s/^-+//; s/-+$//')"
  if [[ -t 0 && "$ASSUME_YES" -eq 0 ]]; then
    read -r -p "Slug da aplicação [${default_slug:-meu-saas}]: " APP_SLUG
    APP_SLUG="${APP_SLUG:-$default_slug}"
  else
    echo "Erro: --slug é obrigatório em modo não interativo." >&2
    exit 2
  fi
fi

APP_SLUG="$(printf '%s' "$APP_SLUG" | tr '[:upper:]' '[:lower:]' | xargs)"
if ! [[ "$APP_SLUG" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "Erro: slug inválido '$APP_SLUG'. Deve casar com ^[a-z0-9][a-z0-9_-]*$" >&2
  exit 2
fi

if [[ -z "$EMAIL_FROM" && -t 0 && "$ASSUME_YES" -eq 0 ]]; then
  read -r -p "EMAIL_FROM (enter para manter padrão): " EMAIL_FROM
fi

if [[ -z "$WEB_ORIGIN" && -t 0 && "$ASSUME_YES" -eq 0 ]]; then
  read -r -p "WEB_ORIGIN para .env (enter para manter http://localhost:5173): " WEB_ORIGIN
fi

if [[ "$ASSUME_YES" -eq 0 && "$DRY_RUN" -eq 0 && -t 0 ]]; then
  echo "Aplicando em: $TARGET_DIR"
  echo "  APP_NAME=$APP_NAME"
  echo "  APP_SLUG=$APP_SLUG"
  [[ -n "$EMAIL_FROM" ]] && echo "  EMAIL_FROM=$EMAIL_FROM"
  [[ -n "$WEB_ORIGIN" ]] && echo "  WEB_ORIGIN=$WEB_ORIGIN"
  read -r -p "Confirmar? [s/N] " confirm
  if [[ ! "$confirm" =~ ^[sSyY]$ ]]; then
    echo "Abortado."
    exit 1
  fi
fi

PYTHON_BIN="python3"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Erro: python3 é obrigatório para executar o bootstrap." >&2
  exit 1
fi

"$PYTHON_BIN" - "$TARGET_DIR" "$APP_NAME" "$APP_SLUG" "$EMAIL_FROM" "$WEB_ORIGIN" "$FORCE_ENV" "$DRY_RUN" <<'PYEOF'
from __future__ import annotations

import html
import json
import re
import secrets
import sys
from pathlib import Path

target = Path(sys.argv[1])
app_name = sys.argv[2].strip()
app_slug = sys.argv[3].strip().lower()
email_from = sys.argv[4].strip()
web_origin = sys.argv[5].strip()
force_env = sys.argv[6] == "1"
dry_run = sys.argv[7] == "1"


def write_or_report(path: Path, new_content: str, *, label: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == new_content:
        print(f"[skip] {label}: sem alterações")
        return
    if dry_run:
        print(f"[dry-run] atualizaria {label}")
        return
    path.write_text(new_content, encoding="utf-8")
    print(f"[ok] {label}")


# 1. apps/api/pyproject.toml
pyproject = target / "apps" / "api" / "pyproject.toml"
if pyproject.is_file():
    raw = pyproject.read_text(encoding="utf-8")
    updated = re.sub(
        r'(?m)^name\s*=\s*"[^"]+"',
        f'name = "{app_slug}-api"',
        raw,
        count=1,
    )
    write_or_report(pyproject, updated, label="apps/api/pyproject.toml")

# 2. apps/web/package.json
pkg_json = target / "apps" / "web" / "package.json"
if pkg_json.is_file():
    data = json.loads(pkg_json.read_text(encoding="utf-8"))
    data["name"] = f"{app_slug}-web"
    updated = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    write_or_report(pkg_json, updated, label="apps/web/package.json")

# 3. apps/web/index.html
index_html = target / "apps" / "web" / "index.html"
if index_html.is_file():
    raw = index_html.read_text(encoding="utf-8")
    updated = re.sub(
        r"<title>.*?</title>",
        f"<title>{html.escape(app_name)}</title>",
        raw,
        count=1,
        flags=re.DOTALL,
    )
    write_or_report(index_html, updated, label="apps/web/index.html")

# 4. docker-compose.yml
compose = target / "docker-compose.yml"
if compose.is_file():
    raw = compose.read_text(encoding="utf-8")
    updated = re.sub(r"(?m)^name:\s*\S+", f"name: {app_slug}", raw, count=1)
    updated = re.sub(
        r"\$\{APP_IMAGE:-[^}]+:local\}",
        f"${{APP_IMAGE:-{app_slug}:local}}",
        updated,
    )
    write_or_report(compose, updated, label="docker-compose.yml")

# 5. .env.example e .env
env_example = target / ".env.example"
if env_example.is_file():
    raw = env_example.read_text(encoding="utf-8")

    def set_env_line(src: str, key: str, value: str) -> str:
        quoted = f'"{value}"' if any(c in value for c in (" ", "<", ">")) else value
        if re.search(rf"(?m)^{re.escape(key)}=", src):
            return re.sub(rf"(?m)^{re.escape(key)}=.*$", f"{key}={quoted}", src, count=1)
        return src

    updated_example = set_env_line(raw, "APP_NAME", app_name)
    updated_example = set_env_line(updated_example, "APP_SLUG", app_slug)
    updated_example = set_env_line(updated_example, "BACKUP_DIR", f"/tmp/{app_slug}-backups")
    if email_from:
        updated_example = set_env_line(updated_example, "EMAIL_FROM", email_from)
    write_or_report(env_example, updated_example, label=".env.example")

    env_file = target / ".env"
    if not env_file.exists() or force_env:
        secret_key = secrets.token_urlsafe(48)
        pg_password = secrets.token_hex(16)
        env_content = set_env_line(updated_example, "SECRET_KEY", secret_key)
        env_content = set_env_line(env_content, "POSTGRES_PASSWORD", pg_password)
        if web_origin:
            env_content = set_env_line(env_content, "WEB_ORIGIN", web_origin)
        write_or_report(env_file, env_content, label=".env")
    else:
        print("[skip] .env: já existe (use --force-env para sobrescrever)")

# 6. AGENTS.md (remove bloco TEMPLATE-ONLY)
agents_md = target / "AGENTS.md"
if agents_md.is_file():
    raw = agents_md.read_text(encoding="utf-8")
    pattern = re.compile(
        r"\n?<!--\s*TEMPLATE-ONLY:START.*?-->.*?<!--\s*TEMPLATE-ONLY:END\s*-->\n?",
        flags=re.DOTALL,
    )
    updated = pattern.sub("\n", raw).rstrip() + "\n"
    write_or_report(agents_md, updated, label="AGENTS.md (remove TEMPLATE-ONLY)")
PYEOF

if [[ "$DRY_RUN" -eq 0 && "$NO_LOCK" -eq 0 ]]; then
  if command -v uv >/dev/null 2>&1 && [[ -f "$TARGET_DIR/apps/api/pyproject.toml" ]]; then
    echo "[run] uv lock"
    (cd "$TARGET_DIR/apps/api" && uv lock)
  else
    echo "[skip] uv lock (uv indisponível ou pyproject ausente)"
  fi

  if command -v npm >/dev/null 2>&1 && [[ -f "$TARGET_DIR/apps/web/package.json" ]]; then
    echo "[run] npm install --package-lock-only"
    (cd "$TARGET_DIR/apps/web" && npm install --package-lock-only)
  else
    echo "[skip] npm install --package-lock-only (npm indisponível ou package.json ausente)"
  fi

  if command -v just >/dev/null 2>&1 && [[ -f "$TARGET_DIR/justfile" ]]; then
    if [[ ! -x "$TARGET_DIR/apps/web/node_modules/.bin/openapi-typescript" ]] && command -v npm >/dev/null 2>&1; then
      echo "[run] npm ci (apps/web)"
      (cd "$TARGET_DIR/apps/web" && npm ci)
    fi
    if [[ -x "$TARGET_DIR/apps/web/node_modules/.bin/openapi-typescript" ]]; then
      echo "[run] just web-types && just check-schema"
      (cd "$TARGET_DIR" && just web-types && just check-schema)
    else
      echo "[skip] just web-types && just check-schema (openapi-typescript ausente; rode: just web-install && just web-types)"
    fi
  fi
fi

echo "Bootstrap concluído."
