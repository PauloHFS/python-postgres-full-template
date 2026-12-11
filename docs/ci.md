# CI: o que bloqueia, o que avisa, o que só existe no deploy

Documento único para quem deriva um projeto deste template. Se você só leu um
arquivo sobre o CI, leia este. Fundamento: [`docs/adr/0001`](adr/0001-checks-obrigatorios.md),
[`0002`](adr/0002-auditoria-de-dependencias.md) e [`0003`](adr/0003-particionamento-do-ci.md).

## Em PR — bloqueia o merge

O ruleset `protect-main` exige os **10 jobs** do `.github/workflows/ci.yml`, com
`strict_required_status_checks_policy` (a branch precisa estar atualizada com a
base antes do merge).

| Job | O que pega | Custo medido |
|---|---|---|
| `backend (lint + type + test + sast)` | ruff, pyright, bandit, pytest, e o teste que prova que as regras do Semgrep reprovam | 47 s |
| `backend integration (postgres 18 via testcontainers)` | migrations e consultas contra um Postgres real | 36 s |
| `pip-audit (deps de producao do backend)` | CVE na **árvore que vai para a imagem** (`uv export --no-dev`), não no venv de sync | 13 s |
| `mutation testing (mutmut nos modulos criticos)` | asserção fraca: o mutante sobrevive | 128 s |
| `frontend (lint + typecheck + test + build + audit)` | biome, tsc, vitest, build, `npm audit` de produção, e o gate `knip` | 29 s |
| `e2e (playwright, cenario mockado)` | 3 specs mockados, **`retries: 0`** — flake reprova | 34 s |
| `schema openapi -> web em sync` | `schema.d.ts` divergindo do backend | 20 s |
| `semgrep (regras do projeto)` | as regras locais do `semgrep.yml`, offline | 11 s |
| `docker image + scan de vulnerabilidades` | build, **boot do stack** (migrate + api + worker + healthz), teto de tamanho, Trivy | 74 s |
| `docker compose config` | compose inválido | 5 s |

Total ~6 min. O mais caro é o `mutation`; se um dia incomodar, ele é o primeiro
candidato a sair — não o `docker`, que é o único que prova que o serviço sobe.

**A regra que dá sentido a tudo:** um check obrigatório precisa de um teste que
**prove que ele reprova**. Sem isso ele é decoração — foi assim que o
`pip-audit` passou meses verde auditando um diretório que não existia.

## Semanal — nunca bloqueia

`.github/workflows/verificacao-semanal.yml` roda domingo às 03h (e sob demanda):

| Job | O que roda |
|---|---|
| `dependencias` | `npm audit` **completo** (dev + prod) e `pip-audit` da árvore completa |
| `e2e contra stack real (exceto passkey)` | 9 dos 10 specs contra a SPA servida pela API em `:8000` |
| `e2e passkey contra o Vite` | o décimo spec, que exige origin `http://localhost:5173` |
| `lockfile` | instalação auditada pelo Socket Firewall |
| `resumo` | tabela no `$GITHUB_STEP_SUMMARY`; em falha, uma issue com label `semanal` (reutilizada, não uma por domingo) |

Mais o `restore-test.yml` (backup → restore → verify), também semanal.

**Estes jobs nunca entram em `required_status_checks`.** A garantia é
estrutural (arquivo separado), não uma convenção. Vermelho ali é informação.

## No deploy — nem passa pelo CI de PR

`deploy.yml` publica a imagem no GHCR e deixa dois artefatos ligados a ela, ambos
keyless (OIDC, sem chave de assinatura guardada em secret):

| Comando no workflow | O que produz | O que ele responde |
|---|---|---|
| `cosign sign` | assinatura da imagem | "esta imagem foi publicada por este workflow" |
| `cosign attest --type spdxjson --predicate sbom.spdx.json` | **atestação SPDX** | "esta imagem foi construída a partir *deste* SBOM, neste commit" |

O SBOM é gerado antes pelo Syft (`syft "$IMAGE" -o spdx-json=sbom.spdx.json`) e
fica também como artefato do run.

A atestação não é redundante com a assinatura: uma política de admissão que exige
procedência das dependências usa `cosign verify-attestation`, e a assinatura sozinha
não responde isso. Quem deriva o template e troca o Syft por outro gerador precisa
manter `--type spdxjson` casando com o formato emitido — senão a atestação sai com um
predicado que ninguém consegue verificar.

Não é gate; é artefato de release.

## Deliberadamente fora

| Item | Por quê |
|---|---|
| **`vulture`** (código morto em Python) | 205 achados com 60% de confiança, quase todos ruído estrutural, e a whitelist casa **só pelo nome** — provado que um `created_at` na whitelist esconde qualquer `created_at` futuro. Ver ADR-0003. |
| **Seleção por trilha** (o diff decide o que roda) | Adiada. O CI inteiro leva ~6 min; o risco de uma regra de escopo pular gate necessário é maior que o ganho. |
| **ZAP** (varredura dinâmica) | Só depois que a CSP estiver em `enforce` — antes disso ele só reporta o que falta. Ver [`docs/csp.md`](csp.md). |
| **Socket Firewall em todo install do CI** | Adiciona rede a 6 jobs para proteger um cenário que só aparece em PR que mexe em lockfile. Fica no semanal. |
| **RLS/pgTAP** | O template não usa Row Level Security. |

## Como mudar um gate sem enfraquecer

1. **O arquivo que define o gate pertence ao mantenedor.** `.github/CODEOWNERS`
   cobre `.github/workflows/`, `semgrep.yml`, `scripts/check_mutation.py`,
   `scripts/check-schema-sync.sh`, `scripts/check-pip-audit.sh` e
   `apps/api/tests/test_semgrep_rules.py`. Dependabot e agentes não alteram sem revisão.
2. **Decisão que não óbvia ou difícil de reverter vai para um ADR** — não para
   um comentário em issue.
3. **Todo gate novo traz o seu teste de reprovação**, e o PR mostra o vermelho.
4. **Achado novo que você aceita** entra num baseline versionado (padrão do
   `knip`), com commit explícito — nunca numa whitelist automática.

## Validação local

`just ci` roda a maior parte do que o CI roda em PR. O que ele **não** cobre:
build do frontend, e2e contra a stack real, build Docker, Trivy, o teste de
restauração e o `knip`. Para cada um existe um alvo (`just e2e-full`,
`just knip`, `just test-restore`); rode quando a mudança os alcançar.
