#!/usr/bin/env bash
# =============================================================================
# Resolve e imprime os digests imutáveis (@sha256:...) das imagens base do
# Dockerfile e do docker-compose.yml para fixação antes de releases.
#
# Requer: `docker buildx imagetools inspect` com acesso ao Docker Hub.
# =============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NODE_VERSION="$(tr -d '[:space:]' < "${REPO_ROOT}/.node-version")"

IMAGES=(
  "node:${NODE_VERSION}-alpine"
  "python:3.13-slim"
  "postgres:18-alpine"
)

if ! command -v docker >/dev/null 2>&1; then
  echo "[pin-digests] ERRO: docker não encontrado no PATH." >&2
  exit 1
fi

echo "# Cole os digests abaixo no Dockerfile e docker-compose.yml:"
for img in "${IMAGES[@]}"; do
  digest="$(docker buildx imagetools inspect "$img" --format '{{.Manifest.Digest}}' 2>/dev/null || true)"
  if [[ -z "$digest" ]]; then
    echo "[pin-digests] AVISO: não foi possível resolver $img (verifique rede/docker buildx)" >&2
  else
    echo "${img}@${digest}"
  fi
done
