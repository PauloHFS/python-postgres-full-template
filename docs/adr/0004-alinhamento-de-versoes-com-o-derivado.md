# ADR-0004: alinhamento de versões entre template e negrituras-baoba

- **Status:** aceito
- **Data:** 2026-12-11

## Contexto

O `negrituras-baoba` é derivado do `python-postgres-full-template`. Com o tempo,
as versões das actions de CI divergiram nos dois sentidos:

| Action | Template (pin) | Negrituras (pin) | Publicada mais recente |
|---|---|---|---|
| `astral-sh/setup-uv` | v7.6.0 | **v10.4.0** | v10.4.2 (2026-12-03) |
| `actions/setup-node` | v6.5.0 | **v7.1.0** | v7.2.0 (2026-12-02) |

O ticket #45 assumia que o negrituras estava "uma geração atrás" e mandava **subir**
as versões dele para as do template. A medição mostra o contrário: o **derivado está
à frente** do template nas duas actions.

Um port que seguisse o critério ao pé da letra **rebaixaria** `setup-uv` de v10 para
v7 e `setup-node` de v7 para v6 — duas major versions, num PR cujo assunto é
"corrigir gates de CI". Rebaixamento de action é o tipo de mudança que passa
despercebida numa revisão de port.

## Decisão

1. **O negrituras mantém as versões que já usa.** O port não toca em `setup-uv` nem
   `setup-node`.
2. **O template é quem sobe.** Comando invertido: a divergência é dívida do
   template, não do derivado. Ticket próprio, pequeno e reversível.
3. **Pins continuam por SHA, com a tag no comentário.** Ambos os repos já fazem
   isso; conferido que os SHAs do negrituras correspondem exatamente às tags
   `v10.4.0` e `v7.1.0` (não é um SHA inventado nem uma branch móvel).
4. **Alinhamento não é um objetivo em si.** Um derivado pode ficar à frente do
   template em ferramentas — e deve. Igualar por igualar custa uma regressão.

## Consequências

- O critério "alinhar `setup-uv`/`setup-node`" do #45 fica **invertido**: virou
  "documentar a divergência e abrir o ticket de subida no template".
- O PR do port fica menor e mais fácil de revisar — só o conteúdo dos gates.
- O template passa a ter uma tarefa de manutenção que ele não tinha: subir versões
  que o derivado já usa.
- O próximo port não deve assumir "template = mais novo"; deve **medir** as duas
  pontas antes de escrever o diff.

## Alternativas descartadas

- **Rebaixar o negrituras (opção 2 do ticket)** — regressão declarada, sem
  benefício; a única vantagem seria simetria visual, que não é um requisito.
- **Seguir o ticket sem medir** — foi o caminho que quase entrou; o número estava
  no próprio corpo da issue e ainda assim estava errado.

## Verificação

```bash
gh api repos/astral-sh/setup-uv/git/ref/tags/v10.4.0 --jq .object.sha  # 1db35dd8eee1...
gh api repos/actions/setup-node/git/ref/tags/v7.1.0 --jq .object.sha   # 949feb2413d6...
```
