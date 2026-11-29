# Operações: observability, email e CI

Traces e métricas (OTLP/Grafana), e-mail transacional por SMTP e o que o CI e o
deploy entregam.

## Observability (Modo B → homelab `brainiac`, opcional)

Não há stack local de observabilidade (Grafana/Tempo/Prometheus) no `docker-compose.yml`. O app envia telemetria diretamente pela internet em **HTTPS** para a stack central no `brainiac` (Cloudflare Tunnel + Caddy + Alloy), ou permanece em no-op quando as variáveis não estão definidas.

### Backend (OTLP HTTP/Protobuf + Rustrak)

Configure no `.env` da API e do worker:

```dotenv
OTEL_SERVICE_NAME=meu-projeto-api
OTEL_RESOURCE_ATTRIBUTES=deployment.environment=production
OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.02092000.xyz
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <OTLP_INGEST_TOKEN>
OTEL_EXPORTER_OTLP_COMPRESSION=gzip
OTEL_EXPORTER_OTLP_TIMEOUT=5000
OTEL_BSP_MAX_QUEUE_SIZE=2048
OTEL_BSP_MAX_EXPORT_BATCH_SIZE=256
OTEL_BSP_SCHEDULE_DELAY=5000
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_SAMPLE_RATIO=1.0

# Error tracking via Rustrak (compatível com Sentry)
SENTRY_DSN=https://<CHAVE_BACKEND>@rustrak.02092000.xyz/<PROJECT_ID>
SENTRY_TRACES_SAMPLE_RATE=0.0
```

- **Protocolo e resiliência**: exporta traces (`/v1/traces`), métricas (`/v1/metrics`) e logs (`/v1/logs`) via **OTLP HTTP/Protobuf** com compressão **`gzip`**, `Authorization: Bearer` e timeouts/batches curtos para não travar a aplicação se o homelab ficar offline.
- **Amostragem**: `OTEL_TRACES_SAMPLER` aceita `always_on`, `always_off`, `traceidratio` ou `parentbased_traceidratio` (default); o ratio vem de `OTEL_SAMPLE_RATIO` (alias `OTEL_TRACES_SAMPLER_ARG`), default `1.0`.
- **Correlação end-to-end**:
  - Cada resposta HTTP traz `X-Trace-Id` quando há span (exposto em `CORS` via `expose_headers=["X-Trace-Id"]`).
  - Logs (`stderr` e OTLP `/v1/logs`) carregam `trace_id=` compatível com os `derivedFields` do Loki/Grafana.
  - Exceções capturadas pelo `sentry-sdk` recebem a tag `trace_id` via `before_send`.
  - O worker propaga o contexto do trace via payload do Procrastinate (`defer_job` / `register_task`) e envia métricas e logs pelo mesmo exporter OTLP HTTP.
- **Endpoints excluídos do tracing HTTP**: `/api/v1/livez` e `/api/v1/healthz` ficam fora do `FastAPIInstrumentor` para evitar ruído de healthchecks e probes.
- **Instrumentações opcionais (`httpx` / `psycopg`)**: não são habilitadas por padrão porque o template não faz chamadas `httpx` e a API usa `asyncpg` via `SQLAlchemyInstrumentor` (instrumentar `psycopg` adicionaria ruído do polling da fila do Procrastinate). Se um projeto derivado usar `httpx`, adicione `opentelemetry-instrumentation-httpx` e chame `HTTPXClientInstrumentor().instrument()` em `setup_observability()`.

Métricas OTLP emitidas pela API e pelo worker (exportadas para o Alloy/Prometheus):
- **Rotas HTTP** (`FastAPIInstrumentor`): latência (`http.server.duration` para p95/p99 por rota) e taxa de erro por status HTTP.
- **Execução de jobs** (`lean.jobs`): `jobs.execution.duration` (histograma em segundos) e `jobs.outcomes.total` (`status=success|retry|dead_letter|aborted`).
- **Filas e DLQ no Postgres** (`lean.jobs.queue`, coletadas pelo worker a cada 15s): `jobs.queue.size` (`todo`/`doing` por fila), `jobs.queue.oldest_age` (idade em segundos do job `todo` mais antigo) e `jobs.dead_letters.size` (`pending`/`retried`/`discarded`).

### Frontend React (`@sentry/react` → Rustrak)

No frontend, **nunca** inclua o `OTLP_INGEST_TOKEN` (o bundle JS é público). Apenas o DSN público do projeto frontend no Rustrak é injetado em tempo de build do Vite (`--build-arg VITE_SENTRY_DSN=...` e `VITE_APP_VERSION=...` no `Dockerfile`):

```dotenv
VITE_SENTRY_DSN=https://<CHAVE_FRONTEND>@rustrak.02092000.xyz/<PROJECT_ID>
VITE_APP_VERSION=1.0.0
```

- `ErrorBoundary` envia erros de renderização para o Rustrak.
- O cliente HTTP (`src/api/client.ts`) lê o header `X-Trace-Id` em respostas `5xx` e falhas de rede (exceto `AbortError`), enviando o erro para o Rustrak com as tags `trace_id` e `http_status`.
- Em produção, `SecurityHeadersMiddleware` libera automaticamente a origin de `SENTRY_DSN` (e origens extras de `CSP_CONNECT_SRC`) em `connect-src` da CSP. Caso apenas `VITE_SENTRY_DSN` esteja configurado (sem `SENTRY_DSN` no backend, ou em host distinto), defina `CSP_CONNECT_SRC=https://rustrak.02092000.xyz` para o browser não ser bloqueado pela CSP.

### Blackbox Exporter (Monitoramento externo)

Aponte o Blackbox Exporter do `brainiac` para `https://seu-dominio.com/api/v1/healthz` — o endpoint executa `SELECT 1` com timeout de 2s e devolve `503` se o Postgres cair.

## Email transacional

**SMTP-only.** Um caminho de código, qualquer provedor.

### Dev local (Mailpit)

```bash
docker compose --profile dev up -d   # Postgres + migrate + api + worker + mailpit
just mail                                          # abre http://localhost:8025
```

Quando o worker processar `email.send`, o email aparece na UI do Mailpit. Zero credenciais, zero custo.

### Prod — qualquer provedor SMTP

| Provider | Host | Porta | TLS |
|---|---|---|---|
| Resend | `smtp.resend.com` | 465 | `SMTP_SSL=true` |
| AWS SES | `email-smtp.<region>.amazonaws.com` | 587 | `SMTP_STARTTLS=true` |
| Postmark | `smtp.postmarkapp.com` | 587 | `SMTP_STARTTLS=true` |
| Mailgun | `smtp.mailgun.org` | 587 | `SMTP_STARTTLS=true` |
| Brevo | `smtp-relay.brevo.com` | 587 | `SMTP_STARTTLS=true` |

Exemplo (Resend):
```bash
SMTP_HOST=smtp.resend.com
SMTP_PORT=465
SMTP_SSL=true
SMTP_USERNAME=resend
SMTP_PASSWORD=${RESEND_API_KEY}
EMAIL_FROM="App <noreply@example.com>"
```

Exemplo (SES):
```bash
SMTP_HOST=email-smtp.us-east-1.amazonaws.com
SMTP_PORT=587
SMTP_STARTTLS=true
SMTP_USERNAME=AKIAxxxxxx
SMTP_PASSWORD=<smtp-password>
EMAIL_FROM="App <noreply@example.com>"
```

### Staging/CI sem envio real

```bash
EMAIL_LOG_ONLY=true   # só loga, não envia
```

## CI e entrega

`../.github/workflows/ci.yml`:
- **backend**: ruff + pyright + bandit + pytest
- **frontend**: tsc + lint (Biome) + build + `npm audit --omit=dev --audit-level=moderate`
- **sast**: semgrep com as regras locais de `../semgrep.yml`
- **dependency-audit**: pip-audit (via `uvx`) nas deps de produção do backend
- **e2e**: Playwright nos cenários mockados (`page.route`), sem API/DB
- **schema-sync**: regenera `schema.d.ts` e falha se estiver desatualizado
- **compose**: valida que `../docker-compose.yml` continua válido
- **docker**: build da imagem + medição do tamanho real (teto de 700 MB) + **boot do stack** (readiness `db=true`, `alembic_version`, worker vivo) + Trivy (CRITICAL/HIGH bloqueita)

`../.github/workflows/restore-test.yml` roda backup → restore → verificação num Postgres efêmero.

`../.github/workflows/deploy.yml` publica a imagem no GHCR em tags `v*` (ou sob demanda via `workflow_dispatch`), gera SBOM SPDX com syft e assina imagem + SBOM com cosign keyless (OIDC). As actions do CI e do deploy são pinadas por **commit SHA**; o Dependabot abre PRs semanais para pip, npm, GitHub Actions e Docker.

Local: `just ci` roda os mesmos checks (backend, frontend, semgrep, auditorias, E2E mock, schema e compose). O `validate-compose` materializa um `.env` a partir do `../.env.example` se não houver um — não é preciso passar variáveis extras na invocação. O build da imagem, a medição do tamanho, o Trivy e a prova de restauração só rodam no CI (exigem daemon).

Guia extraído do README. Índice e atalhos: [README](../README.md).
