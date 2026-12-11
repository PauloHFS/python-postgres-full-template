# Python Postgres Full Template

Template enxuto e modular de monoprojeto (Full-stack FastAPI + React 19 + PostgreSQL 18) com:

- **Backend** Python 3.13 + FastAPI 0.162 + SQLAlchemy 2.0 async + Alembic 1.20
- **Worker** [Procrastinate](https://procrastinate.readthedocs.io/) 3.10.0 (Postgres-only, mesma imagem da API)
- **Frontend** React 19 + TypeScript + Vite 8 + Tailwind 4 + React Router 8
- **Tipos ponta a ponta** via `openapi-typescript` (regenerados com `just web-types`)
- **2FA** opcional: TOTP (Google Authenticator) + passkey (WebAuthn/Touch ID)
- **Rate limit** por IP e por conta em `/auth/login` e `/auth/register`, com limites próprios nos endpoints de 2FA (Postgres, sem Redis)
- **Cache, filas, sessões, rate limit** — tudo em Postgres (sem Redis)
- **Limpeza automática** via worker Procrastinate (`retention.cleanup` + CLI `cleanup` em fonte única `app/core/retention.py`)
- **Email transacional** SMTP (Mailpit em dev, Resend/SES/Postmark/Mailgun/Brevo em prod)
- **Observability** vendor-agnostic via OTLP (Grafana stack self-hosted) + Sentry opcional (com redação de PII)
- **LGPD por design** (PII Vault `users` × `user_pii`, `erasure_logs`, `audit_logs` append-only, exportação Art. 18 e HKDF/AES-GCM)
- **E2E** com Playwright (smoke + jornada crítica)
- **CI + entrega** (backend lint/type/test, frontend lint/type/build, SAST, auditorias, E2E mock, SBOM/assinatura no deploy)
- **API Keys + Object Storage** opacas por organização (`<slug>_sk_...`) + uploads diretos S3/R2 via Presigned URLs (SigV4 puro, sem `boto3`)
- **Paginação padronizada & UI Kit** (`PageOut[T]`, `execute_scoped_page`, componentes Radix UI + `sonner` + `lucide-react`)
- **Tempo real (SSE) + i18n** via PostgreSQL `LISTEN/NOTIFY` (`GET /api/v1/events/stream`) e `i18next` (`pt-BR`/`en`) tipado
- **Login social / OIDC (opt-in)** com Google, GitHub ou OIDC genérico via PKCE + JWKS nativo (`user_identities`)
- **Billing B2B & Webhooks idempotentes** por organização com **Asaas API v3** (`BillingProvider` extensível, `webhook_events`, `org_subscriptions`, quotas e `Resource.BILLING`)
- **Bootstrap de clone** via `just init-project` (`scripts/init-template.sh`), guardrails **SAST** em `semgrep.yml` e análise **SonarQube** opt-in (`.github/workflows/sonarqube.yml` + `sonar-project.properties`)
- **Banco único** PostgreSQL 18 (`postgres:18-alpine`): `citext` é a única extensão exigida pelo schema (criada pela migration); as contrib (`pg_trgm`, `unaccent`, `ltree`, `btree_gist`, `pgcrypto`) vêm na imagem oficial, e extras como PostGIS/pgvector são **opt-in por projeto** (provider ou imagem própria)
- **Backup** automatizado para Cloudflare R2 (via `rclone`), com dump `0600`, cifra opcional e retenção local

> Filosofia: **Postgres-only**. Cache, filas, sessões e rate limit — tudo no mesmo banco. Geo e vetores são possíveis com extensão opt-in, mas não são o default. Menos infra, menos ops, transações ACID cobrindo o app inteiro.

---

## Estrutura

```
.
├── apps/
│   ├── api/                  FastAPI + worker (Procrastinate) + migrations + CLI
│   │   ├── app/              código
│   │   │   ├── api/          endpoints v1 (auth, oauth, users, orgs, billing, webhooks,
│   │   │   │                 files, api_keys, events, health, permissions) + deps + schemas
│   │   │   ├── billing/      planos, entitlements/quotas e BillingProvider (Asaas v3)
│   │   │   ├── core/         config, logging, security, cache, email, ratelimit, oauth,
│   │   │   │                 realtime (SSE), retention, storage, observability, totp,
│   │   │   │                 webauthn, middleware
│   │   │   ├── db/           SQLAlchemy (base, session, pagination, models)
│   │   │   ├── jobs/         app.py (Procrastinate) + runner.py (entrypoint) + tasks/
│   │   │   ├── permissions/  motor ABAC (types, rules, sql __SCOPE__, conformance)
│   │   │   ├── services/     casos de uso e regras de domínio
│   │   │   ├── cli.py        dump-openapi, seed, create-user, enqueue-job, cleanup,
│   │   │   │                 dead-letters (list/retry/discard), db-status
│   │   │   └── main.py       FastAPI app
│   │   ├── migrations/       alembic (1 arquivo: 0001_initial_schema.py)
│   │   └── tests/            pytest (unidade, propriedades Hypothesis e integração PG 18)
│   └── web/                  React SPA (Vite)
│       ├── e2e/              Playwright specs
│       ├── src/
│       │   ├── api/          client.ts, endpoints.ts, queries.ts, types.ts, schema.d.ts
│       │   ├── components/   ui/ (Radix, sonner, DataTable, Pagination), auth/, orgs/, security/
│       │   ├── lib/          auth, permissions, realtime SSE, i18n (pt-BR/en), errors
│       │   ├── pages/        Login, Dashboard, Organization, Security, NotFound, ...
│       │   └── App.tsx, main.tsx, index.css
│       └── dist/             (gerado em build; servido pelo FastAPI)
├── scripts/
│   ├── entrypoint.sh         decide api|worker, roda migrations
│   ├── backup.sh             pg_dump -> R2
│   ├── check-schema-sync.sh  pre-commit: diff schema.d.ts vs backend
│   └── postgres-init/01-extensions.sql
├── docs/
│   ├── architecture.md       ADRs
│   ├── auth.md               auth, 2FA e auditoria
│   ├── backup.md             backup e restore do banco
│   ├── deploy.md             deploy agnóstico, produção e borda
│   ├── lgpd.md               PII Vault, auditoria, retenção e Crypto-Shredding
│   ├── operacoes.md          observability (LGTM + Rustrak), email e CI
│   ├── postgres.md           tabelas, extensões e filas
│   └── tuning.md             dimensionamento e knobs por RAM
├── Dockerfile                multi-stage (Node build + Python runtime)
├── docker-compose.yml        postgres + migrate + api + worker (dev: mailpit)
├── docker-compose.override.yml  só dev local: publica 127.0.0.1:8000 e :5432
├── justfile                  atalhos de DX
├── .env.example              template de variáveis
└── .pre-commit-config.yaml   pre-commit-hooks + schema-sync
```

---

## Subir a stack (Docker, caminho feliz)

```bash
cp .env.example .env
# ajuste SECRET_KEY, POSTGRES_PASSWORD, etc.
just init          # build + up + wait
```

`env_file: .env` é obrigatório em `migrate`, `api` e `worker`. Em clone fresco, `just validate-compose` (e o job `compose` do CI) materializam um `.env` temporário a partir do `.env.example`; para subir a stack, faça o `cp` acima e preencha os segredos.

O `docker-compose.yml` é o **artefato de deploy** e não publica porta no host. As portas `127.0.0.1:8000` (app) e `127.0.0.1:5432` (Postgres) do stack local vêm do `docker-compose.override.yml`, que o `docker compose` auto-mescla (sem `-f`). O CI e deploys em produção com `-f docker-compose.yml` **ignoram** o override.

Endpoints:

- App: <http://localhost:8000>  (mesmo host serve SPA + API)
- API: <http://localhost:8000/api/v1>
- Docs: <http://localhost:8000/api/docs>
- Health: <http://localhost:8000/api/v1/healthz> (readiness) · <http://localhost:8000/api/v1/livez> (liveness)
- Mailpit (profile `dev`): <http://localhost:8025>  (`docker compose --profile dev up -d mailpit` · `just mail`)

Pra criar um admin e logar:

```bash
docker compose exec api python -m app.cli seed   # imprime email + senha aleatória
```

Para um admin com senha conhecida (útil em E2E/local):

```bash
docker compose exec api python -m app.cli create-user admin@example.com minha-senha "Admin" --superuser
```

`create-user` é idempotente: se o e-mail já existe, atualiza a senha e garante o papel —
`--superuser` promove, mas nunca rebaixa um admin existente.

## Dev local (Postgres em Docker, app no host)

Útil quando você quer editar o código com HMR sem rebuildar a imagem:

```bash
# 1) Postgres + Mailpit em Docker (app e worker ficam fora)
docker compose --profile dev up -d postgres mailpit

# 2) API (terminal 1)
just api-install
just api-migrate
just api-run      # http://localhost:8000

# 3) Worker (terminal 2)
just worker-run

# 4) Front (terminal 3)
just web-install
just web-dev      # http://localhost:5173 (proxy /api -> :8000)
```

Pra rodar api+worker+web paralelos num comando só: `just dev`.

> `just` é o command runner — instale com `brew install just` (macOS) ou `cargo install just` (Linux).
>
> O Python do backend é gerenciado por `uv` — instale com `brew install uv` ou `curl -LsSf https://astral.sh/uv/install.sh | sh`. As deps ficam em `apps/api/pyproject.toml` (pins exatos) e `apps/api/uv.lock` é a fonte de verdade das versões.
>
> O front usa **Node 24**, e a versão mora só no `.node-version` — o mise, o Docker (build-arg) e o CI (`node-version-file`) leem dele. O Node 20 está EOL e o Vite 8 exige `^20.19 || >=22.12`. As demais ferramentas de dev estão no `mise.toml` — `mise install` prepara Node, just e uv na versão certa.

---

## Documentação

Este README é o índice e o caminho feliz. Os guias de fundo vivem em `docs/`:

| Guia | O que tem |
| --- | --- |
| [docs/deploy.md](docs/deploy.md) | Deploy agnóstico de plataforma (PaaS como Guará Cloud, VPS/Compose com Caddy/Nginx/Traefik, Kubernetes), env vars de produção, Postgres gerenciado e TLS na borda |
| [docs/backup.md](docs/backup.md) | Dump lógico (`scripts/backup.sh`), cifragem, retenção, **modo container** e prova de restauração (`just test-restore`) |
| [docs/postgres.md](docs/postgres.md) | Como cada necessidade vira uma tabela, extensões opt-in, upgrade do Postgres e filas no Postgres (Procrastinate) |
| [docs/auth.md](docs/auth.md) | Sessão `__Host-`, gestão de sessões, verificação de e-mail, step-up reauth, 2FA (TOTP + passkey), ABAC multi-tenant e auditoria |
| [docs/lgpd.md](docs/lgpd.md) | LGPD por design: PII Vault (`users` × `user_pii`), retenção no Procrastinate, auditoria `audit_logs`, portabilidade, tombstones, NF-e e guia futuro do Nível 3 (Crypto-Shredding) |
| [docs/operacoes.md](docs/operacoes.md) | Observability (**LGTM Stack** — Alloy, Loki, Grafana, Tempo, Mimir/Prometheus — + **Rustrak** + Blackbox Exporter), SMTP, CLI/DLQ e CI |
| [docs/ci.md](docs/ci.md) | **Mapa do CI**: os 10 checks obrigatórios em PR (com teto de tempo), o que roda só no semanal, o que só existe no deploy, o que ficou deliberadamente fora e por quê, e como mudar um gate sem enfraquecê-lo |
| [docs/architecture.md](docs/architecture.md) | As ADRs: Postgres-only, Procrastinate, bcrypt, OpenAPI, SPA mesma origem, Core vs ORM, hardening de produção, supply chain… |
| [docs/tuning.md](docs/tuning.md) | Dimensionamento por faixa de VPS (quando a VPS padrão de 4 vCPU/8 GB começa a apertar, o primeiro gargalo é conexão/pool do banco, não a API), knobs do Postgres por RAM, pgbouncer, uvicorn/bcrypt e a tabela de medição |

---

## Tipos compartilhados (OpenAPI → TS)

O backend expõe o schema em `/api/openapi.json`. Para o front consumir esses tipos como TS:

```bash
just web-types
# ou, à mão:
cd apps/api && uv run python -m app.cli dump-openapi > openapi.json
cd apps/web && npm run gen:api    # openapi-typescript openapi.json → src/api/schema.d.ts
```

O fluxo:
1. `app.cli dump-openapi` importa o FastAPI `app` e imprime `app.openapi()` em JSON.
2. `openapi-typescript` gera `apps/web/src/api/schema.d.ts` (tipos de schemas + paths).
3. `src/api/types.ts` reexporta os types relevantes.
4. `src/api/endpoints.ts` declara helpers tipados por endpoint.

Sempre que você **adicionar/alterar** um endpoint ou Pydantic model, rode `just web-types`. O `pre-commit` recusa o commit se `schema.d.ts` estiver desatualizado (`just check-schema` pra checar manualmente).

Duas regras para o contrato não se degradir:

- **Toda resposta de rota declara um model Pydantic explícito.** `dict[str, Any]` como `response_model` vira `Record<string, never>` no TypeScript — o front fica sem contrato nenhum. Use `model_validate` (entrada) e `model_dump(exclude_none=True)` (saída); `response_model_exclude_unset=True` quando o shape não pode ganhar campos nulos.
- **`just check-schema` também é gate semântico**: além do diff de bytes, ele falha se alguma resposta de rota virar `Record<string, never>`/`unknown`. Rodar `just web-types` sem modelar a resposta não passa no CI.

No front, os tipos vêm de `components["schemas"][...]` (reexportados em `src/api/types.ts`) — não redeclare shape de resposta à mão.

---

## Checklist de Uso do Template: Do Zero à Produção

Siga este passo a passo cronológico para subir um novo projeto em qualquer provedor (Guará Cloud, Fly.io, Render, Kubernetes ou VPS com Docker):

### Fase 1: Setup do Repositório Local
- [ ] **1. Clonar ou criar o repo a partir do template** na sua máquina.
- [ ] **2. Rodar o bootstrap automatizado** (`just init-project --name "Meu SaaS" --slug meu_saas --yes` ou interativo com `just init-project`). Ele renomeia pacotes/Compose/HTML, gera `.env` com `SECRET_KEY` e `POSTGRES_PASSWORD` fortes, remove o bloco `TEMPLATE-ONLY` do `AGENTS.md` e sincroniza lockfiles/tipos. Depois disso, **congele `0001_initial_schema.py`** como migration já aplicada e evolua o schema apenas com novas revisions (`just api-revision`).
- [ ] **2b. Checklist de limpeza complementar ao clonar para projeto de cliente**:
  - Conferir `.env` / `.env.example`: `REQUIRE_EMAIL_VERIFICATION=true` (se o produto exigir confirmação prévia), `APP_NAME`, `APP_SLUG`, `EMAIL_FROM`, `WEB_ORIGIN` e `FORWARDED_ALLOW_IPS`.
  - Conferir `apps/api/pyproject.toml`, `apps/web/package.json`, `apps/web/index.html` e `docker-compose.yml` (`name:`).
  - Definir se o cliente usará Object Storage (`S3_*` para Cloudflare R2 / AWS S3) e API Keys (`Resource.API_KEY`).
  - Antes do primeiro release em produção, rodar `just docker-pin-digests` (em máquina com Docker/rede) para fixar os `@sha256:...` das imagens base.
- [ ] **3. Validar localmente**:
  - `cp .env.example .env` e preencher segredos.
  - `just up` (sobe containers locais com Postgres para dev).
  - `just ci` e `just test-integration` (validam unidade, integração real no Postgres 18, SAST e contratos).

---

### Fase 2: Provisionar a Infraestrutura em Produção

#### Passo 1: Banco de Dados (PostgreSQL 18)
- [ ] Provisione o Postgres 18 no provedor de sua escolha (ou via serviço gerenciado) com extensão `citext`.
- [ ] Configure backups automáticos do banco gerenciado ou agende `scripts/backup.sh` para S3/Cloudflare R2 (ver [docs/backup.md](docs/backup.md)).

#### Passo 2: Migration (Pre-Deploy / Job One-Shot)
- [ ] Execute `/app/scripts/entrypoint.sh migrate` contra a conexão **direta** (`DATABASE_URL` com `DB_SSLMODE=require` se o banco exigir TLS).
- [ ] *(Opcional)* Crie o primeiro usuário administrativo via CLI:
  ```bash
  python -m app.cli create-user seu-email@dominio.com --superuser
  ```

#### Passo 3: Aplicação Principal (API + Frontend SPA) e Worker
- [ ] Suba o serviço **Web/API** usando o `Dockerfile` (ou imagem publicada no GHCR):
  - Comando: `/app/scripts/entrypoint.sh api` · Porta interna: `8000` · Readiness: `/api/v1/healthz`
  - Variáveis obrigatórias em prod: `APP_ENV=prod`, `SECRET_KEY` (32+ chars), `WEB_ORIGIN=https://...`, `COOKIE_SECURE=true`, `FORWARDED_ALLOW_IPS`, `SPA_DIST_PATH=/app/apps/web/dist`.
- [ ] Suba o serviço **Worker** usando a mesma imagem:
  - Comando: `/app/scripts/entrypoint.sh worker` · Sem porta HTTP nem HTTP healthcheck · Conexão **direta** ao Postgres.
- [ ] Detalhes completos de borda e TLS em [docs/deploy.md](docs/deploy.md).

---

### Fase 3: Conectar Observabilidade (LGTM Stack + Rustrak)
- [ ] **LGTM Stack (Alloy → Tempo / Loki / Mimir ou Prometheus → Grafana)**:
  - Defina `OTEL_EXPORTER_OTLP_ENDPOINT` e `OTEL_EXPORTER_OTLP_HEADERS` na API e no Worker.
  - Aponte o **Blackbox Exporter** para `https://app.seu-dominio.com/api/v1/healthz`.
- [ ] **Rustrak (Error Tracking compatível com Sentry)**:
  - Defina `SENTRY_DSN` na API/Worker e passe `--build-arg VITE_SENTRY_DSN=...` no build da imagem Docker. Ver [docs/operacoes.md](docs/operacoes.md).

---

## Como Renomear o Projeto (Novo App a partir deste Template)

A identidade em runtime é centralizada em **`Settings`** (`apps/api/app/core/config.py`) e pode ser ajustada por variáveis de ambiente (sem espalhar strings pelo código):

1. **Identidade em runtime (`.env` / env vars de produção ou defaults em `apps/api/app/core/config.py`)**:
   - `APP_NAME="Meu SaaS"` (usado em OpenAPI, tracing, `/api/v1/config` e download de recovery codes)
   - `APP_SLUG=meu_saas` (usado para derivar `SESSION_COOKIE_NAME` como `meu_saas_session` e namespace OTel)
   - `TOTP_ISSUER="Meu SaaS"` (opcional; default usa `APP_NAME`)
   - `EMAIL_FROM="Meu SaaS <noreply@meu-saas.com>"`
2. **Metadados do pacote / HTML**:
   - `apps/api/pyproject.toml` (`name = "meu-saas-api"`) + `cd apps/api && uv lock`
   - `apps/web/package.json` (`"name": "meu-saas-web"`) + `cd apps/web && npm install --package-lock-only`
   - `apps/web/index.html` (`<title>Meu SaaS</title>`)
   - `docker-compose.yml` (`name: meu-saas`)
   - `.env` e `.env.example` (`BACKUP_DIR=/tmp/meu-saas-backups`)
3. **Sincronizar Tipos do Front**:
   - Execute `just web-types && just check-schema`.

---

## Convenções

- **Lint/typecheck**:
  - Backend: `ruff` (linter + formatter) + `pyright` (type checker). `just lint`, `just typecheck`.
  - Frontend: `biome` 2.x (linter + formatter + import sort, único tool). `just web-lint`, `just web-lint-fix`. Roda com `--error-on-warnings`: warning bloqueia igual a erro, e as regras relevantes (`noExplicitAny`, `noConsole`, `useImportType`, `noUnusedImports`, `noUnusedVariables`, `noUndeclaredVariables`, `noNonNullAssertion`...) estão em `error`. Na 2.x a regra de console é `noConsole` (bloqueia tudo por padrão; o config libera explicitamente tudo **exceto** `console.log`).
  - **SAST**: `just bandit` (backend) + `just semgrep` (regras do projeto em `semgrep.yml`; requer `pipx install semgrep`).
  - Tudo roda em `just ci` (mesmo do GitHub Actions).
- **Editor (VSCode)**: `.vscode/` tem settings compartilhadas (Biome como formatter default, Ruff no Python, Pyright, Tailwind, etc.), launch configs (API, worker, pytest) e tasks (`just init`, `just dev`, `just ci`, etc.). Abre o workspace e o VSCode oferece instalar as extensões recomendadas.
- **Migrações**: `just api-revision "add foo"` → revisar antes de commitar.
- **Saúde**: liveness (`/api/v1/livez`, não toca o banco) ≠ readiness (`/api/v1/healthz`, 503 + `degraded` quando o banco cai). O HEALTHCHECK do container usa o **livez**; `worker` e `migrate` desligam o healthcheck (não servem HTTP).
- **Boot**: papéis `migrate` (one-shot, roda a migration) | `api` | `worker`. Só o `migrate` roda `alembic upgrade head` — api/worker esperam ele terminar.
- **Backup/restore**: `just backup-now` (host, exige `pg_dump`/`rclone`), `just test-restore` (prova de restauração), `./scripts/restore.sh <dump> --db <alvo> --yes`.
- **Dependências Python**: `uv` + `apps/api/uv.lock` (fonte de verdade); pins exatos em `apps/api/pyproject.toml`. `apps/api/requirements.txt` não existe mais. `just api-install` roda `uv sync`; `just api-audit` audita as deps de produção (pip-audit via `uvx`).
- **Toolchain do front**: Node 24 com **fonte única** em `.node-version` (o mise, o Docker via build-arg e o CI via `node-version-file`) leem dele; `engines` + `engine-strict` no `package.json` derrubam a install com Node antigo. Tailwind 4 é **CSS-first**: o tema vive em `@theme` no `src/index.css` e as classes do design system em `@utility` — não existe `tailwind.config.js` nem `postcss.config.js`.
- **Segredos**: NUNCA comitar `.env`. Em prod, monte via secret manager do orquestrador.
- **Logs**: `structlog` JSON em prod, console em dev (stderr pra não poluir stdout).
- **Tests**: `just test` roda a suíte unitária sem banco; `just test-integration` sobe o PostgreSQL 18 e roda a suíte real (`@pytest.mark.integration`); `just web-test` roda os testes Vitest + RTL no frontend.
- **E2E**: `just e2e-mock` roda só os cenários mockados (`page.route`, sem API/DB — é o que o CI roda); `just e2e` roda a suíte inteira pulando o que precisa de backend; `just e2e-full` sobe o stack e roda contra a SPA servida pela API em `:8000` (semeia um admin determinístico porque `email:create` exige `Role.ADMIN`).

---

## Decisões de arquitetura (ADRs)

`docs/architecture.md` lista em detalhe cada decisão: Postgres-only, Procrastinate, bcrypt direto (não passlib), OpenAPI pipeline, SPA mesma origem, exception handler, CLI, tests, multi-region seams, observability vendor-agnostic, SQLAlchemy Core para queries (ORM só para schema), hardening de produção/2FA, backup e supply chain, etc.

---

## Roadmap honesto (o que fica a cargo de cada produto)

Tudo o que é **infraestrutura de template** está implementado: multi-tenancy com organizações/membros e ABAC com escopo SQL (`__SCOPE__`), verificação de e-mail, step-up auth, OAuth 2.0/OIDC opt-in com PKCE (`Google`, `GitHub`, OIDC genérico), gestão de sessões ativas, **API Keys opacas Bearer por organização**, **upload direto para S3/Cloudflare R2 via Presigned URLs**, paginação `PageOut[T]`, SSE via PostgreSQL `LISTEN/NOTIFY`, i18n `pt-BR`/`en`, **Billing por organização (Asaas API v3) + webhooks idempotentes + quotas/entitlements**, bootstrap (`just init-project`), guardrails Semgrep, suíte real em Postgres 18 e TanStack Query + Vitest no front. O que continua intencionalmente fora do template e deve ser orçado por projeto:

- **Política de produto**: exigência de 2FA (opt-in vs. obrigatória por organização) e `REQUIRE_EMAIL_VERIFICATION=true`.
- **Provedores de pagamento adicionais / SAML corporativo**: plugins extras atrás do `BillingProvider` (ex.: AbacatePay ou Efí dedicados para PIX em setup híbrido) ou SAML 2.0 empresarial.
- **Multi-region ativo** (AD-010) e troca de sessão em cookie por JWT apenas se surgir exigência estrita de stateless auth sem lookup no Postgres.
- **Domínio específico do cliente** (entidades de negócio, webhooks de saída específicos do produto, notificações push).
