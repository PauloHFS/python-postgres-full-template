# ADR-0001 — Checks obrigatórios na branch `main`

**Status:** aceito (2026-12-10)
**Contexto do template:** `python-postgres-full-template`

## Contexto

O ruleset `protect-main` já bloqueava deleção e `force push` e exigia PR, mas a
lista `required_status_checks` estava **vazia**. Consequência medida: um PR podia
mergear com qualquer job vermelho, e o `concurrency.cancel-in-progress` do
`ci.yml` cancelava o run anterior em push seguido — com zero checks exigidos, um
push que quebrava o CI e cancelava o run verde passava sem deixar rastro.

O CI tem 10 jobs. Dois ficavam de fora da lista por omissão:
`schema openapi -> web em sync` (o gate de contrato entre camadas) e
`semgrep (regras do projeto)`.

## Decisão

Os **10 jobs** do `ci.yml` são checks obrigatórios na `main`, com
`strict_required_status_checks_policy: true` (a branch precisa estar atualizada
com a base antes do merge):

1. `backend (lint + type + test + sast)`
2. `backend integration (postgres 18 via testcontainers)`
3. `pip-audit (deps de producao do backend)`
4. `mutation testing (mutmut nos modulos criticos)`
5. `frontend (lint + typecheck + test + build + audit)`
6. `e2e (playwright, cenario mockado)`
7. `docker compose config`
8. `docker image + scan de vulnerabilidades`
9. `semgrep (regras do projeto)`
10. `schema openapi -> web em sync`

O bypass do role admin passa de `always` para `pull_request`: o mantenedor
contorna a **exigência de abrir PR** (pode comitar direto na main), mas não
ganha atalho para mergear um PR com review pendente. Quem nunca tem atalho é
PR que não é dele — dependabot, agente com token, colaborador novo.

**Limite conhecido:** no GitHub, `bypass_mode: pull_request` só isenta a regra
`pull_request` (e a revisão de CODEOWNERS que ela carrega). As outras regras do
ruleset — `required_status_checks`, `non_fast_forward`, `deletion` — continuam
valendo para esse ator, e ele não pode mergear seu próprio PR com review de
CODEOWNERS pendente. Se um dia o mantenedor precisar desse atalho, é
`bypass_mode: always` de volta — e aí o CODEOWNERS vira decorativo por decisão
explícita, não por descuido.

## Consequências

- Merge com check vermelho deixa de ser possível. O custo é tempo: somados, os
  jobs levam ~6 min (medido no run de `main` 57b0a5f; `mutation` sozinho leva
  128 s).
- Um check que não roda aparece como **pendente**, não como aprovado: o merge
  trava. É a única forma de saber que o gate existe.
- O `schema-sync` passar a ser obrigatório significa que toda PR que muda
  contrato de API precisa regenerar `apps/web/src/api/schema.d.ts` no mesmo PR.
- `strict` exige rebase/merge da base antes do merge; com `cancel-in-progress`,
  pushes em sequência cancelem runs anteriores — esperar o último run é o
  comportamento correto, não uma falha.

## Alternativas rejeitadas

- **Só 8 checks** (deixar `sast` e `schema-sync` de fora): rejeitado — era o
  estado anterior por omissão, e é exatamente o buraco que o relatório aponta.
- **Rodar tudo num job único** para economizar minutos do runner: rejeitado —
  perde o paralelismo e o resumo por gate; o custo é arredondamento por job, que
  neste repo é pequeno (~6 min no total).
- **Manter bypass `always`**: rejeitado — com ele, o CODEOWNERS não vale nada.
