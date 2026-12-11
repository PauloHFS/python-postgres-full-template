# ADR-0003 — O que roda em PR, o que roda no semanal, o que não roda

**Status:** aceito (2026-12-10)
**Contexto do template:** `python-postgres-full-template`

## Contexto

Nem toda verificação deve bloquear um merge. Gate em PR precisa ser **rápido e
determinístico**; verificação cara, ruidosa ou que depende de terceiros pertence
a um agendamento, onde não atrasa ninguém e o resultado é lido como relatório.

Tempos medidos no run de `main` `57b0a5f` (jobs do `ci.yml`):

| Job | Tempo |
|---|---|
| mutation (mutmut) | 128 s |
| docker (build + boot + trivy) | 74 s |
| backend | 47 s |
| backend-integration | 36 s |
| e2e (3 specs mockados) | 34 s |
| frontend | 29 s |
| schema-sync | 20 s |
| pip-audit | 13 s |
| semgrep | 11 s |
| docker compose config | 5 s |

## Decisão

**Em PR — bloqueia merge (10 jobs, ~6 min):**
os dez jobs do `ci.yml` são `required_status_checks` (ver ADR-0001). Nenhuma
verificação nova entra aqui neste ciclo além das correções: semgrep instalado no
job `backend` para o teste das regras parar de pular, e2e com `retries: 0`, e
`pip-audit` sobre o export real (ADR-0002).

**Semanal — `schedule`, nunca bloqueia:**
1. `npm audit` e `pip-audit` da árvore completa (dev + prod).
2. Suíte e2e **inteira** (14 specs, incluindo `infra`, `passkey`, `twofa`,
   `conformance`, `zz-readiness`) contra o stack real. É o único lugar onde
   esses specs rodam de verdade.
3. Auditoria de lockfile / instalação (Socket Firewall em modo wrapper).
4. Mantém-se o `restore-test` já existente (backup → restore → verify). O novo
   workflow entra no mesmo horário (domingo, 03h) para não disputar runner.

**No deploy (não é CI de PR):**
SBOM SPDX + assinatura `cosign`. Já existe em `deploy.yml` e não precisa de
gating em PR.

**Fora de escopo neste ciclo:**
- **vulture** (código morto no Python): medido em `apps/api` → 205 achados com
  `--min-confidence 60`, quase todos ruído estrutural (colunas SQLAlchemy,
  `model_config` do Pydantic, handlers registrados por decorator). A whitelist
  gerada casa **só pelo nome**, ignorando arquivo e linha — provado num repo
  mínimo: um `created_at` na whitelist esconde qualquer `created_at` futuro. Não
  vira gate. Os dois achados reais viram issue pontual.
- **ZAP**: depende da CSP em modo `enforce`; entra depois dele.
- **RLS/pgTAP**: o template não usa RLS; não é lacuna.

## Consequências

- O tempo do PR fica em ~6 min, dominado pelo `mutation` (128 s). Se um dia
  incomodar, o primeiro candidato a sair é o `mutation`, não o `docker`.
- Uma PR só de documentação roda tudo: a seleção por diff (trilhas) é uma
  otimização **não** adotada neste ciclo — o risco de regra de escopo errada
  pular gate necessário é maior que o ganho de tempo em ~6 min.
- Resultado do semanal é relatório; vermelho ali **não** impede merge nem
  deploy, e por isso precisa de canal de leitura (issue automática ou resumo).

## Alternativas rejeitadas

- **Seleção por trilha (diff decide o que roda)**: adiada. Ganho pequeno num CI
  de 6 min, risco real de pular gate.
- **vulture em modo baseline versionado com whitelist**: rejeitado por medição
  (acima).
- **Socket Firewall em todos os installs do CI**: rejeitado — adiciona rede a
  seis jobs para proteger um cenário (pacote novo com install script) que no CI
  só aparece em PR que mexe no lockfile. Fica no semanal.
