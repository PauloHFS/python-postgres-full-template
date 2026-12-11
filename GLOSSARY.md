# GLOSSARY.md

Vocabulário compartilhado do template. Skills de engenharia (`/grill-with-docs`,
`/domain-modeling`, `/to-spec`, `/to-tickets`) leem este arquivo para nomear
conceitos de forma consistente. Mantenha curto: termo → definição em uma linha.

Cresce sob demanda. Se um conceito ainda não está aqui, ou você está inventando
linguagem que o projeto não usa, ou existe uma lacuna real a resolver.

Este template não tem domínio de produto: seus termos são de **processo** (como o
projeto é verificado e construído) e de **infraestrutura**. Projetos derivados
adicionam os seus abaixo, mantendo os daqui.

## Termos de processo

| Termo | Definição |
|---|---|
| **gate** | Verificação automatizada que reprova o merge quando encontra o problema que ela existe para pegar. Um gate sem caso que o reprove é decoração. |
| **gate fantasma** | Gate que parece rodar mas não verifica nada — audita caminho inexistente, engole o erro, ou sempre retorna sucesso. |
| **checks obrigatórios** | Lista `required_status_checks` do ruleset `protect-main`. Se vazia, todos os gates do CI são informativos. |
| **trilha** | Classificação do diff por área (front, back, banco, infra). Decide quais verificações rodam. Neste ciclo, **não** usada: o CI roda tudo. |
| **seam** | Fronteira pública onde o teste observa comportamento sem alcançar interno. Testes vivem em seams acordados antes de escrever qualquer teste. |
| **spec** | Issue que descreve problema, solução, histórias de usuário e decisões de implementação, produzida pelo `/to-spec`. |
| **ticket** | Fatia vertical (tracer bullet) que corta todas as camadas e é demoável sozinha, com arestas de bloqueio explícitas. |
| **porta de mão dupla** | Mudança reversível a custo baixo (refatoração, tabela nova). Vai no topo da pilha de PRs. |
| **porta de mão única** | Mudança cara de reverter (migração de dados, ativação de feature flag). Vai por último, e é a que exige mais cuidado. |
| **baseline versionado** | Arquivo de supressões que aceita o legado e barra só achados novos. Só funciona quando a ferramenta identifica o achado por local, não só por nome. |
| **semanal** | Verificação em `schedule` que produz relatório e nunca bloqueia merge. |
| **portar** | Levar uma mudança do template para um projeto derivado. Tem ticket próprio e é `blocked by` a mudança original. |

## Termos de infraestrutura

| Termo | Definição |
|---|---|
| **export real de produção** | Árvore de dependências que de fato vai para a imagem (`uv export --no-dev`), não o venv de desenvolvimento. |
| **fonte da verdade** | Onde o dado mora e é editado. `.node-version` para a versão do Node; `uv.lock` para o Python; `openapi.json` para o contrato da API. |
| **drift** | Divergência entre a fonte da verdade e um artefato derivado dela (ex.: `schema.d.ts` vs `openapi.json`). |
| **boot do serviço** | Subir a stack de verdade no CI (migrate + api + worker) e chamar o health check. Pega entrypoint quebrado, import que falha em runtime e migration que não aplica. |
