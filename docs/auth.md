# Auth, 2FA e auditoria

Guia de autenticação do monorepo: sessão opaca com bcrypt, 2FA opcional (TOTP e Passkey) e a receita opt-in de auditoria. O índice com links e atalhos vive no README.

## 2FA — TOTP e Passkey (opcional, opt-in por usuário)

A tabela `users` tem colunas `totp_enabled`/`totp_secret_enc`. O usuário liga quando quiser.

**TOTP (Google Authenticator, 1Password, etc.):**
1. UI chama `/auth/2fa/totp/setup` → gera segredo temporário em `auth_tokens` (`kind="totp_setup"`, TTL 15 min) sem sobrescrever o segredo ativo em `user_pii`, devolvendo `{secret, otpauth_uri}` (se já ativo, exige step-up auth)
2. UI chama `/auth/2fa/totp/confirm` com o primeiro código → promove o segredo para `user_pii`, ativa TOTP, substitui recovery codes antigos por 10 novos (mostrar 1x só)
3. Próximo login: senha OK → UI mostra campo de código → `/auth/2fa/verify` (pending token com chave SHA-256 em `auth_tokens`) → cookie setado
4. Gestão em `/security`: `/auth/2fa/status` informa estado atual e códigos restantes; `/auth/2fa/totp/recovery-codes/regenerate` gera 10 novos códigos e `/auth/2fa/totp/disable` desativa o TOTP.

**Passkey (Touch ID, Face ID, chave de segurança):**
1. UI chama `/auth/2fa/passkey/register/options` → `navigator.credentials.create()` → `register/verify` (aceita `name` opcional do dispositivo)
2. Login 2FA (após senha): botão "Usar passkey" → `navigator.credentials.get()` → `/auth/2fa/passkey/login/verify` → cookie setado
3. Login direto sem senha (passwordless / discoverable credential): botão "Entrar com passkey" em `/login` → `/auth/2fa/passkey/passwordless/options` → `navigator.credentials.get()` → `/auth/2fa/passkey/passwordless/verify` → cookie setado
4. Gestão em `/security`: lista passkeys cadastradas e permite remover via `DELETE /auth/2fa/passkey/{passkey_id}`.

Recovery codes são aceitos no lugar do TOTP (caso o usuário perca o app).

---

## Auth

- Senha: **bcrypt** (custo 12, via lib `bcrypt` direto). Register e login rejeitam senhas acima de 72 **bytes UTF-8** na fronteira (Pydantic) e no hash — nada é truncado em silêncio.
- Sessão: **token opaco** em cookie `HttpOnly`, `SameSite=Lax`, `Secure` e prefixo `__Host-` em prod (`USE_HOST_COOKIE_PREFIX=true`), além de proteção CSRF por verificação de `Origin` / `Sec-Fetch-Site` / `Referer` (`CsrfOriginMiddleware`).
- O cookie armazena o token cru; o banco guarda `sha256(token)` em `sessions.token_hash` (índice unique) junto de `reauth_at` (step-up auth) e `active_org_id` (contexto multi-tenant).
- Logout = `DELETE FROM sessions WHERE token_hash = …` → revogação instantânea. Gestão completa em `/api/v1/auth/sessions` (listar, revogar sessão específica, encerrar outras sessões).
- Verificação de e-mail: `users.email_verified_at` + token durável na tabela `auth_tokens` + `/auth/email/verify` e `/auth/email/resend-verification` (exigência no login configurável via `REQUIRE_EMAIL_VERIFICATION`). Validar posse do e-mail via `/auth/otp/email/verify` também marca `email_verified_at`.
- Rotação de chave: `SECRET_KEY_PREVIOUS` mantém leitura transitória de PII cifrado, TOTP (`MultiFernet`) e `blind_index_candidates` durante a troca de `SECRET_KEY`.
- Step-up authentication: operações sensíveis (desativar TOTP, regenerar recovery codes, reconfigurar TOTP ativo, remover passkey) exigem `POST /api/v1/auth/reauth` recente ou `current_password` no payload.
- Endpoints em `/api/v1/auth/{register,login,logout,me,reauth}` e gestão de senha em `/api/v1/auth/password/{change,forgot,reset}` (com envio de link de recuperação via fila `email.send` e revogação de sessões ao redefinir/alterar senha).
- `/auth/login` responde no mesmo tempo para e-mail inexistente e senha errada (verificação contra um hash dummy via `asyncio.to_thread` para não travar o event loop) e emite log de auditoria com um fingerprint do e-mail — nunca o endereço cru.
- **Autorização (ABAC):** toda regra de permissão vive em `apps/api/app/permissions/rules.py` (`Rule`, `Action`, `Resource`, `Actor` com `org_id`/`org_role`, `authorize`, `to_sql`). Endpoints nunca fazem checagens ad-hoc de `is_superuser`. Deny-by-default.
- Políticas atuais: `user:list` e `email:create` exigem papel administrativo (`Role.ADMIN`); `user:delete` permite o próprio usuário ou admin; recursos multi-tenant (`organization`, `membership`) validam `org_id` e hierarquia de `org_role` (`owner` gerencia tudo e exclui a org; `admin` gerencia apenas `admin`/`member` de terceiros e não pode convidar/promover `owner`), com convites assíncronos por e-mail (`/orgs/{org_id}/invites` → `/orgs/invites/accept`) sem vazar PII.
- **Isolamento multi-tenant sem RLS:** o isolamento entre organizações é garantido pelo motor ABAC (`RESOURCE_COLUMNS` + `_SAME_ORG` + `to_sql()` com `WHERE __SCOPE__` em listagens + `authorize()` nos serviços), sem depender de Row-Level Security no PostgreSQL. Todo novo recurso de negócio multi-tenant deve seguir esse contrato.

---

## Auditoria (`audit_logs` e trigger genérico)

O template inclui na baseline a tabela append-only **`audit_logs`** (sem PII) e a função trigger **`audit_row_changes(...)`** (detalhes completos de privacidade e retenção em [docs/lgpd.md](lgpd.md)):

- `created_at`/`updated_at` com default do banco (`set_updated_at()` em `users`, `user_pii` e `organizations`).
- O audit de auth (`auth.login`/`auth.register`/`auth.logout`) segue como **log estruturado** (structlog): `outcome`, fingerprint sha256 truncado do e-mail e `trace_id`.
- Eventos de ciclo de vida e segurança (`user.registered`, `user.updated`, `user.erased`, `user.exported`, trocas de senha, 2FA, criação/membros de organização) são gravados na mesma transação via `app/core/audit.py::record_audit(...)` com `trace_id` e metadados sanitizados.
- Com o **PII Vault** (`users` × `user_pii`, AD-042), `DELETE /users/{id}` preserva `users.id` com `status = 'erased'`, mantendo a integridade referencial de `audit_logs` e `erasure_logs` sem reter dados pessoais.

Quando o projeto criar novas tabelas de negócio (ex.: `pedidos`), basta anexar a função trigger já instalada na baseline:

### 1. Trigger na tabela auditada

Exemplo para uma tabela `pedidos` (passando nos argumentos as colunas com PII que devem ser omitidas do `metadata`):

```sql
CREATE TRIGGER trg_pedidos_audit
AFTER INSERT OR UPDATE OR DELETE ON pedidos
FOR EACH ROW EXECUTE FUNCTION audit_row_changes('shipping_address_raw', 'cpf_raw');
```

O trigger cobre `INSERT`/`UPDATE`/`DELETE`, não `SELECT` nem DDL. `app.actor_id` ausente ou vazio vira `NULL` (sistema).

### 2. Ator: `SET LOCAL` na mesma transação

Use `await set_audit_actor(session, actor.id, org_id=...)` (de `app/core/audit.py`), ou diretamente em SQL:

```sql
BEGIN;
SELECT set_config('app.actor_id', $1, true);  -- $1 = UUID do ator
-- <DML na tabela auditada>
COMMIT;
```

A transação explícita é obrigatória: `set_config(..., true)` é local e morre no fim da transação (no SQLAlchemy, `begin` → `set_config` → DML → `commit`). Com `DATABASE_URL_POOLER` e pgbouncer em `pool_mode=transaction` isso é seguro por construção, porque o estado nunca atravessa a transação (AD-037).

O ator vem do **servidor** — a sessão opaca validada no cookie —, **nunca** do body da request. Aceitar um `updated_by` enviado pelo cliente é deixar qualquer um forjar a trilha.

### 3. Privilégios

A role da aplicação precisa de `INSERT` (e `SELECT`, se for consultar) em `audit_logs`, mas **não** de `UPDATE`/`DELETE`:

```sql
REVOKE UPDATE, DELETE ON audit_logs, erasure_logs FROM app;
```

O trigger roda como invoker; sem o `INSERT` a DML na tabela auditada falha. Se a role da app for **owner** da tabela de auditoria, o `REVOKE` não a limita (owner pode se re-conceder) — crie a tabela com outro owner (o role das migrations) para o append-only valer.

### 4. LGPD e retenção

- Grave o **delta** (o que mudou), não before/after completo — duplicar PII no log amplia o escopo da LGPD. No `INSERT`/`DELETE` a linha inteira é o delta; omita colunas sensíveis (ex.: `to_jsonb(NEW) - 'campo_sensivel'`).
- Para identificar o titular use hash/fingerprint do e-mail (o repo já faz sha256 truncado no audit de auth), não o endereço cru.
- Retenção **menor** que a dos dados de negócio e documentada. A limpeza periódica segue o padrão unificado em [`app/core/retention.py`](../apps/api/app/core/retention.py) via worker Procrastinate (ver [docs/lgpd.md](lgpd.md)).

Guia extraído do README. Índice e atalhos: [README](../README.md).


## Sistema de Autorização ABAC (Padrão Ouro)

O projeto adota o padrão de Attribute-Based Access Control (ABAC) com **Single Source of Truth (SSOT)**:

1. **Definição de Regras (`apps/api/app/permissions/rules.py`):**
   - As regras são declarativas e residem exclusivamente neste arquivo.
   - Suporte a granularidade de campos (`fields`: colunas liberadas para leitura/mutação).
   - Condições avaliadas sobre o Ator, o Recurso e o Ambiente.

2. **Database Pushdown (`apps/api/app/permissions/sql.py`):**
   - Compila regras diretamente para predicados `WHERE` parametrizados com bind params (`to_sql()`).
   - Garante que listagens em lote retornem apenas o que o ator tem direito de enxergar antes de chegar na memória.

3. **Service Layer Desacoplada (`apps/api/app/services/`):**
   - Os endpoints HTTP apenas validam esquemas e repassam a execução para os serviços (`users`, `outbound_email`).
   - Toda checagem e mutação passa por `authorize()`.

4. **Frontend em Paridade Estrita (`apps/web/src/lib/permissions/`):**
   - O backend expõe o endpoint `GET /api/v1/permissions/me` com o manifesto de políticas do usuário.
   - O frontend avalia as mesmas regras usando o motor em `src/lib/permissions/engine.ts` e o hook `usePermissions()`.
   - O componente `<Can action="..." resource="...">` condiciona elementos visuais sem divergência de regra.
   - Paridade 100% garantida pela suíte de conformance compartilhada (`permissions_conformance.json`).

---

## API Keys (M2M e Mobile via `Authorization: Bearer`)

Para clientes mobile nativos e integrações servidor-a-servidor (webhooks, CLIs, workers externos), o template oferece API Keys opacas por organização (`api_keys`):

- **Criação e revogação** (requer papel `owner` ou `admin` na organização via `Resource.API_KEY`):
  - `GET /api/v1/orgs/{org_id}/api-keys` — lista metadados (`key_prefix`, `scopes`, `last_used_at`, `expires_at`, `revoked_at`).
  - `POST /api/v1/orgs/{org_id}/api-keys` — gera chave `<app_slug>_sk_<random>` e devolve o segredo cru **uma única vez** (`secret`); apenas o SHA-256 (`key_hash`) fica salvo no Postgres.
  - `DELETE /api/v1/orgs/{org_id}/api-keys/{key_id}` — revogação imediata (`revoked_at`).
- **Autenticação Bearer**:
  - `GET /api/v1/api-keys/whoami` valida o header `Authorization: Bearer <api_key>`.
  - Endpoints habilitados com `CurrentAuthActor` (ex.: `orgs/{org_id}/files*`) aceitam tanto sessão em cookie quanto `Authorization: Bearer <api_key>`, aplicando `require_api_key_scope(...)` e as regras ABAC da organização da chave.
  - `CsrfOriginMiddleware` dispensa verificação de `Origin` somente quando há `Authorization: Bearer` **sem** cookie de sessão na requisição.

## OAuth 2.0 / OIDC (opt-in)

- Provedores suportados por configuração (`OAUTH_GOOGLE_*`, `OAUTH_GITHUB_*`, `OAUTH_OIDC_*`): quando nenhum está configurado, `GET /api/v1/config` retorna `oauth_providers: []` e os endpoints `/api/v1/auth/oauth/{provider}/start` respondem `404`.
- **Segurança**: PKCE (`S256`), `state`/`nonce` de uso único em `auth_tokens` (`kind="oauth_state"`), cookie `HttpOnly` de bind anti-Login-CSRF (`<app_slug>_oauth_bind`) e validação de `id_token` (`RS256`/`ES256`) com JWKS cacheado em `kv_cache`.
- **Account linking & 2FA**: vínculo automático por e-mail só ocorre quando o provedor confirma `email_verified=true`. Se o usuário vinculado tiver TOTP ou Passkey ativo, o callback redireciona para `/login?pending_2fa=...&methods=...` em vez de abrir sessão direta.
- **Contas sem senha & anti-lockout**: `user_pii.password_hash` é nullable (`UserOut.has_password`), permitindo contas OAuth-only e definição posterior da primeira senha em `/security`. `DELETE /api/v1/auth/identities/{id}` retorna `409` se for o último método de login da conta.
