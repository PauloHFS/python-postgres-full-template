#!/bin/bash
# =============================================================================
# Audita dependências Python a partir de um arquivo de requirements exportado.
#
# Uso:
#   scripts/check-pip-audit.sh <requirements.txt>
#
# Exemplo:
#   cd apps/api && uv export --frozen --format requirements-txt > /tmp/reqs.txt
#   bash scripts/check-pip-audit.sh /tmp/reqs.txt
#
# No CI de PR (`ci.yml`), o job `dependency-audit` audita só a árvore de
# produção (uv sync --no-dev). No workflow semanal (`verificacao-semanal.yml`),
# este script é usado com um export completo (dev + prod), passado como $1.
#
# Por que um script separado: a lógica de audit não deve ser duplicada no
# workflow YAML — o script é a fonte da verdade, e tanto o CI de PR quanto o
# semanal podem chamá-lo passando o arquivo de requirements correto.
# =============================================================================
set -euo pipefail

REQ_FILE="${1:-}"
if [ -z "$REQ_FILE" ]; then
  echo "::error::Uso: $0 <requirements.txt>" >&2
  exit 1
fi

if [ ! -f "$REQ_FILE" ]; then
  echo "::error::Arquivo de requirements não encontrado: $REQ_FILE" >&2
  exit 1
fi

echo "::group::pip-audit (árvore completa, dev+prod)"
# Versão pinada (mesma do CI de PR); o uvx busca e cacheia automaticamente.
uvx pip-audit@2.10.1 --requirement "$REQ_FILE"
echo "::endgroup::"

echo "pip-audit concluído sem vulnerabilidades conhecidas"