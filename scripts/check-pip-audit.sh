#!/usr/bin/env bash
# Gate de auditoria de dependencias de PRODUCAO do backend.
#
# Por que existe: o venv que `uv sync --no-dev` cria NAO contem `pip` nem
# `setuptools`, que sao justamente as dependencias privilegiadas que rodam no
# container. Auditar esse site-packages media um ambiente que nao e o runtime.
#
# O que faz: exporta a arvore de producao que de fato vai para a imagem
# (`uv export --no-dev`) e audita ESSE requirements.
#
# Fail-closed: se o export falhar, vier vazio, ou o pip-audit nao conseguir
# rodar, o gate reprova. "Nao consegui verificar" nunca e "esta tudo bem".
#
# Uso:  bash scripts/check-pip-audit.sh [caminho/para/requirements.txt]
#       (sem argumento: exporta de apps/api)
#
# Saida: 0 = sem vulnerabilidades conhecidas; != 0 = reprovado.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API_DIR="$REPO_ROOT/apps/api"
PIP_AUDIT_VERSION="${PIP_AUDIT_VERSION:-2.10.1}"

REQ="${1:-}"
# Guardado para distinguir "exportamos do projeto" (precisa de dezenas de
# pacotes) de "recebemos um requirements explicito" (pode ser pequeno).
REQ_EH_EXPORT=""

cleanup() {
    if [[ -n "${TMP_REQ:-}" && -f "${TMP_REQ:-}" ]]; then rm -f "$TMP_REQ"; fi
}
trap cleanup EXIT

if [[ -z "$REQ" ]]; then
    TMP_REQ="$(mktemp)"
    REQ_EH_EXPORT=1
    echo "==> Exportando a arvore de producao (uv export --no-dev)"
    if ! (cd "$API_DIR" && uv export --no-dev --frozen --format requirements-txt -o "$TMP_REQ" >/dev/null); then
        echo "::error::falha ao exportar as dependencias de producao (uv export)."
        echo "Sem export nao ha auditoria: o gate reprova em vez de fechar verde."
        exit 1
    fi
    REQ="$TMP_REQ"
fi

if [[ ! -s "$REQ" ]]; then
    echo "::error::requirements de producao vazio ou inexistente: $REQ"
    exit 1
fi

# Conta apenas linhas de requisito (ignora comentarios e continuacoes de hash).
# Dezenas de pacotes e o esperado quando exportamos do projeto; um requirements
# passado explicitamente (fixture de teste, lista curada) pode ser pequeno.
PKGS="$(grep -cE '^[A-Za-z0-9]' "$REQ" || true)"
if [[ -n "$REQ_EH_EXPORT" && "${PKGS:-0}" -lt 10 ]]; then
    echo "::error::export com apenas $PKGS pacote(s); esperado dezenas."
    echo "Export truncado nao e auditoria: reprovando."
    exit 1
fi

# Argumentos extras repassados ao pip-audit (ex.: --no-deps, usado pelos testes
# para auditar so o pacote listado, sem resolver a arvore).
shift || true
EXTRA_ARGS=("$@")

echo "==> Auditando $PKGS pacotes de producao de $REQ"

# TMPDIR explicito: em ambientes com /tmp montado noexec o pip-audit nao
# consegue executar o venv temporario e falharia com um erro que parece bug.
TMPDIR="${TMPDIR:-/var/tmp}"

if ! TMPDIR="$TMPDIR" uvx "pip-audit@$PIP_AUDIT_VERSION" -r "$REQ" --progress-spinner off "${EXTRA_ARGS[@]}"; then
    echo "::error::vulnerabilidades conhecidas nas dependencias de producao (ver acima)."
    exit 1
fi

echo "==> OK: nenhuma vulnerabilidade conhecida nas dependencias de producao."
