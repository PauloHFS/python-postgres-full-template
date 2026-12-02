"""Baseline schema: todas as tabelas num único arquivo.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-10-04 00:00:00

Este é o **baseline** do template: um único arquivo, sem histórico
incremental. Não existem migrations 0002+ neste repositório. Para evoluir o
schema, crie uma nova revision a partir daqui com
`alembic revision --autogenerate -m "..."`.

Conteúdo (ordem de criação):

  1. Extensões            (citext obrigatória; retenção roda no Procrastinate)
  2. users + user_pii     (identidade técnica separada do PII Vault 1:1)
  3. organizations        (multi-tenancy + memberships)
  4. sessions             (FK -> users)
  5. kv_cache / auth_tokens
  6. rate_limits + jobs   (job_rate_limits + dead_letters)
  7. 2FA                  (totp_recovery_codes + user_passkeys)
  8. LGPD & Auditoria     (erasure_logs + audit_logs + audit_row_changes())
  9. Procrastinate schema

Portabilidade: UUIDs usam `gen_random_uuid()` (built-in desde o PG13), então
uuid-ossp não é necessária. `pg_cron` foi removido — a limpeza periódica roda
via Procrastinate (`retention.cleanup`) e CLI (`python -m app.cli cleanup`).

Idempotente: usa IF NOT EXISTS nos CREATE TABLE principais.
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _apply_procrastinate_schema() -> None:
    """Aplica procrastinate/sql/schema.sql via connector sync (psycopg3).

    Imports locais: evitam custo/side-effects ao carregar o grafo de revisões.
    """
    from app.core.config import settings
    from procrastinate import SyncPsycopgConnector
    from procrastinate.schema import SchemaManager

    connector = SyncPsycopgConnector(conninfo=settings.database_url_procrastinate)
    connector.open()
    try:
        SchemaManager(connector=connector).apply_schema()
    finally:
        connector.close()


# =============================================================================
# UP
# =============================================================================
def upgrade() -> None:
    # ---------- 1. Extensões -------------------------------------------------
    # citext é usada por user_pii.email e organizations.slug: obrigatória.
    op.execute("CREATE EXTENSION IF NOT EXISTS citext;")

    # ---------- 2. users (identidade técnica, sem PII) -----------------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            status            TEXT NOT NULL DEFAULT 'active'
                              CONSTRAINT ck_users_status CHECK (status IN ('active', 'erased')),
            is_active         BOOLEAN NOT NULL DEFAULT TRUE,
            is_superuser      BOOLEAN NOT NULL DEFAULT FALSE,
            email_verified_at TIMESTAMPTZ,
            totp_enabled      BOOLEAN NOT NULL DEFAULT FALSE,
            totp_confirmed_at TIMESTAMPTZ,
            legal_hold_until  TIMESTAMPTZ,
            legal_hold_reason TEXT,
            erased_at         TIMESTAMPTZ,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index("ix_users_created_at", "users", ["created_at"], if_not_exists=True)

    # ---------- updated_at trigger
    op.execute("""
        CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)
    # Um statement por op.execute: o Alembic roda com engine async (asyncpg),
    # que usa prepared statement e rejeita múltiplos comandos no mesmo.
    op.execute("DROP TRIGGER IF EXISTS trg_users_updated_at ON users;")
    op.execute("""
        CREATE TRIGGER trg_users_updated_at
        BEFORE UPDATE ON users
        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
    """)

    # ---------- 2a. user_pii (PII Vault 1:1 — Hard Delete no esquecimento) ---
    op.execute("""
        CREATE TABLE IF NOT EXISTS user_pii (
            user_id         UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            email           CITEXT NOT NULL CONSTRAINT uq_user_pii_email UNIQUE,
            password_hash   TEXT,
            full_name       TEXT,
            totp_secret_enc BYTEA,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_user_pii_updated_at ON user_pii;")
    op.execute("""
        CREATE TRIGGER trg_user_pii_updated_at
        BEFORE UPDATE ON user_pii
        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
    """)

    # ---------- 2b. organizations & memberships (multi-tenancy) --------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS organizations (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name        TEXT NOT NULL,
            slug        CITEXT NOT NULL CONSTRAINT uq_organizations_slug UNIQUE,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_organizations_updated_at ON organizations;")
    op.execute("""
        CREATE TRIGGER trg_organizations_updated_at
        BEFORE UPDATE ON organizations
        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
    """)

    op.execute("""
        CREATE TABLE IF NOT EXISTS memberships (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role        TEXT NOT NULL DEFAULT 'member'
                        CONSTRAINT ck_memberships_role CHECK (role IN ('owner', 'admin', 'member')),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_memberships_org_user UNIQUE (org_id, user_id)
        );
    """)
    op.create_index("ix_memberships_org_id", "memberships", ["org_id"], if_not_exists=True)
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"], if_not_exists=True)

    # ---------- 3. sessions (server-side) ------------------------------------
    # Token opaco, armazenamos só o hash; cookie envia o token cru.
    op.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id       UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            active_org_id UUID REFERENCES organizations(id) ON DELETE SET NULL,
            token_hash    TEXT NOT NULL CONSTRAINT uq_sessions_token_hash UNIQUE,
            user_agent    TEXT,
            ip            INET,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
            reauth_at     TIMESTAMPTZ,
            expires_at    TIMESTAMPTZ NOT NULL
        );
    """)
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"], if_not_exists=True)
    op.create_index("ix_sessions_active_org_id", "sessions", ["active_org_id"], if_not_exists=True)
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"], if_not_exists=True)

    # ---------- 4. kv_cache (UNLOGGED) ---------------------------------------
    op.execute("""
        CREATE UNLOGGED TABLE IF NOT EXISTS kv_cache (
            key         TEXT PRIMARY KEY,
            value       JSONB NOT NULL,
            expires_at  TIMESTAMPTZ,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index("ix_kv_cache_expires_at", "kv_cache", ["expires_at"], if_not_exists=True)

    # ---------- 4b. auth_tokens (LOGGED) -------------------------------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS auth_tokens (
            key          TEXT PRIMARY KEY,
            kind         TEXT NOT NULL,
            user_id      UUID,
            secret_hash  TEXT,
            payload      JSONB NOT NULL,
            attempts     INTEGER NOT NULL DEFAULT 0,
            expires_at   TIMESTAMPTZ NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index("ix_auth_tokens_kind", "auth_tokens", ["kind"], if_not_exists=True)
    op.create_index("ix_auth_tokens_user_id", "auth_tokens", ["user_id"], if_not_exists=True)
    op.create_index("ix_auth_tokens_expires_at", "auth_tokens", ["expires_at"], if_not_exists=True)

    # ---------- 5. rate_limits -----------------------------------------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS rate_limits (
            key          TEXT PRIMARY KEY,
            count        INTEGER NOT NULL DEFAULT 0,
            window_start TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_rate_limits_window_start ON rate_limits (window_start);"
    )

    # ---------- 6. jobs: rate limit por kind/chave + dead-letter queue ------
    op.execute("""
        CREATE TABLE IF NOT EXISTS job_rate_limits (
            kind         TEXT NOT NULL,
            key          TEXT NOT NULL,
            window_start TIMESTAMPTZ NOT NULL,
            count        INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (kind, key, window_start)
        );
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS dead_letters (
            id              SERIAL PRIMARY KEY,
            kind            TEXT NOT NULL,
            key             TEXT NOT NULL DEFAULT '',
            payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
            error           TEXT NOT NULL,
            retries         INTEGER NOT NULL DEFAULT 0,
            original_job_id INTEGER,
            status          TEXT NOT NULL DEFAULT 'pending',
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at     TIMESTAMPTZ
        );
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_dead_letters_status_created
        ON dead_letters (status, created_at);
    """)

    # ---------- 7. 2FA: recovery codes + WebAuthn passkeys -------------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS totp_recovery_codes (
            id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id   UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            code_hash TEXT NOT NULL,
            used_at   TIMESTAMPTZ
        );
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_totp_recovery_codes_user_id ON totp_recovery_codes (user_id);"
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS user_passkeys (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id       UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            credential_id BYTEA NOT NULL CONSTRAINT uq_user_passkeys_credential_id UNIQUE,
            public_key    BYTEA NOT NULL,
            sign_count    BIGINT NOT NULL DEFAULT 0,
            name          TEXT NOT NULL DEFAULT 'passkey',
            transports    TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_used_at  TIMESTAMPTZ
        );
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_user_passkeys_user_id ON user_passkeys (user_id);")

    # ---------- 7b. Identidades federadas (OAuth2 / OIDC opt-in) -------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS user_identities (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id          UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provider         TEXT NOT NULL,
            provider_subject TEXT NOT NULL,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_login_at    TIMESTAMPTZ,
            CONSTRAINT uq_user_identities_provider_subject UNIQUE (provider, provider_subject)
        );
    """)
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"], if_not_exists=True)

    # ---------- 8. LGPD: erasure_logs (tombstone) + audit_logs ---------------
    op.execute("""
        CREATE TABLE IF NOT EXISTS erasure_logs (
            id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id   UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            actor_id  UUID REFERENCES users(id) ON DELETE RESTRICT,
            reason    TEXT NOT NULL DEFAULT 'user_request'
                      CONSTRAINT ck_erasure_logs_reason CHECK (
                          reason IN ('user_request', 'admin_action', 'retention_expired', 'backup_restore')
                      ),
            erased_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index("ix_erasure_logs_user_id", "erasure_logs", ["user_id"], if_not_exists=True)
    op.create_index("ix_erasure_logs_erased_at", "erasure_logs", ["erased_at"], if_not_exists=True)

    op.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id          BIGSERIAL PRIMARY KEY,
            entity_type TEXT NOT NULL,
            entity_id   UUID,
            action      TEXT NOT NULL,
            actor_id    UUID REFERENCES users(id) ON DELETE RESTRICT,
            org_id      UUID REFERENCES organizations(id) ON DELETE SET NULL,
            trace_id    TEXT,
            metadata    JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index(
        "ix_audit_logs_entity",
        "audit_logs",
        ["entity_type", "entity_id", "created_at"],
        if_not_exists=True,
    )
    op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"], if_not_exists=True)
    op.create_index("ix_audit_logs_org_id", "audit_logs", ["org_id"], if_not_exists=True)
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], if_not_exists=True)

    # ---------- 8b. API Keys (M2M / Mobile) & Stored Files (S3/R2) -----------
    op.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id       UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            created_by   UUID REFERENCES users(id) ON DELETE SET NULL,
            name         TEXT NOT NULL,
            key_prefix   TEXT NOT NULL,
            key_hash     TEXT NOT NULL CONSTRAINT uq_api_keys_key_hash UNIQUE,
            scopes       JSONB NOT NULL DEFAULT '[]'::jsonb,
            expires_at   TIMESTAMPTZ,
            last_used_at TIMESTAMPTZ,
            revoked_at   TIMESTAMPTZ,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.create_index("ix_api_keys_org_id", "api_keys", ["org_id"], if_not_exists=True)
    op.create_index("ix_api_keys_expires_at", "api_keys", ["expires_at"], if_not_exists=True)

    op.execute("""
        CREATE TABLE IF NOT EXISTS stored_files (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id       UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            uploaded_by  UUID REFERENCES users(id) ON DELETE SET NULL,
            object_key   TEXT NOT NULL CONSTRAINT uq_stored_files_object_key UNIQUE,
            filename     TEXT NOT NULL,
            content_type TEXT NOT NULL,
            size_bytes   BIGINT NOT NULL CONSTRAINT ck_stored_files_size_positive CHECK (size_bytes > 0),
            status       TEXT NOT NULL DEFAULT 'pending'
                         CONSTRAINT ck_stored_files_status CHECK (status IN ('pending', 'ready', 'deleted')),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            confirmed_at TIMESTAMPTZ
        );
    """)
    op.create_index(
        "ix_stored_files_org_status",
        "stored_files",
        ["org_id", "status", "created_at"],
        if_not_exists=True,
    )

    # ---------- 8c. Webhooks idempotentes & Billing / Subscriptions -----------
    op.execute("""
        CREATE TABLE IF NOT EXISTS webhook_events (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            provider     TEXT NOT NULL,
            event_id     TEXT NOT NULL,
            event_type   TEXT NOT NULL,
            payload      JSONB NOT NULL,
            status       TEXT NOT NULL DEFAULT 'pending'
                         CONSTRAINT ck_webhook_events_status CHECK (status IN ('pending', 'processed', 'failed', 'ignored')),
            attempts     INTEGER NOT NULL DEFAULT 0,
            error        TEXT,
            received_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at TIMESTAMPTZ,
            CONSTRAINT uq_webhook_events_provider_event UNIQUE (provider, event_id)
        );
    """)
    op.create_index(
        "ix_webhook_events_status_received",
        "webhook_events",
        ["status", "received_at"],
        if_not_exists=True,
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS org_subscriptions (
            id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id                   UUID NOT NULL
                                     CONSTRAINT uq_org_subscriptions_org_id UNIQUE
                                     REFERENCES organizations(id) ON DELETE CASCADE,
            provider                 TEXT NOT NULL DEFAULT 'manual',
            external_customer_id     TEXT,
            external_subscription_id TEXT,
            plan_code                TEXT NOT NULL DEFAULT 'free',
            status                   TEXT NOT NULL DEFAULT 'active'
                                     CONSTRAINT ck_org_subscriptions_status CHECK (status IN ('trialing', 'active', 'past_due', 'canceled', 'unpaid')),
            billing_type             TEXT,
            current_period_end       TIMESTAMPTZ,
            cancel_at_period_end     BOOLEAN NOT NULL DEFAULT FALSE,
            entitlement_overrides    JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_org_subscriptions_updated_at ON org_subscriptions;")
    op.execute("""
        CREATE TRIGGER trg_org_subscriptions_updated_at
        BEFORE UPDATE ON org_subscriptions
        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_org_subscriptions_ext_sub
        ON org_subscriptions (external_subscription_id)
        WHERE external_subscription_id IS NOT NULL;
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_org_subscriptions_ext_cust
        ON org_subscriptions (external_customer_id)
        WHERE external_customer_id IS NOT NULL;
    """)

    # Trigger genérico opt-in para futuras tabelas de negócio:
    # grava apenas o delta em `audit_logs`, omitindo colunas listadas em TG_ARGV.
    op.execute("""
        CREATE OR REPLACE FUNCTION audit_row_changes() RETURNS trigger AS $$
        DECLARE
            v_actor_raw TEXT := NULLIF(current_setting('app.actor_id', true), '');
            v_org_raw   TEXT := NULLIF(current_setting('app.org_id', true), '');
            v_trace_id  TEXT := NULLIF(current_setting('app.trace_id', true), '');
            v_actor     UUID;
            v_org       UUID;
            v_entity_id UUID;
            v_new       JSONB := '{}'::jsonb;
            v_old       JSONB := '{}'::jsonb;
            v_delta     JSONB := '{}'::jsonb;
            i           INTEGER;
        BEGIN
            IF v_actor_raw IS NOT NULL THEN
                v_actor := v_actor_raw::uuid;
            END IF;
            IF v_org_raw IS NOT NULL THEN
                v_org := v_org_raw::uuid;
            END IF;

            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                v_new := to_jsonb(NEW);
            END IF;
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                v_old := to_jsonb(OLD);
            END IF;

            FOR i IN 0 .. TG_NARGS - 1 LOOP
                v_new := v_new - TG_ARGV[i];
                v_old := v_old - TG_ARGV[i];
            END LOOP;

            BEGIN
                v_entity_id := COALESCE((v_new->>'id')::uuid, (v_old->>'id')::uuid);
            EXCEPTION WHEN OTHERS THEN
                v_entity_id := NULL;
            END;

            IF TG_OP = 'INSERT' THEN
                v_delta := v_new;
            ELSIF TG_OP = 'DELETE' THEN
                v_delta := v_old;
            ELSE
                SELECT COALESCE(jsonb_object_agg(n.key, n.value), '{}'::jsonb)
                  INTO v_delta
                  FROM jsonb_each(v_new) AS n
                  JOIN jsonb_each(v_old) AS o USING (key)
                 WHERE n.value IS DISTINCT FROM o.value;
            END IF;

            INSERT INTO audit_logs (entity_type, entity_id, action, actor_id, org_id, trace_id, metadata)
            VALUES (TG_TABLE_NAME, v_entity_id, TG_TABLE_NAME || '.' || lower(TG_OP), v_actor, v_org, v_trace_id, v_delta);

            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
    """)

    # ---------- 9. Procrastinate schema -------------------------------------
    # Schema oficial vem direto da lib (nunca duplicar ~600 linhas de SQL).
    _apply_procrastinate_schema()


# =============================================================================
# DOWN
# =============================================================================
def downgrade() -> None:
    # As tabelas procrastinate_* são geridas pela lib; não as dropamos aqui.
    op.execute("DROP TRIGGER IF EXISTS trg_org_subscriptions_updated_at ON org_subscriptions;")
    op.execute("DROP TABLE IF EXISTS org_subscriptions;")
    op.execute("DROP TABLE IF EXISTS webhook_events;")
    op.execute("DROP TABLE IF EXISTS stored_files;")
    op.execute("DROP TABLE IF EXISTS api_keys;")
    op.execute("DROP FUNCTION IF EXISTS audit_row_changes();")
    op.execute("DROP TABLE IF EXISTS audit_logs;")
    op.execute("DROP TABLE IF EXISTS erasure_logs;")

    op.execute("DROP TABLE IF EXISTS user_identities;")
    op.execute("DROP TABLE IF EXISTS user_passkeys;")
    op.execute("DROP TABLE IF EXISTS totp_recovery_codes;")

    op.execute("DROP TABLE IF EXISTS rate_limits;")
    op.execute("DROP TABLE IF EXISTS auth_tokens;")
    op.execute("DROP TABLE IF EXISTS kv_cache;")
    op.execute("DROP TABLE IF EXISTS dead_letters;")
    op.execute("DROP TABLE IF EXISTS job_rate_limits;")

    op.execute("DROP TABLE IF EXISTS sessions;")
    op.execute("DROP TABLE IF EXISTS memberships;")
    op.execute("DROP TRIGGER IF EXISTS trg_organizations_updated_at ON organizations;")
    op.execute("DROP TABLE IF EXISTS organizations;")
    op.execute("DROP TRIGGER IF EXISTS trg_user_pii_updated_at ON user_pii;")
    op.execute("DROP TABLE IF EXISTS user_pii;")
    op.execute("DROP TRIGGER IF EXISTS trg_users_updated_at ON users;")
    op.execute("DROP TABLE IF EXISTS users;")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at();")
