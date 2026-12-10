# Template Python + Postgres — atalhos de DX.
# https://just.systems  (instale com `brew install just` ou `cargo install just`)
#
# .env é carregado automaticamente; variáveis ficam acessíveis como $VAR.

set dotenv-load

default:
    @just --list

# Sobe Postgres + API + worker pela primeira vez
init:
    docker compose up -d --build
    @echo "Aguardando Postgres..."
    @docker compose exec -T postgres pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"

# Configura um novo projeto clonado do template (nome, slug, .env, remove TEMPLATE-ONLY)
init-project *args:
    bash scripts/init-template.sh {{args}}

# Sobe toda a stack
up:
    docker compose up -d --build

# Sobe toda a stack com serviços de dev (inclui Mailpit em :8025 e S3 local em :9000)
up-dev:
    docker compose --profile dev up -d --build

# Sobe apenas o Mailpit (SMTP :1025 + Web UI :8025)
mailpit:
    docker compose --profile dev up -d mailpit

# Derruba a stack (mantém volumes)
down:
    docker compose down

# Derruba a stack e APAGA volumes (CUIDADO)
down-v:
    docker compose down -v

# Tail dos logs
logs:
    docker compose logs -f --tail=100

# Instala deps Python (uv sync a partir de pyproject.toml + uv.lock)
api-install:
    cd apps/api && uv sync

# Roda migrations (alembic upgrade head)
api-migrate:
    cd apps/api && uv run alembic upgrade head

# Cria nova migration: `just api-revision "add foo"`
api-revision message:
    cd apps/api && uv run alembic revision --autogenerate -m "{{message}}"

# Sobe uvicorn em modo dev
api-run:
    cd apps/api && uv run uvicorn app.main:app --reload --port $API_PORT

# Sobe worker em foreground
worker-run:
    cd apps/api && uv run python -m app.jobs.runner

# Sobe api + worker + front em paralelo. Ctrl-C derruba tudo.
# Alternativa ao stack em container: não rode os dois juntos (disputa a porta 8000).
dev:
    @echo "api    -> http://localhost:$API_PORT"
    @echo "worker -> rodando em foreground"
    @echo "web    -> http://localhost:5173"
    @echo "Ctrl-C para parar."
    cd apps/api && uv run uvicorn app.main:app --reload --port $API_PORT &
    cd apps/api && uv run python -m app.jobs.runner &
    cd apps/web && npm run dev
    @wait

# Roda testes unitários (sem Postgres)
test:
    cd apps/api && uv run pytest -q

# Roda testes de integração contra PostgreSQL 18 real (testcontainers sobe o container; exige Docker.
# Sem Docker a suíte é pulada; exporte TEST_DATABASE_URL para usar um banco já existente)
test-integration:
    cd apps/api && uv run pytest -m integration -o addopts="" -v

# Lint do backend (ruff check + formatação)
lint:
    cd apps/api && uv run ruff check . && uv run ruff format --check .

# Typecheck do backend (pyright)
typecheck:
    cd apps/api && uv run pyright app tests

# Mutation testing nos modulos criticos (mutmut). Gate: score >= min em cada alvo.
# Roda em venv efemero (`--with`), nao entra no uv.lock.
mutate-check min="72":
    cd apps/api && uv run --no-sync --with mutmut==3.10.0 python ../../scripts/check_mutation.py --fresh --min-score {{min}}

# SAST de seguranca (bandit)
bandit:
    cd apps/api && uv run bandit -r app --severity-level medium

# Audit das dependencias de PRODUCAO do backend (export real, não o venv de sync)
audit:
    bash scripts/check-pip-audit.sh

# Scan SAST com as regras do projeto (semgrep.yml); requer `pipx install semgrep`
semgrep:
    SEMGREP_SEND_METRICS=off semgrep scan --config semgrep.yml --error apps/api/app apps/web/src apps/web/e2e

# Audit de dependencias de producao do backend (pip-audit via uvx)
api-audit:
    cd apps/api && UV_PROJECT_ENVIRONMENT=.venv-audit uv sync --frozen --no-dev
    cd apps/api && uvx pip-audit@2.10.1 --path .venv-audit/lib/python3.13/site-packages

# Roda tudo que o CI roda: tests/lint/typecheck/bandit/semgrep do back
# + web typecheck/lint/audit + audit do back + schema + valida o docker compose
ci:
    @echo "==> tests"     && just test
    @echo "==> lint"      && just lint
    @echo "==> pyright"   && just typecheck
    @echo "==> bandit"    && just bandit
    @echo "==> semgrep"  && just semgrep
    @echo "==> web tsc"   && just web-typecheck
    @echo "==> web lint"  && just web-lint
    @echo "==> web test"  && just web-test
    @echo "==> web audit" && just web-audit
    @echo "==> e2e"       && just e2e-mock
    @echo "==> py audit"  && just api-audit
    @echo "==> schema"    && just check-schema
    @echo "==> compose"   && just validate-compose

# Typecheck do frontend (separado porque o nome bate com `typecheck` do backend)
web-typecheck:
    cd apps/web && npm run typecheck

# Lint do frontend (Biome)
web-lint:
    cd apps/web && npm run lint

# Testes unitários e de componente do frontend (Vitest)
web-test:
    cd apps/web && npm run test

# Audit de dependencias de producao do front
web-audit:
    cd apps/web && npm audit --omit=dev --audit-level=high

# Lint + auto-fix no frontend
web-lint-fix:
    cd apps/web && npm run lint:fix

# Confirma que o compose continua válido. Sem .env, materializa um a partir do
# .env.example (nunca sobrescreve um .env existente) — `env_file: .env` é
# obrigatório. Valida o compose de prod (`-f docker-compose.yml`, sem porta
# publicada no host) e o config mesclado com o override local.
validate-compose:
    @tmp=""; \
    if [ ! -f .env ]; then cp .env.example .env; tmp=1; fi; \
    trap '[ -n "$tmp" ] && rm -f .env' EXIT INT TERM; \
    docker compose -f docker-compose.yml config --quiet && \
    docker compose config --quiet

# Imprime os digests (@sha256:...) atuais das imagens base para pin de release
docker-pin-digests:
    bash scripts/pin-docker-digests.sh

# Instala deps Node
web-install:
    cd apps/web && npm install

# Vite dev server
web-dev:
    cd apps/web && npm run dev

# Build de produção (gera apps/web/dist)
web-build:
    cd apps/web && npm run build

# Regenera src/api/schema.d.ts a partir do OpenAPI do backend
web-types:
    cd apps/api && uv run python -m app.cli dump-openapi > openapi.json
    cd apps/web && npm run gen:api

# Regenera fixture de conformance ABAC (Python <-> TypeScript)
permissions-conformance:
    cd apps/api && uv run python -c "from pathlib import Path; from app.permissions.conformance import render; Path('tests/data/permissions_conformance.json').write_text(render())"

# Verifica se schema.d.ts está em sync (roda automaticamente no pre-commit)
check-schema:
    bash scripts/check-schema-sync.sh

# E2E (Playwright). Sem API/DB no ar, os testes que dependem do backend sao pulados.
e2e:
    cd apps/web && npm run e2e

# E2E so com os specs mockados (nao precisa de API/DB) — e o que o CI roda
e2e-mock:
    cd apps/web && npm run e2e -- e2e/smoke.spec.ts e2e/auth-failure.spec.ts e2e/async-flow.spec.ts

# E2E de passkey (cerimonia WebAuthn real com autenticador virtual do Chromium).
# O backend valida expected_origin == WEB_ORIGIN (http://localhost:5173), entao a
# cerimonia so roda no origin do Vite (:5173, que proxia /api -> :8000).
# Exige a stack no ar; o spec pula se o stack nao responder ou se o WEB_ORIGIN
# do .env local for outra origin.
# A porta :8000 vem do docker-compose.override.yml local (o compose de prod
# não publica porta no host). O CI roda `just e2e-mock`, sem stack.
e2e-passkey:
    docker compose up -d
    @for i in $(seq 1 30); do curl -fsS http://127.0.0.1:8000/api/v1/healthz >/dev/null 2>&1 && exit 0; sleep 2; done; echo "API nao respondeu /api/v1/healthz em 60s" >&2; exit 1
    cd apps/web && npm run e2e -- e2e/passkey.spec.ts; code=$?; docker compose down; exit $code

# Sobe a stack e roda E2E contra a SPA servida pela API em :8000 (sobe e desce o compose)
# A porta :8000 vem do docker-compose.override.yml local (o compose de prod
# não publica porta no host). O CI roda `just e2e-mock`, sem stack.
# Semeia um admin determinístico: POST /users/enqueue-email é superuser-only, e o
# spec de job precisa de um superuser. E2E_ADMIN_EMAIL/E2E_ADMIN_PASSWORD
# sobrescrevem os defaults (o seed e o spec usam os mesmos).
e2e-full:
    docker compose up -d --build
    @for i in $(seq 1 30); do curl -fsS http://127.0.0.1:8000/api/v1/healthz >/dev/null 2>&1 && exit 0; sleep 2; done; echo "API nao respondeu /api/v1/healthz em 60s" >&2; exit 1
    docker compose exec -T api python -m app.cli create-user "${E2E_ADMIN_EMAIL:-e2e-admin@example.com}" "${E2E_ADMIN_PASSWORD:-e2e-admin-password-123}" "E2E Admin" --superuser
    cd apps/web && E2E_BASE_URL=http://localhost:8000 E2E_ADMIN_EMAIL="${E2E_ADMIN_EMAIL:-e2e-admin@example.com}" E2E_ADMIN_PASSWORD="${E2E_ADMIN_PASSWORD:-e2e-admin-password-123}" npm run e2e; code=$?; if [ $code -eq 0 ]; then just e2e-passkey; code=$?; fi; docker compose down; exit $code

# Abre a web UI do Mailpit (precisa do compose up)
mail:
    @open http://localhost:8025 || xdg-open http://localhost:8025 || echo "Acesse http://localhost:8025"

# Abre psql dentro do container
psql:
    docker compose exec -T postgres psql -U $POSTGRES_USER -d $POSTGRES_DB

# Lista extensões instaladas
psql-extensions:
    docker compose exec -T postgres psql -U $POSTGRES_USER -d $POSTGRES_DB -c "\dx"

# Dispara um backup pontual para o R2
backup-now:
    ./scripts/backup.sh

# Lista backups no R2
backup-ls:
    rclone ls $RCLONE_REMOTE_NAME:$RCLONE_BUCKET/

# Prova de restauracao (backup -> restore -> verificacao) dentro do container `postgres`
test-restore:
    docker compose up -d --wait postgres
    docker compose run --rm --no-deps --entrypoint bash \
        -v "$PWD:/repo:ro" -w /repo \
        -e ENV_FILE=/dev/null \
        -e POSTGRES_HOST=postgres -e POSTGRES_PORT=5432 \
        -e POSTGRES_USER="${POSTGRES_USER:-app}" \
        -e POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-app}" \
        -e POSTGRES_DB="${POSTGRES_DB:-app}" \
        postgres /repo/scripts/test-restore.sh

# Remove caches e artefatos locais
clean:
    find . -type d -name "__pycache__" -prune -exec rm -rf {} +
    find . -type d -name ".pytest_cache" -prune -exec rm -rf {} +
    find . -type d -name "node_modules" -prune -exec rm -rf {} +
    rm -rf apps/web/dist apps/api/.venv apps/api/.venv-audit apps/api/openapi.json