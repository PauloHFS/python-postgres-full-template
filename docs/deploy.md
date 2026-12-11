# Deploy, Produção e Borda

Guia agnóstico de plataforma para colocar a aplicação em produção em **PaaS/Cloud de containers** (ex.: Guará Cloud, Fly.io, Render, Cloud Run, Kubernetes) ou em **VPS Linux com Docker + reverse proxy** (Caddy, Nginx, Traefik ou Cloudflare Tunnel).

---

## 1. Topologia de Produção

A imagem única gerada pelo [Dockerfile](../Dockerfile) contém:
- Backend FastAPI + Uvicorn (`/opt/venv`)
- Migrations Alembic (`apps/api/migrations`)
- CLI administrativo (`python -m app.cli`)
- Worker assíncrono Procrastinate (`app.jobs.runner`)
- Frontend React compilado em `/app/apps/web/dist` (servido pela própria API quando `SPA_DIST_PATH` aponta para ele, eliminando CORS entre front e API em produção)

Em produção recomenda-se separar o ciclo de vida em **4 peças**:

| Componente | Comando / Artefato | Banco | Observações |
|---|---|---|---|
| **PostgreSQL 18** | Serviço gerenciado (RDS, Neon, Supabase, Cloud SQL, Guará Postgres) ou container dedicado | — | Extensão `citext` obrigatória |
| **Migrate (job one-shot)** | `/app/scripts/entrypoint.sh migrate` | `DATABASE_URL` direto (nunca pooler) | Roda `alembic upgrade head` antes de subir novas réplicas |
| **API (web)** | `/app/scripts/entrypoint.sh api` (porta `8000`) | `DATABASE_URL` ou `DATABASE_URL_POOLER` | Stateless; escala horizontalmente sem sticky session |
| **Worker** | `/app/scripts/entrypoint.sh worker` | `DATABASE_URL` direto (nunca pooler) | Usa `LISTEN/NOTIFY` do Postgres; escalável via concorrência/réplicas |

> [!IMPORTANT]
> **Migrations sempre com conexão direta**: nunca aponte `migrate` nem `worker` para um pooler em `transaction` mode (como PgBouncer). Somente a **API** usa `DATABASE_URL_POOLER` quando configurado.

---

## 2. Contrato de Borda, TLS e Reverse Proxy

O container serve **HTTP puro** na porta interna `8000` (`API_INTERNAL_PORT`). **TLS é requisito de deployment** e deve ser terminado no proxy reverso / load balancer da plataforma (ou Cloudflare):

- Sem HTTPS na borda, cookies `Secure` / `__Host-` não retornam ao navegador, Passkey/WebAuthn falha por exigir contexto seguro e headers HSTS perdem efeito.
- **`FORWARDED_ALLOW_IPS`**: configure estritamente com o IP ou CIDR confiável do proxy que entrega o tráfego à API:
  - Proxy no mesmo host em loopback (Caddy/Nginx/cloudflared local): `127.0.0.1`
  - Rede Docker privada / PaaS / Load Balancer interno: CIDR da subnet privada real (ex.: `172.16.0.0/12` ou `10.0.0.0/8` conforme a topologia do provedor)
  - **Nunca use `*` em produção**: permitir qualquer peer deixa `X-Forwarded-For` forjável pelo cliente, burlando o rate limit por IP e poluindo logs.
- **X-Forwarded headers**: o proxy deve **anexar** (ou sobrescrever, quando estiver na borda pública) `X-Forwarded-For` e `X-Forwarded-Proto=https`. O Uvicorn caminha o `XFF` da direita para a esquerda e extrai o primeiro host não listado em `FORWARDED_ALLOW_IPS`.
- **Endpoints de saúde**:
  - **Liveness** (`/api/v1/livez`): não toca no banco; decide restart do container.
  - **Readiness** (`/api/v1/healthz`): executa `SELECT 1` com timeout de 2 s; devolve `200` ou `503` (`degraded`) para o balanceador retirar réplicas sem banco de rotação.

---

## 3. Variáveis de Ambiente Obrigatórias em Produção

O backend aplica validação **fail-fast** no boot (`Settings._validate_prod`) quando `APP_ENV=prod`. A API recusa iniciar se alguma invariante de segurança estiver inválida:

```dotenv
APP_ENV=prod
APP_NAME="Meu App"
APP_SLUG=meu_app

# Obrigatório: >= 32 caracteres aleatórios (`openssl rand -hex 32`)
SECRET_KEY=<chave-aleatoria-32+-chars>

# Obrigatórios com HTTPS real na borda
WEB_ORIGIN=https://app.seu-dominio.com
COOKIE_SECURE=true
COOKIE_SAMESITE=lax
USE_HOST_COOKIE_PREFIX=true
FORWARDED_ALLOW_IPS=127.0.0.1

# Banco de dados (Postgres 18+)
DATABASE_URL=postgresql+asyncpg://user:pass@postgres-host:5432/app
# SSL para bancos gerenciados (convertido automaticamente para asyncpg e psycopg3):
DB_SSLMODE=require

# Frontend servido pela API
SPA_DIST_PATH=/app/apps/web/dist

# E-mail transacional (SMTP)
SMTP_HOST=smtp.resend.com
SMTP_PORT=465
SMTP_USERNAME=resend
SMTP_PASSWORD=<api-key>
SMTP_SSL=true
SMTP_STARTTLS=false
SMTP_TIMEOUT_SECONDS=15
EMAIL_FROM="Meu App <noreply@seu-dominio.com>"
REQUIRE_EMAIL_VERIFICATION=false

# Runtime HTTP (Uvicorn)
# Ao aumentar UVICORN_WORKERS, dimensione workers * (DB_POOL_SIZE + DB_MAX_OVERFLOW)
# abaixo do max_connections ou aponte DATABASE_URL_POOLER para um pooler externo.
UVICORN_WORKERS=1
UVICORN_GRACEFUL_SHUTDOWN=25
```

> [!WARNING]
> **Pooler externo e TLS**: `DB_SSLMODE` é aplicado apenas ao `DATABASE_URL` direto e ao `database_url_procrastinate`, nunca ao `DATABASE_URL_POOLER`. Se o pooler gerenciado exigir TLS, inclua `?sslmode=require` no próprio `DATABASE_URL_POOLER`; se for um PgBouncer local sem TLS, não inclua. Ao usar poolers em `transaction` mode que não suportam prepared statements (ex.: Supavisor, RDS Proxy ou PgBouncer < 1.21), defina `DB_STATEMENT_CACHE_SIZE=0` (ou `?statement_cache_size=0` no DSN); `DB_POOL_RECYCLE` já assume `300` s automaticamente quando `DATABASE_URL_POOLER` está preenchido.

---

## 4. Opção A — Deploy em PaaS / Cloud de Containers (ex.: Guará Cloud, Fly.io, Render, K8s)

1. **Provisione o PostgreSQL 18**:
   - Garanta a extensão `citext` habilitada (`CREATE EXTENSION IF NOT EXISTS citext;` na primeira inicialização se o provedor não permitir criação automática na migration).
   - A retenção de tabelas efêmeras (`rate_limits`, `job_rate_limits`, `auth_tokens`, `sessions`, `dead_letters` e `procrastinate_jobs`) roda automaticamente no worker via task periódica `retention.cleanup` (e manualmente com `python -m app.cli cleanup`). Ver [docs/lgpd.md](lgpd.md).
2. **Construa ou consuma a imagem**:
   - Use o [Dockerfile](../Dockerfile) da raiz ou consuma a imagem assinada publicada no GHCR pelo workflow [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml).
   - Para ativar o Sentry/Rustrak no frontend React, passe o build-arg no build da imagem:
     ```bash
     docker build --build-arg VITE_SENTRY_DSN="https://<KEY>@rustrak.seu-dominio.com/<ID>" \
                  --build-arg VITE_APP_VERSION="v1.0.0" -t app:prod .
     ```
3. **Configure o Pre-Deploy / Job de Migration**:
   - Comando: `/app/scripts/entrypoint.sh migrate` (executa `alembic upgrade head` com conexão direta ao Postgres).
4. **Suba os dois serviços de runtime**:
   - **Web / API**: `/app/scripts/entrypoint.sh api`, porta `8000`, healthcheck de readiness em `/api/v1/healthz`, proxy HTTP→HTTPS na borda da plataforma.
   - **Worker**: `/app/scripts/entrypoint.sh worker`, sem porta HTTP exposta (desative HTTP healthcheck no serviço de worker).
5. **Crie o usuário administrador inicial** (uma única vez após a migration):
   ```bash
   python -m app.cli create-user admin@seu-dominio.com --superuser
   ```

---

## 5. Opção B — Deploy em VPS via Docker Compose + Caddy / Nginx

Em uma VPS única com Docker, o arquivo [`docker-compose.yml`](../docker-compose.yml) sobe `postgres`, `migrate`, `api` e `worker` sem publicar portas na internet (`expose:` apenas na rede interna Docker).

### Exemplo mínimo com Caddy no host (TLS automático Let's Encrypt)

1. Crie `/opt/app/.env` a partir do `.env.example` (defina `SECRET_KEY`, `POSTGRES_PASSWORD`, `WEB_ORIGIN=https://app.seu-dominio.com`, `COOKIE_SECURE=true`, `FORWARDED_ALLOW_IPS=172.16.0.0/12` se o proxy estiver em rede Docker, ou publique `127.0.0.1:8000:8000` e use `127.0.0.1`).
2. Suba o stack explícito de produção (sem `docker-compose.override.yml`):
   ```bash
   docker compose -f docker-compose.yml --env-file .env up -d --build
   ```
3. Configure o proxy reverso (ex.: `Caddyfile`):
   ```caddyfile
   app.seu-dominio.com {
       reverse_proxy 127.0.0.1:8000 {
           header_up X-Real-IP {remote_host}
       }
   }
   ```
4. Verifique readiness e migrations:
   ```bash
   curl -fsS https://app.seu-dominio.com/api/v1/healthz
   ```

---

## 6. Checklist Pós-Deploy e Entregáveis de Build

- **SBOM e Assinatura**: `.github/workflows/deploy.yml` publica a imagem no GHCR em tags `v*` (ou `workflow_dispatch`) anexando SBOM SPDX (Syft) e assinatura keyless (Cosign/OIDC).
- **Graceful Shutdown**: `api` e `worker` tratam `SIGTERM` (com `stop_grace_period: 30s` no Compose e `UVICORN_GRACEFUL_SHUTDOWN=25` no `uvicorn`) fazendo flush dos providers OTel e aguardando requests/jobs em andamento antes de sair.
- **Pin de imagens Docker por digest**: antes de publicar uma release de cliente, execute `just docker-pin-digests` (`scripts/pin-docker-digests.sh`) em uma máquina com Docker/rede para resolver os `@sha256:...` reais de `node`, `python` e `postgres` e fixá-los no `Dockerfile` e `docker-compose.yml`.
- **Object Storage (S3 / Cloudflare R2)**: opcional; defina `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID` e `S3_SECRET_ACCESS_KEY` (e ajuste CORS no bucket permitindo `PUT`/`GET` a partir de `WEB_ORIGIN`) para ativar uploads diretos via Presigned URLs.
- **Rotação de `SECRET_KEY`**: defina `SECRET_KEY_PREVIOUS` com a chave antiga e `SECRET_KEY` com a nova, execute `python -m app.cli rotate-encryption-keys --dry-run` e depois `python -m app.cli rotate-encryption-keys` para re-cifrar `user_pii.totp_secret_enc` e `dead_letters.payload.replay_enc` antes de remover `SECRET_KEY_PREVIOUS`.
- **Validação rápida**:
  - `GET /api/v1/healthz` responde `{"status":"ok","db":true}`
  - Login, registro e `/api/v1/config` retornam headers `Strict-Transport-Security`, `Content-Security-Policy` e cookie `HttpOnly; Secure` (`__Host-<slug>_session`). Em rollout de CSP com `CSP_REPORT_ONLY=true` o header vem como `Content-Security-Policy-Report-Only` — ver [`docs/csp.md`](csp.md).
