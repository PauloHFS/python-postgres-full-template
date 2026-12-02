# Backup e Restore do Banco de Dados

Guia de backup e restore do Postgres em produção e ambientes locais usando backups nativos do banco gerenciado ou os scripts do repositório (`scripts/backup.sh`, `scripts/restore.sh`, `scripts/test-restore.sh`).

---

## 1. Em Produção: Banco Gerenciado vs. Scripts do Repositório

- **Postgres gerenciado** (RDS, Neon, Supabase, Cloud SQL ou Postgres gerenciado pela sua plataforma de cloud): ative backups automáticos/PITR do próprio provedor e mantenha `scripts/backup.sh` opcionalmente para dumps lógicos portáveis off-site (S3 / Cloudflare R2).
- **Postgres self-hosted em VPS / Compose**: agende `scripts/backup.sh` via `cron` ou `systemd timer` no host enviando para Cloudflare R2 / S3 com criptografia (`BACKUP_ENCRYPT_PASSPHRASE`).

### Exemplo de agendamento (host/VPS para S3/R2):
1. Configure no `.env` do servidor:
   - `RCLONE_BUCKET=meu-app-backups`
   - `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (ou credenciais S3 via `rclone`)
   - `BACKUP_ENCRYPT_PASSPHRASE=<passphrase-forte>`
   - `BACKUP_KEEP_DAYS=14`
   - Se o Postgres roda sem porta publicada no host, defina `POSTGRES_CONTAINER=postgres`.
2. Agende no `cron` diário às 03:30 UTC:
   ```cron
   30 3 * * * /opt/app/scripts/backup.sh >> /var/log/app-backup.log 2>&1
   ```
3. Teste manualmente com `./scripts/backup.sh` e valide a restauração periódica com `just test-restore`.

---

## 2. Scripts do Repositório (`scripts/backup.sh` e `test-restore.sh`)

Os scripts em `scripts/` servem para:
- **Testes locais e CI**: Provar a integridade dos dados (`just test-restore`).
- **Automação de produção em VPS / CLI**: Dumps lógicos criptografados e validados com envio para S3/R2 ou retenção local.

### Como funciona o `backup.sh`:
1. `pg_dump -Fc -Z 9` → Gera dump compactado em formato custom com permissão `0600` + checksum sidecar `.sha256`.
2. **Validação de Sanidade**: Roda `pg_restore --list` (um dump corrompido ou truncado é descartado imediatamente antes de qualquer envio).
3. **Cifragem opcional**: Se `BACKUP_ENCRYPT_PASSPHRASE` estiver definida, cifra o arquivo com AES-256-CBC via PBKDF2 (`.dump.enc`).
4. **Envio / Retenção**: Se `RCLONE_BUCKET` estiver configurado, envia via `rclone` para o bucket remoto e limpa arquivos mais antigos que `BACKUP_KEEP_DAYS`. Se não, salva localmente em `BACKUP_DIR`.
5. **Runtime imutável**: o script não instala pacotes em runtime (`apk add` foi removido). Garanta `openssl` (quando cifrado) e `rclone` (quando remoto) instalados no host — rodando o `backup.sh` no host com `POSTGRES_CONTAINER=postgres` — ou em uma imagem de backup dedicada.

---

## 3. Restauração e Prova de Integridade

### A. Prova Automatizada (`test-restore.sh`)
O teste de restauração não apenas valida se o arquivo descompacta, mas cria bancos temporários de origem e destino, faz o dump, restaura e compara **contagem de linhas, schemas, sequências e MD5 dos dados**:

```bash
just test-restore   # Sobe container isolado e roda a bateria completa de restauração
```
*(Esse mesmo teste roda no CI do GitHub Actions no job `restore-test`).*

### B. Restauração Manual com `restore.sh`
O script de restore possui travas de segurança rigorosas: exige alvo explícito e confirmação com `--yes`:

```bash
# Simular restauração sem tocar no banco:
./scripts/restore.sh caminho/do/arquivo.dump --db meu_db_destino --dry-run

# Executar a restauração real:
./scripts/restore.sh caminho/do/arquivo.dump --db meu_db_destino --yes
```

### C. Conformidade LGPD pós-restore (Tombstones de exclusão)
Como os backups têm retenção curta (default 14 dias), após restaurar um dump anterior a um pedido de exclusão reaplique os tombstones de `erasure_logs` antes de reabrir o tráfego (ver [docs/lgpd.md](lgpd.md)):

```bash
python -m app.cli apply-erasures /var/backups/erasure-tombstones.json
```

---

Guia extraído do README. Índice e atalhos: [README](../README.md).
