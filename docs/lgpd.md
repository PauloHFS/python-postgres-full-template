# LGPD, Privacidade por Design e Retenção de Dados

Guia técnico de conformidade com a **LGPD** (Lei nº 13.709/2018) e **GDPR** aplicado à arquitetura **Postgres-only** deste repositório.

O modelo adotado é incremental em **3 níveis**:
- **Nível 1 (Higiene Base — implementado)**: minimização e redação de PII em tabelas efêmeras, filas, logs e observabilidade, com retenção unificada no worker Procrastinate.
- **Nível 2 (PII Vault + Auditoria + Portabilidade — implementado)**: separação física entre identidade técnica (`users`) e cofre de dados pessoais (`user_pii`), travas legais (`legal_hold_until`), comprovante/tombstone (`erasure_logs`), trilha append-only sem PII (`audit_logs`), utilitários criptográficos (`HKDF` + `AES-256-GCM` + `Blind Index`) e receita pronta para documentos fiscais (`Art. 16, I`).
- **Nível 3 (Crypto-Shredding com KMS + Key Store isolado — futuro)**: documentado ao final para sistemas que adotarem Event Sourcing/Kafka/Data Lake ou backups multi-anuais.

---

## 1. Inventário Técnico de Dados (ROPA do Template)

| Tabela | Dados armazenados | Contém PII? | Base legal típica | Retenção / Exclusão |
|---|---|---|---|---|
| `users` | `id`, `status`, `is_active`, `is_superuser`, `totp_enabled`, `legal_hold_until`, `erased_at` | **Não** (apenas UUID e flags técnicas) | Execução de contrato / Legítimo interesse / Obrigação legal | Mantida com `status = 'erased'` para preservar FKs |
| `user_pii` | `email`, `password_hash`, `full_name`, `totp_secret_enc` | **Sim (PII Vault 1:1)** | Execução de contrato | **Hard Delete** imediato no pedido de esquecimento |
| `organizations` / `memberships` | `name`, `slug`, `role`, vínculo `org_id ↔ user_id` | Indireto (`name`/`slug` em org pessoal) | Execução de contrato | Orgs de membro único são apagadas junto com o titular |
| `sessions` | `token_hash`, `user_agent`, `ip`, `last_seen`, `expires_at` | Sim (`ip`, `user_agent`) | Segurança / Execução de contrato | Apagada na exclusão da conta e purgada 7 dias após expirar |
| `user_passkeys` / `totp_recovery_codes` | `credential_id`, `public_key`, `code_hash` | Credenciais de auth | Segurança (Art. 46) | Apagadas na exclusão da conta; recovery codes usados purgados em 90 dias |
| `rate_limits` | `key` (`ip:endpoint` ou `acct:<scope>:<hmac>`) | Apenas IP em `ip:*`; **conta hasheada via HMAC** | Segurança / Prevenção à fraude | Purgada após **1 dia** |
| `auth_tokens` | `key`, `kind`, `payload` (`{"user_id": "..."}`) | Não (sem e-mail cru) | Execução de contrato | Uso único (`DELETE RETURNING`) ou purga 1h após expirar |
| `procrastinate_jobs` / `dead_letters` | Payloads de envio de e-mail; DLQ redige `text`/`html` e substitui `to` por `fp:<sha256>` | Transitório na fila | Execução de contrato | Jobs concluídos purgados em **7 dias**; DLQ em **30 dias** (`pending`) / **90 dias** (resolvida) |
| `erasure_logs` | `user_id`, `actor_id`, `reason`, `erased_at` | **Não** | Cumprimento de obrigação legal (Art. 18, VI) | Tombstone permanente (sem PII) |
| `audit_logs` | `entity_type`, `entity_id`, `action`, `actor_id`, `org_id`, `trace_id`, `metadata` | **Não** (sanitização automática) | Segurança e prestação de contas | Política de retenção definida por produto |

---

## 2. Nível 1 — Higiene de PII e Retenção Unificada

Implementado transversalmente no código da API e do Worker:

1. **Chaves de Rate Limit sem e-mail cru**: [`app/core/ratelimit.py`](../apps/api/app/core/ratelimit.py) usa `blind_index(account, purpose="rate-limit")[:32]` em `build_account_key`, evitando gravar endereços de e-mail em `rate_limits`.
2. **Logs estruturados e OTel sem PII**: [`app/core/logging.py`](../apps/api/app/core/logging.py) aplica o processor `redact_pii` (também conectado no handler OTLP de [`app/core/observability.py`](../apps/api/app/core/observability.py)), redigindo campos sensíveis (`email`, `password`, `token`, `cpf`, `text`, `html`) enquanto preserva fingerprints (`email_fp`, `recipients_fp`).
3. **Sentry / Rustrak com scrubbing**: `setup_sentry()` define `send_default_pii=False` e o `before_send` (`scrub_sentry_event`) remove headers de autenticação/IP (`cookie`, `authorization`, `x-forwarded-for`), campos sensíveis do payload e `user.email`/`user.ip_address`.
4. **Dead Letter Queue (DLQ) sanitizada**: antes de persistir em `dead_letters`, [`app/jobs/app.py`](../apps/api/app/jobs/app.py) (`sanitize_dead_letter_kwargs`) converte `to` em fingerprint `fp:<sha256[:12]>` e redige `text`, `html`, `body`, `token` e `password`.
5. **Retenção unificada no Procrastinate (sem `pg_cron`)**:
   - Fonte única de verdade em [`app/core/retention.py`](../apps/api/app/core/retention.py) (`CLEANUP_QUERIES` + `run_retention_cleanup()`).
   - Executada automaticamente todo dia às 04:00 UTC pela task periódica [`retention.cleanup`](../apps/api/app/jobs/tasks/retention.py) no worker Procrastinate e sob demanda via `python -m app.cli cleanup`.
   - `procrastinate_jobs` finalizados são purgados em **7 dias**; `dead_letters` em `pending` têm teto de **30 dias** (resolvidas/descartadas, **90 dias**).

---

## 3. Nível 2 — PII Vault, Auditoria Append-Only e Direitos do Titular

### A. PII Vault (`users` × `user_pii`)
O problema clássico de compliance é o conflito entre **esquecimento (LGPD Art. 18, VI)** e **integridade referencial/fiscal**: `ON DELETE CASCADE` destruiria histórico contábil e auditoria, enquanto `ON DELETE RESTRICT` impediria apagar o titular.

A solução implementada separa a entidade técnica do cofre pessoal:
- `users`: armazena apenas `id`, `status` (`active` | `erased`), flags técnicas, `legal_hold_until`, `legal_hold_reason` e `erased_at`.
- `user_pii`: relação `1:1` (`user_id` PK/FK) contendo `email` (`CITEXT UNIQUE`), `password_hash`, `full_name` e `totp_secret_enc`.

### B. Fluxo ACID do Direito ao Esquecimento (`DELETE /api/v1/users/{user_id}`)
Implementado em [`app/services/users.py`](../apps/api/app/services/users.py) (`delete_user` / `erase_user_data`) e [`app/api/v1/endpoints/users.py`](../apps/api/app/api/v1/endpoints/users.py):
1. **Autorização ABAC**: `Action.DELETE` sobre `Resource.USER` (o próprio usuário ou `Role.ADMIN`).
2. **Step-up Auth na auto-exclusão**: quando `actor.id == user_id`, exige `verify_step_up(ctx)` (reautenticação recente via `POST /api/v1/auth/reauth`).
3. **Bloqueio de retenção legal (`409 Conflict`)**: recusa exclusão se `legal_hold_until > now()`.
4. **Proteção multi-tenant (`409 Conflict`)**: recusa exclusão se o usuário for o único `owner` de uma organização com outros membros (exige transferência de posse antes).
5. **Limpeza de orgs pessoais órfãs**: organizações onde o usuário é o único membro são removidas na mesma transação (eliminando PII residual em `organizations.name`/`slug`).
6. **Hard Delete no Vault + Anonimização**: remove `memberships`, `sessions`, `totp_recovery_codes`, `user_passkeys`, `auth_tokens` do titular e executa `DELETE FROM user_pii`. Em seguida marca `users.status = 'erased'`, zera flags de acesso e preenche `erased_at = now()`.
7. **Comprovante + Auditoria + Cookie**: insere registro sem PII em `erasure_logs` e `audit_logs` (`user.erased`), e limpa o cookie de sessão na resposta HTTP.

### C. Direito de Acesso e Portabilidade (Art. 18, II e V)
- Endpoint `GET /api/v1/users/me/export` (rate-limited a 5/hora) devolve `UserDataExportOut` com perfil, organizações/papéis, sessões ativas e passkeys (sem hashes nem segredos TOTP) e grava evento `user.exported` em `audit_logs`.
- Disponível na interface em `/security` ("Privacidade e dados (LGPD)" → *Exportar meus dados (JSON)*).

### D. Auditoria Append-Only (`audit_logs`)
- Helper transacional `record_audit(...)` em [`app/core/audit.py`](../apps/api/app/core/audit.py) grava eventos sem PII (`entity_type`, `entity_id`, `action`, `actor_id`, `org_id`, `trace_id`, `metadata` sanitizado) na mesma transação das mutações críticas (registro, alteração de usuário, exclusão, exportação, troca/reset de senha, 2FA, organizações/membros).
- Para futuras tabelas de negócio (`orders`, `contracts`, `invoices`), a baseline já instala a função trigger `audit_row_changes('col_pii_1', ...)`, alimentada via `await set_audit_actor(session, actor.id, org_id=...)` na mesma transação (`SET LOCAL`, seguro com PgBouncer em `pool_mode=transaction`):
  ```sql
  CREATE TRIGGER trg_orders_audit
  AFTER INSERT OR UPDATE OR DELETE ON orders
  FOR EACH ROW EXECUTE FUNCTION audit_row_changes('shipping_address_raw');
  ```
- **Por que não há `GET /api/v1/audit-logs` na API por padrão?** Sem uma interface administrativa de compliance no frontend, expor a trilha inteira em HTTP só amplia a superfície de ataque. A consulta operacional é feita via CLI (`python -m app.cli list-audit-logs [limit]`) ou SQL direto; se o produto construir uma tela de auditoria, basta criar uma rota com `authorize_class(actor, Action.LIST, Resource.AUDIT_LOG)`.
- Em produção, recomenda-se revogar mutação da role da aplicação na tabela: `REVOKE UPDATE, DELETE ON audit_logs, erasure_logs FROM app;`.

### E. Criptografia Aplicada (`app/core/crypto.py`)
Pronto para cifrar novos campos sensíveis de negócio (`cpf_enc`, `phone_enc`, `nfe_xml_enc`) mantendo busca exata quando necessário:
- **HKDF-SHA256 (`derive_key`)**: isola chaves por finalidade (`purpose="totp"`, `"pii"`, `"blind-index"`, `"rate-limit"`) a partir de `SECRET_KEY`.
- **AES-256-GCM (`encrypt_pii` / `decrypt_pii`)**: formato `0x01 || nonce(12B) || ciphertext+tag`, exigindo **AAD** (ex.: `aad=f"{user_id}:cpf"`) para impedir troca de ciphertext entre registros.
- **Blind Index (`blind_index`)**: HMAC-SHA256 normalizado para índices únicos/lookup em colunas cifradas sem armazenar o dado em claro.

### F. Tombstones de Backup (Janela de 14 dias)
Como [`scripts/backup.sh`](../scripts/backup.sh) mantém retenção curta de dumps cifrados (14 dias), a garantia de que um restore não "ressuscita" um usuário apagado é feita por **lista de supressão (`erasure_logs`)**:
```bash
# Antes/fora do ciclo do backup principal (guarde o JSON no cofre de ops):
python -m app.cli export-erasure-tombstones /var/backups/erasure-tombstones.json

# Imediatamente após restaurar um dump antigo e antes de reabrir o tráfego:
python -m app.cli apply-erasures /var/backups/erasure-tombstones.json
```

### G. Receita Pronta: Obrigações Fiscais / NF-e (Art. 16, I da LGPD)
Quando o produto emitir NF-e, boletos ou contratos com guarda legal obrigatória (5 a 10 anos), **não** bloqueie a exclusão da conta operacional inteira nem apague o XML fiscal antes do prazo legal:
```sql
CREATE TABLE orders (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    total_cents BIGINT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE fiscal_documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id        UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    nfe_xml_enc     BYTEA NOT NULL, -- cifrado via encrypt_pii(..., aad=f"{order_id}:nfe")
    legal_basis     TEXT NOT NULL DEFAULT 'obrigacao_legal_fiscal',
    retention_until TIMESTAMPTZ NOT NULL, -- ex.: issued_at + interval '5 years 6 months'
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
```
Assim, ao solicitar esquecimento: `user_pii` sofre Hard Delete, `orders` permanece íntegra apontando para `users.id` anônimo (`status = 'erased'`), e `fiscal_documents` permanece isolada com acesso restrito até `retention_until`, quando uma task periódica no Procrastinate a elimina.

---

## 4. Nível 3 — Guia Futuro: Crypto-Shredding com KMS (Não Implementado)

O template **não** implementa Crypto-Shredding por chave individual neste momento porque o custo operacional e os riscos de Disaster Recovery são desproporcionais para aplicações Postgres-only com backups de 14 dias.

### Quando migrar para o Nível 3
Adote Crypto-Shredding quando pelo menos **um** destes cenários se tornar real:
1. O sistema passar a publicar PII em **streams/logs imutáveis** (Kafka, Event Sourcing, S3 WORM, Data Lake) onde `DELETE` não existe.
2. Compliance/contrato exigir **retenção de backups de meses ou anos** (além da janela curta de 14 dias) sem possibilidade de reprocessar dumps após restauração.
3. Auditoria externa exigir **inacessibilidade criptográfica imediata** em mídia fria.

### Arquitetura correta (Envelope Encryption + Key Store isolado)
1. **Nunca armazene a DEK no mesmo dump dos dados**: mantenha um Key Store dedicado (OpenBao/HashiCorp Vault, AWS/GCP KMS ou banco separado excluído dos snapshots de longa retenção).
2. **Envelope Encryption**:
   - **KEK** (Key Encryption Key) gerenciada no KMS (1 por ambiente/tenant, rotacionável).
   - **DEK** (Data Encryption Key AES-256-GCM) gerada por usuário (`user_id`), cifrada pela KEK e armazenada no Key Store com versão (`key_version`).
3. **Cuidados obrigatórios**:
   - **Paradoxo de DR do Key Store**: se o Key Store tiver backups longos sem lista de revogação, restaurar o Key Store ressuscita chaves trituradas; se não tiver backup, perda do Key Store destrói toda a base. O Key Store deve replicar síncrono (HA) e manter um log WORM de `revoked_key_ids`.
   - **Caminho incremental a partir do Nível 2**: como `users` e `user_pii` já estão isolados e `encrypt_pii`/`decrypt_pii` já carregam byte de versão (`0x01`), basta introduzir versão `0x02` delegando a obtenção da DEK por `user_id` para o adaptador de Key Store/KMS, sem alterar os fluxos de negócio nem os UUIDs de referência.
