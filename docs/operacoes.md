# Operações: Observabilidade (LGTM Stack + Rustrak), E-mail e Manutenção

A aplicação não acopla containers pesados de observabilidade ao [`docker-compose.yml`](../docker-compose.yml). Em vez disso, expõe telemetria padrão de mercado (**OpenTelemetry OTLP HTTP/Protobuf** + **Sentry SDK** + **Health Readiness**) para plugar facilmente em uma **LGTM Stack** e no **Rustrak** (ou em provedores compatíveis como Grafana Cloud / Sentry SaaS).

Quando as variáveis opcionais de telemetria não estão definidas, a instrumentação entra em modo no-op sem impacto de latência nem erros no boot.

---

## 1. Arquitetura de Observabilidade Recomendada

```
┌──────────────────────────────────┐
│  API (FastAPI) & Worker (Jobs)   │
│  - OTel SDK (Traces/Metrics/Logs)├─── OTLP HTTP/Protobuf (gzip + Bearer) ───▶ Grafana Alloy ─┬─▶ Tempo (Traces)
│  - sentry-sdk (Erros + trace_id) ┼─── HTTPS DSN ──────────────────────────────▶ Rustrak       ├─▶ Loki (Logs)
│  - /api/v1/healthz               │◀── Probe HTTP (SELECT 1) ────────────────── Blackbox Exp. └─▶ Mimir / Prometheus (Métricas)
└──────────────────────────────────┘                                                                   │
                                                                                                  Grafana (Dashboards + Alertas)
```

### Papéis de cada software

| Software | Papel na stack | Protocolo / Integração com o template |
|---|---|---|
| **Grafana Alloy** | Coletor / roteador OTLP central | Recebe OTLP HTTP (`/v1/traces`, `/v1/metrics`, `/v1/logs`) enviado pela API e Worker |
| **Tempo** (Grafana Tempo) | Tracing distribuído | Armazena spans HTTP, queries SQLAlchemy/psycopg, enqueue de jobs e execução no worker (`traceparent`) |
| **Loki** (Grafana Loki) | Agregação de logs estruturados | Recebe logs JSON correlacionados automaticamente com `trace_id` e `span_id` |
| **Mimir** ou **Prometheus** | Métricas temporais | Recebe métricas OTel (latência HTTP, throughput, pool DB, counters/histograms dos jobs) via `PeriodicExportingMetricReader` |
| **Grafana** | Visualização, correlação e alertas | Unifica Tempo + Loki + Mimir num painel único (trace → log → métrica com 1 clique) |
| **Rustrak** | Error tracking compatível com Sentry | Captura exceções não tratadas do backend (`sentry-sdk`) e do React (`@sentry/react`), anexando `trace_id` no payload via `before_send` |
| **Blackbox Exporter** | Monitoramento sintético / uptime | Faz polling periódico em `GET /api/v1/healthz` (`200` com `db: true` vs. `503 degraded`) |

---

## 2. Configuração de OTLP para LGTM Stack (Grafana Alloy)

Configure nos ambientes da **API** e do **Worker**:

```dotenv
OTEL_SERVICE_NAME=meu-app-api               # no worker: meu-app-worker (ou deixe derivar de APP_SLUG)
OTEL_SERVICE_NAMESPACE=meu_app              # opcional; default usa APP_SLUG
OTEL_RESOURCE_ATTRIBUTES=deployment.environment=production
OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.seu-dominio.com
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <OTLP_INGEST_TOKEN>
OTEL_EXPORTER_OTLP_COMPRESSION=gzip
OTEL_EXPORTER_OTLP_TIMEOUT=5000
OTEL_BSP_MAX_QUEUE_SIZE=2048
OTEL_BSP_MAX_EXPORT_BATCH_SIZE=256
OTEL_BSP_SCHEDULE_DELAY=5000
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_SAMPLE_RATIO=1.0
```

> [!NOTE]
> **Propagação API → Worker**: ao enfileirar um job com `defer_job`, o template injeta o `trace_context` W3C no payload. Quando o worker executa a task no Postgres, o span continua na mesma árvore de trace no **Grafana Tempo**, mantendo o vínculo fim-a-fim da requisição do usuário até a tarefa em background.

---

## 3. Configuração do Rustrak (Error Tracking)

O Rustrak implementa o protocolo de ingestão do Sentry, mantendo traces no Tempo (`traces_sample_rate=0.0` por padrão para não duplicar custo/storage):

- **Backend (API e Worker)**:
  ```dotenv
  SENTRY_DSN=https://<CHAVE_BACKEND>@rustrak.seu-dominio.com/<PROJECT_ID>
  SENTRY_TRACES_SAMPLE_RATE=0.0
  ```
- **Frontend React (`apps/web`)**:
  Injete `VITE_SENTRY_DSN` e `VITE_APP_VERSION` no build da imagem (`--build-arg` no Dockerfile). **Nunca** exponha `OTEL_EXPORTER_OTLP_HEADERS` ou tokens privados em variáveis `VITE_*`.
- **CSP em produção**: o `SecurityHeadersMiddleware` adiciona automaticamente a origem de `SENTRY_DSN` em `connect-src`. Se o frontend usar um host de Rustrak diferente do backend (ou se `SENTRY_DSN` não estiver definido no backend), informe a origem em `CSP_CONNECT_SRC=https://rustrak.seu-dominio.com`. Diretivas completas, modo `CSP_REPORT_ONLY` e procedimento de migração para `enforce`: [`docs/csp.md`](csp.md).

---

## 4. Uptime e Healthchecks (Blackbox Exporter)

| Endpoint | Banco | Resposta esperada | Uso |
|---|---|---|---|
| `GET /api/v1/livez` | Não consulta | `200 {"status":"alive"}` | Container liveness (`HEALTHCHECK` / Kubernetes `livenessProbe`) |
| `GET /api/v1/healthz` | `SELECT 1` (timeout 2 s) | `200 {"status":"ok","db":true}` ou `503 {"status":"degraded","db":false}` | Readiness de load balancer e probe do **Blackbox Exporter** |

---

## 5. E-mail Transacional (SMTP)

O envio de e-mail usa `aiosmtplib` configurado centralmente por `Settings` (`apps/api/app/core/config.py`):

- **Desenvolvimento local**: `just mail` sobe o Mailpit (`SMTP_HOST=mailpit`, `SMTP_PORT=1025`, UI web em `http://localhost:8025`).
- **Produção (Resend, AWS SES, Postmark, Mailgun, Brevo)**:
  - **Resend**: `SMTP_HOST=smtp.resend.com`, `SMTP_PORT=465`, `SMTP_SSL=true`, `SMTP_STARTTLS=false`, `SMTP_USERNAME=resend`
  - **AWS SES / Postmark / Mailgun**: `SMTP_PORT=587`, `SMTP_SSL=false`, `SMTP_STARTTLS=true`
- **Dry-run seguro (`EMAIL_LOG_ONLY=true`)**: útil em staging para não disparar e-mails reais. Os logs estruturados registram apenas um fingerprint `sha256` truncado do destinatário — **nunca** o endereço cru nem OTP/assunto sensível.

---

## 6. CLI Administrativa, Dead Letter Queue e Limpeza Periódica

Execute dentro do ambiente da API (`uv run python -m app.cli ...` em dev ou `/opt/venv/bin/python -m app.cli ...` no container):

### Usuários e seed
```bash
python -m app.cli create-user dev@example.com --superuser
python -m app.cli seed
```

### Dead Letter Queue (`dead_letters`)
Jobs que excedem `max_retries` (default `3`) são gravados uma única vez em `dead_letters`:
```bash
python -m app.cli list-dead-letters 50
python -m app.cli retry-dead-letter <id>
python -m app.cli discard-dead-letter <id>
```

### Auditoria e Tombstones LGPD (`audit_logs` / `erasure_logs`)
```bash
python -m app.cli list-audit-logs 50
python -m app.cli export-erasure-tombstones /var/backups/erasure-tombstones.json
python -m app.cli apply-erasures /var/backups/erasure-tombstones.json
```

### Limpeza periódica (`cleanup`)
A limpeza roda automaticamente todo dia às 04:00 UTC via task periódica **`retention.cleanup`** no worker Procrastinate (`app/core/retention.py`). Para disparo manual ou em cron externo:
```bash
python -m app.cli cleanup
```
O comando remove linhas expiradas de `kv_cache`, `sessions`, `auth_tokens`, `rate_limits`, `job_rate_limits`, `totp_recovery_codes`, `dead_letters` (30d `pending` / 90d resolvidas) e poda `procrastinate_jobs` finalizados com mais de 7 dias. Ver [docs/lgpd.md](lgpd.md).

---

## 7. Fluxo de CI/CD

- **CI (`.github/workflows/ci.yml`)**:
  - `backend`: `ruff`, `pyright` strict, `bandit`, `pytest` unitário
  - `backend-integration`: suíte real contra `postgres:18-alpine` subido por **testcontainers** (`pytest -m integration`, sem service container; `CI=true` faz a falta de Docker falhar o job) + `alembic check`
  - `frontend`: drift check do `.node-version`, `tsc --noEmit`, `biome check --error-on-warnings`, `vitest run`, `vite build`, `npm audit`
  - `e2e`: Playwright em modo mockado
  - `sast`, `dependency-audit`, `docker` (build, boot real de `migrate` + `api` + `worker`, scan Trivy) e `restore-test`
- **Deploy (`.github/workflows/deploy.yml`)**: build multi-arch/OCI no GHCR + SBOM SPDX + assinatura Cosign OIDC em tags `v*` ou `workflow_dispatch`.
- **SonarQube (`.github/workflows/sonarqube.yml`)**: análise estática e cobertura (`apps/api/coverage.xml` via `pytest-cov` e `apps/web/coverage/lcov.info` via `@vitest/coverage-v8`) configurada em `sonar-project.properties`. Roda em `push` na `main` e em `pull_request` apenas quando a variável de repositório `SONAR_ENABLED` é `'true'`, exigindo os secrets `SONAR_TOKEN` e `SONAR_HOST_URL` (`sonar.projectKey` usa o nome do repositório).

---

## 8. Redação de PII/segredos nos logs

Os logs passam por duas camadas de sanitização, ambas **fail-closed**: o que não está
explicitamente liberado vira `[REDACTED]`.

- **Aplicação + OTel** (`app/core/log_redaction.py`): redige por *chave* (lista explícita +
  sufixos como `_token`, `_password`, `_cpf`, `_email`) e, em strings livres, por padrão
  objetivo — e-mail, CPF formatado, `Bearer`, JWT, prefixos conhecidos (`sk_`, `ghp_`, …),
  telefone E.164 e OTP isolado. Processadores que terminam em `_fp` (fingerprints) e nomes
  técnicos (`table_name`, `span_name`, `task_name`, …) são preservados.
- **Procrastinate** (`app/jobs/log_redaction.py`): `task_kwargs`, `Job.call_string`,
  `Job.log_context()` e resultados de job usam **allowlist**, não blocklist — qualquer chave
  ou tipo fora dela é redigido. O filtro é instalado em `logging.Logger.handle`, então vale
  também para loggers filhos com `propagate=False` e para handlers anexados depois do boot.

A mesma política é aplicada no caminho OTel: `sanitize_log_attributes()` roda dentro do
`_StructlogSafeLoggingHandler`, antes do `LogRecord` virar atributo de span/log.

Adicionar um log com um campo novo não exige mexer nas listas — o default já é redigir. Para
tornar um campo visível, adicione-o à allowlist correspondente e cubra com teste em
`tests/test_lgpd_hygiene.py` ou `tests/test_properties_logging.py`.
